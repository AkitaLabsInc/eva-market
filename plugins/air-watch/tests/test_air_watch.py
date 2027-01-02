"""Air Watch: Open-Meteo, AirNow, PurpleAir, graceful degradation, CLI (offline)."""
from __future__ import annotations

import json
import urllib.parse

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from air_watch_test_support import ROOT, load_package, submodule

NOW = 1_800_000_000

OPEN_METEO = {
    "latitude": 45.0,
    "longitude": -75.0,
    "timezone": "UTC",
    "elevation": 70.0,
    "current_units": {
        "time": "iso8601",
        "interval": "seconds",
        "pm2_5": "µg/m³",
        "pm10": "µg/m³",
        "us_aqi": "US AQI",
        "carbon_monoxide": "µg/m³",
        "nitrogen_dioxide": "µg/m³",
        "ozone": "µg/m³",
    },
    "current": {
        "time": "2027-01-02T08:00",
        "interval": 3600,
        "pm2_5": 8.1,
        "pm10": 12.0,
        "us_aqi": 42,
        "carbon_monoxide": 220.0,
        "nitrogen_dioxide": 5.2,
        "ozone": 61.0,
    },
    "hourly_units": {"time": "iso8601", "pm2_5": "µg/m³", "us_aqi": "US AQI"},
    "hourly": {
        "time": ["2027-01-02T08:00", "2027-01-02T09:00", "2027-01-02T10:00"],
        "pm2_5": [8.1, 9.0, None],
        "us_aqi": [42, 55, 140],
    },
}

AIRNOW = [
    {
        "DateObserved": "2027-01-02 ",
        "HourObserved": 8,
        "LocalTimeZone": "EST",
        "ReportingArea": "Example City",
        "StateCode": "NY",
        "Latitude": 45.0,
        "Longitude": -75.0,
        "ParameterName": "PM2.5",
        "AQI": 41,
        "Category": {"Number": 1, "Name": "Good"},
    },
    {
        "DateObserved": "2027-01-02 ",
        "HourObserved": 8,
        "LocalTimeZone": "EST",
        "ReportingArea": "Example City",
        "StateCode": "NY",
        "Latitude": 45.0,
        "Longitude": -75.0,
        "ParameterName": "O3",
        "AQI": 72,
        "Category": {"Number": 2, "Name": "Moderate"},
    },
    {
        "DateObserved": "2027-01-02 ",
        "HourObserved": 8,
        "LocalTimeZone": "EST",
        "ReportingArea": "Other Town",
        "StateCode": "NY",
        "Latitude": 45.1,
        "Longitude": -75.1,
        "ParameterName": "PM2.5",
        "AQI": 55,
        "Category": {"Number": 2, "Name": "Moderate"},
    },
]

PURPLEAIR = {
    "api_version": "1.0.0",
    "fields": ["name", "pm2.5_10minute", "latitude", "longitude"],
    "data": [
        ["Far Sensor", 12.5, 45.05, -75.05],
        ["Near Sensor", 7.2, 45.0, -75.0],
        ["Missing PM", None, 45.01, -75.01],
    ],
}


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


class _FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["air_status", "air_current", "air_forecast"])
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: air-watch" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    for key in (
        "airnow_api_key",
        "purpleair_api_key",
        "request_timeout_seconds",
        "purpleair_radius_km",
        "max_results",
    ):
        assert f"  {key}:" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == ["air", "air current", "air forecast", "air status"]


def test_open_meteo_current_and_forecast(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"air-quality-api.open-meteo.com": OPEN_METEO})
    services = _services(tmp_path)
    store = store_mod.AirStore(services, fetcher=fetch, clock=lambda: NOW)
    result = store.current(lat=45.0, lon=-75.0)
    assert result["ok"] is True and result["count"] == 1
    assert result["sources"] == ["open-meteo"]
    assert result["errors"] == []
    assert [skip["source"] for skip in result["skipped"]] == ["airnow", "purpleair"]
    obs = result["observations"][0]
    assert obs["source"] == "open-meteo"
    assert obs["us_aqi"] == 42 and obs["category"] == "Good"
    assert obs["pm2_5"] == 8.1 and obs["pm10"] == 12
    assert obs["units"]["pm2_5"] == "µg/m³"
    assert obs["location"] == {"lat": 45.0, "lon": -75.0}
    url, headers = calls[0]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert query["latitude"] == ["45.0000"] and query["longitude"] == ["-75.0000"]
    assert query["current"] == ["pm2_5,pm10,us_aqi,carbon_monoxide,nitrogen_dioxide,ozone"]
    assert query["hourly"] == ["pm2_5,us_aqi"]
    assert query["forecast_days"] == ["2"]
    assert headers["User-Agent"].startswith("EvaAirWatch/0.1")

    forecast = store.open_meteo_forecast(45.0, -75.0)
    assert forecast["ok"] is True and forecast["count"] == 3
    assert forecast["source"] == "open-meteo" and forecast["timezone"] == "UTC"
    assert [hour["category"] for hour in forecast["hours"]] == [
        "Good",
        "Moderate",
        "Unhealthy for Sensitive Groups",
    ]
    assert forecast["hours"][2]["pm2_5"] is None
    assert forecast["units"] == {"pm2_5": "µg/m³", "us_aqi": "US AQI"}


def test_airnow_grouping_and_key_not_leaked(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"airnowapi.org": AIRNOW})
    services = _services(tmp_path, airnow_api_key="airnow-secret-key")
    store = store_mod.AirStore(services, fetcher=fetch, clock=lambda: NOW)
    result = store.current(lat=45.0, lon=-75.0, sources="airnow")
    assert result["sources"] == ["airnow"] and result["count"] == 2
    assert result["errors"] == [] and result["skipped"] == []
    first, second = result["observations"]
    assert first["reporting_area"] == "Example City" and first["state_code"] == "NY"
    assert first["us_aqi"] == 72 and first["category"] == "Moderate"
    assert set(first["parameters"]) == {"PM2.5", "O3"}
    assert first["parameters"]["PM2.5"] == {"aqi": 41, "category": "Good"}
    assert first["date_observed"] == "2027-01-02"
    assert first["hour_observed"] == 8 and first["time_zone"] == "EST"
    assert second["reporting_area"] == "Other Town" and second["us_aqi"] == 55
    assert "airnow-secret-key" not in json.dumps(result)
    url, headers = calls[0]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert query["API_KEY"] == ["airnow-secret-key"]
    assert query["distance"] == ["25"]
    assert query["format"] == ["application/json"]
    assert query["latitude"] == ["45.0000"] and query["longitude"] == ["-75.0000"]
    assert headers["User-Agent"].startswith("EvaAirWatch/0.1")


def test_purpleair_bbox_headers_sorting_and_key_not_leaked(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.purpleair.com": PURPLEAIR})
    services = _services(tmp_path, purpleair_api_key="purpleair-secret-key")
    store = store_mod.AirStore(services, fetcher=fetch, clock=lambda: NOW)
    result = store.current(
        lat=45.0, lon=-75.0, sources="purpleair", radius_km=5
    )
    assert result["sources"] == ["purpleair"] and result["count"] == 2
    near, far = result["observations"]
    assert near["name"] == "Near Sensor" and near["distance_km"] == 0.0
    assert near["source"] == "purpleair" and near["pm2_5"] == 7.2
    assert near["unit"] == "µg/m³"
    assert near["location"] == {"lat": 45, "lon": -75}
    assert far["name"] == "Far Sensor" and far["distance_km"] > near["distance_km"]
    assert "purpleair-secret-key" not in json.dumps(result)
    url, headers = calls[0]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert query["fields"] == ["name,pm2.5_10minute,latitude,longitude"]
    assert float(query["nwlat"][0]) == pytest.approx(45.0450, abs=0.001)
    assert float(query["selat"][0]) == pytest.approx(44.9550, abs=0.001)
    assert float(query["nwlng"][0]) < -75.0 < float(query["selng"][0])
    assert headers["X-API-Key"] == "purpleair-secret-key"
    assert headers["User-Agent"].startswith("EvaAirWatch/0.1")


def test_all_sources_and_graceful_degradation(tmp_path):
    store_mod = submodule("store")
    services = _services(
        tmp_path,
        airnow_api_key="a-key",
        purpleair_api_key="p-key",
    )
    fetch, calls = _fetcher(
        {
            "air-quality-api.open-meteo.com": OPEN_METEO,
            "airnowapi.org": AIRNOW,
            "api.purpleair.com": PURPLEAIR,
        }
    )
    store = store_mod.AirStore(services, fetcher=fetch, clock=lambda: NOW)
    result = store.current(lat=45.0, lon=-75.0)
    assert result["sources"] == ["open-meteo", "airnow", "purpleair"]
    assert result["count"] == 1 + 2 + 2
    assert result["skipped"] == [] and result["errors"] == []
    assert [call[0].split("/")[2] for call in calls] == [
        "air-quality-api.open-meteo.com",
        "www.airnowapi.org",
        "api.purpleair.com",
    ]

    no_keys = store_mod.AirStore(
        _services(tmp_path), fetcher=fetch, clock=lambda: NOW
    )
    degraded = no_keys.current(lat=45.0, lon=-75.0)
    assert degraded["sources"] == ["open-meteo"]
    assert degraded["count"] == 1
    assert sorted(skip["source"] for skip in degraded["skipped"]) == ["airnow", "purpleair"]

    partial = no_keys.current(
        lat=45.0, lon=-75.0, sources="open-meteo,airnow"
    )
    assert partial["sources"] == ["open-meteo"]
    assert partial["errors"][0]["source"] == "airnow"
    assert "airnow_api_key" in partial["errors"][0]["error"]

    with pytest.raises(store_mod.AirError) as info:
        no_keys.current(lat=45.0, lon=-75.0, sources="airnow")
    assert info.value.reason == "missing_key"
    assert "AirNow API key not configured" in str(info.value)

    with pytest.raises(store_mod.AirError) as bad:
        no_keys.current(lat=45.0, lon=-75.0, sources="bogus")
    assert bad.value.reason == "invalid_arguments"


def test_tool_handlers_return_toolerror(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)
    args = tools_mod.AirCurrentParams(lat=45.0, lon=-75.0, sources="airnow")
    missing = tools_mod.current(services, args)
    assert isinstance(missing, ToolError)
    assert "airnow_api_key" in missing.message

    def boom(self, *a, **k):
        raise store_mod.AirError("open-meteo: HTTP 503", reason="http")

    monkeypatch.setattr(store_mod.AirStore, "_fetch_json", boom)
    failed = tools_mod.current(
        services, tools_mod.AirCurrentParams(lat=45.0, lon=-75.0)
    )
    assert isinstance(failed, ToolError)
    assert "HTTP 503" in failed.message and failed.details["reason"] == "http"
    forecast = tools_mod.forecast(
        services, tools_mod.AirForecastParams(lat=45.0, lon=-75.0)
    )
    assert isinstance(forecast, ToolError)
    status = tools_mod.status(services)
    assert status["ok"] is True
    assert status["sources"]["open-meteo"]["configured"] is True
    assert status["sources"]["airnow"]["configured"] is False
    assert status["sources"]["purpleair"]["configured"] is False


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {
            key.lower(): value for key, value in request.header_items()
        }
        captured["timeout"] = timeout
        return _FakeResponse(OPEN_METEO)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=7)
    store = store_mod.AirStore(services, clock=lambda: NOW)
    result = store.current(lat=45.0, lon=-75.0)
    assert result["count"] == 1
    assert captured["url"].startswith(
        "https://air-quality-api.open-meteo.com/v1/air-quality?"
    )
    assert captured["headers"]["user-agent"].startswith("EvaAirWatch/0.1")
    assert captured["timeout"] == 7.0


def test_cli_status_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="air-watch", services=services)
    status_cmd = _cli_handler(module, "air status")
    status_result = status_cmd(ctx, {})
    assert status_result.status == 0 and "Air Watch" in status_result.text

    current_cmd = _cli_handler(module, "air current")
    missing = current_cmd(ctx, {"lat": None, "lon": None})
    assert missing.status == 1 and "required" in missing.text

    failed_key = current_cmd(
        ctx, {"lat": 45.0, "lon": -75.0, "sources": "airnow", "radius_km": None}
    )
    assert failed_key.status == 1 and failed_key.text.startswith("Error:")

    def boom(self, *a, **k):
        raise store_mod.AirError("open-meteo: HTTP 503", reason="http")

    monkeypatch.setattr(store_mod.AirStore, "_fetch_json", boom)
    forecast_cmd = _cli_handler(module, "air forecast")
    failed = forecast_cmd(ctx, {"lat": 45.0, "lon": -75.0})
    assert failed.status == 1 and "HTTP 503" in failed.text
