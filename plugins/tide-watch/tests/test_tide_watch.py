"""Tide Watch tests: NOAA tides, Open-Meteo marine, CLI (offline)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from tide_watch_test_support import ROOT, load_package, submodule

STATIONS_FIXTURE = {
    "count": 5,
    "units": None,
    "stations": [
        {
            "id": "8518750",
            "name": "The Battery",
            "state": "NY",
            "lat": 40.7006,
            "lng": -74.0142,
            "type": "R",
            "tideType": "Semidiurnal",
            "timemeridian": -75,
            "timezonecorr": -5,
            "reference_id": "8518750",
        },
        {
            "id": "9755371",
            "name": "SAN JUAN",
            "state": "PR",
            "lat": 18.4589,
            "lng": -66.1167,
            "type": "R",
            "tideType": "Mixed",
            "timemeridian": -60,
            "timezonecorr": -4,
            "reference_id": "9755371",
        },
        {
            "id": "9751639",
            "name": "CHARLOTTE AMALIE, ST. THOMAS ISLAND",
            "state": "VI",
            "lat": 18.335,
            "lng": -64.92,
            "type": "S",
            "tideType": "",
            "timemeridian": -60,
            "timezonecorr": -4,
            "reference_id": "9751639",
        },
        {
            "id": "1610367",
            "name": "Nonopapa, Niihau Island",
            "state": "HI",
            "lat": 21.87,
            "lng": -160.235,
            "type": "S",
            "tideType": "",
            "timemeridian": -150,
            "timezonecorr": -10,
            "reference_id": "1612340",
        },
        {
            "id": "TEC1603",
            "name": "Troy",
            "state": "",
            "lat": 42.7,
            "lng": -73.7,
            "type": "S",
            "tideType": "",
            "timemeridian": -75,
            "timezonecorr": -5,
            "reference_id": "8518750",
        },
    ],
}

PREDICTIONS_FIXTURE = {
    "predictions": [
        {"t": "2027-01-02 03:48", "v": "4.469"},
        {"t": "2027-01-02 10:25", "v": "0.376"},
        {"t": "2027-01-02 16:12", "v": "3.572"},
        {"t": "2027-01-02 22:31", "v": "0.285"},
    ]
}

HILO_FIXTURE = {
    "predictions": [
        {"t": "2027-01-02 03:48", "v": "4.469", "type": "H"},
        {"t": "2027-01-02 10:25", "v": "0.376", "type": "L"},
    ]
}

WATER_LEVEL_FIXTURE = {
    "metadata": {
        "id": "8518750",
        "name": "The Battery",
        "lat": "40.7006",
        "lon": "-74.0142",
    },
    "data": [
        {"t": "2027-01-02 08:42", "v": "2.687", "s": "0.052", "f": "0,0,0,0", "q": "p"},
        {"t": "2027-01-02 08:36", "v": "2.575", "s": "0.056", "f": "0,0,0,0", "q": "p"},
    ],
}


def _marine_fixture():
    start = datetime(2027, 1, 2, 0, 0)
    times = [(start + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(72)]
    return {
        "latitude": 18.5,
        "longitude": -66.08333,
        "generationtime_ms": 0.12,
        "utc_offset_seconds": 0,
        "timezone": "GMT",
        "timezone_abbreviation": "GMT",
        "elevation": 0.0,
        "current_units": {
            "time": "iso8601",
            "interval": "seconds",
            "wave_height": "m",
            "wave_period": "s",
            "sea_surface_temperature": "°C",
        },
        "current": {
            "time": "2027-01-02T13:45",
            "interval": 900,
            "wave_height": 1.32,
            "wave_period": 9.55,
            "sea_surface_temperature": 28.3,
        },
        "hourly_units": {
            "time": "iso8601",
            "wave_height": "m",
            "wave_period": "s",
            "wave_direction": "°",
            "sea_surface_temperature": "°C",
        },
        "hourly": {
            "time": times,
            "wave_height": [round(1.0 + (i % 24) * 0.1, 1) for i in range(72)],
            "wave_period": [8.0 + (i % 5) for i in range(72)],
            "wave_direction": [(i * 10) % 360 for i in range(72)],
            "sea_surface_temperature": [round(28.0 + (i % 3) * 0.1, 1) for i in range(72)],
        },
    }


def _services(tmp_path, *, settings=None):
    return FakeServices(
        profile_home=tmp_path, settings=settings or {}, secrets={}
    ).to_services()


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, method, url, *, headers=None, body=None, timeout=20):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers or {}),
                "body": body,
                "timeout": timeout,
            }
        )
        for fragment, payload in self.routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url)
                return payload
        raise AssertionError(f"unexpected request: {method} {url}")


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_declares_tools_and_manifest_version():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "marine_forecast",
        "tide_current",
        "tide_predictions",
        "tide_stations",
        "tide_status",
    ]
    for tool in module.plugin.tools:
        assert tool.toolset == "tide-watch"
        assert tool.summary and tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: tide-watch" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "request_timeout_seconds:" in text
    block = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    declared = [line.strip()[2:].strip() for line in block.splitlines() if line.strip().startswith("- ")]
    assert sorted(declared) == names


def test_cli_commands_are_registered():
    module = load_package()
    cli_names = {
        ext.name for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {
        "tide",
        "tide status",
        "tide stations",
        "tide predictions",
        "tide now",
        "tide marine",
    } <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_reports_sources_coverage_and_timeout(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network")))
    result = store.status(_services(tmp_path, settings={"request_timeout_seconds": 45}))
    assert result["ok"] is True
    assert result["plugin"] == "tide-watch"
    assert result["request_timeout_seconds"] == 45
    assert "datagetter" in result["sources"]["noaa_datagetter"]
    assert "stations.json" in result["sources"]["noaa_stations"]
    assert "marine-api.open-meteo.com" in result["sources"]["open_meteo_marine"]
    assert result["providers"]["noaa_tides"]["datum"] == "MLLW"
    assert result["providers"]["open_meteo_marine"]["key_required"] is False
    assert "Puerto Rico" in result["coverage"]["noaa_tides"]
    assert "TEC" in result["coverage"]["noaa_tides"]
    assert "most other Caribbean islands" in result["coverage"]["noaa_tides"]
    assert "Global" in result["coverage"]["open_meteo_marine"]
    assert result["limits"]["max_prediction_days"] == 7
    assert result["limits"]["max_stations"] == 20
    assert "not for navigation" in result["notes"]
    assert "not for navigation" in result["disclaimer"]

    clamped = store.status(_services(tmp_path, settings={"request_timeout_seconds": 999}))
    assert clamped["request_timeout_seconds"] == 120
    low = store.status(_services(tmp_path, settings={"request_timeout_seconds": 1}))
    assert low["request_timeout_seconds"] == 5


# ── stations ──────────────────────────────────────────────────────────────────


def test_stations_query_matches_name_state_and_id(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("stations.json", STATIONS_FIXTURE)])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)
    result = store.stations(services, query="battery")
    assert result["ok"] is True
    assert result["matched"] == 1
    assert result["returned"] == 1
    assert result["truncated"] is False
    assert result["stations"][0]["id"] == "8518750"
    assert result["stations"][0]["name"] == "The Battery"
    assert result["stations"][0]["state"] == "NY"
    assert result["stations"][0]["lat"] == 40.7006
    assert result["stations"][0]["lon"] == -74.0142
    assert result["stations"][0]["tide_type"] == "Semidiurnal"
    assert result["stations"][0]["time_meridian"] == -75
    assert result["stations"][0]["timezone_correction_hours"] == -5
    assert result["stations"][0]["reference_id"] == "8518750"
    assert "distance_km" not in result["stations"][0]
    url = fake.calls[0]["url"]
    assert url.startswith("https://api.tidesandcurrents.noaa.gov/mdapi/prod/webapi/stations.json?")
    assert _query(url) == {"type": ["tidepredictions"]}
    assert fake.calls[0]["timeout"] == 20

    pr = store.stations(services, query="san juan pr")
    assert [s["id"] for s in pr["stations"]] == ["9755371"]
    assert pr["stations"][0]["state"] == "PR"
    by_state = store.stations(services, query="PR")
    assert [s["id"] for s in by_state["stations"]] == ["9755371"]
    by_id = store.stations(services, query="TEC1603")
    assert [s["id"] for s in by_id["stations"]] == ["TEC1603"]
    assert by_id["stations"][0]["state"] is None
    assert by_id["stations"][0]["tide_type"] is None
    assert by_id["stations"][0]["reference_id"] == "8518750"


def test_stations_nearest_sort_distance_and_limit(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("stations.json", STATIONS_FIXTURE)]))
    services = _services(tmp_path)
    result = store.stations(services, lat=40.7, lon=-74.0, limit=3)
    assert result["ok"] is True
    assert result["center"] == {"lat": 40.7, "lon": -74.0}
    assert result["limit"] == 3
    assert result["matched"] == 5
    assert result["returned"] == 3
    assert result["truncated"] is True
    ids = [s["id"] for s in result["stations"]]
    assert ids[0] == "8518750"
    assert ids[1] == "TEC1603"
    battery = result["stations"][0]
    assert 0 < battery["distance_km"] < 5
    assert result["stations"][1]["distance_km"] > battery["distance_km"]
    assert "Troy" == result["stations"][1]["name"]
    assert result["stations"][2]["state"] == "PR"

    combined = store.stations(services, query="battery", lat=18.46, lon=-66.1, limit=5)
    assert [s["id"] for s in combined["stations"]] == ["8518750"]
    assert combined["stations"][0]["distance_km"] > 2000

    limited = store.stations(services, query="a", limit=1)
    assert limited["matched"] > 1
    assert limited["returned"] == 1
    assert limited["truncated"] is True

    default = store.stations(services, query="island")
    assert default["limit"] == 10
    assert [s["id"] for s in default["stations"]] == ["9751639", "1610367"]


def test_stations_validation_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    fake = FakeFetcher([("stations.json", STATIONS_FIXTURE)])
    monkeypatch.setattr(store, "fetch_json", fake)

    with pytest.raises(store.TideError) as info:
        store.stations(services)
    assert info.value.reason == "invalid_request"
    with pytest.raises(store.TideError) as info:
        store.stations(services, lat=40.7)
    assert info.value.reason == "invalid_location"
    with pytest.raises(store.TideError) as info:
        store.stations(services, lon=-74.0)
    assert info.value.reason == "invalid_location"

    for bad_limit in (0, 21, True, 1.5, "x"):
        with pytest.raises(store.TideError) as info:
            store.stations(services, query="battery", limit=bad_limit)
        assert info.value.reason == "invalid_limit", bad_limit

    for lat, lon in [(91, 0), (-91, 0), (0, 181), (0, -181)]:
        result = tools.handle_stations(services, tools.TideStationsParams(lat=lat, lon=lon))
        assert isinstance(result, ToolError), (lat, lon)
        assert result.details["reason"] == "invalid_location", (lat, lon)
    for lat, lon in [("x", 0), (None, 0)]:
        with pytest.raises(store.TideError) as info:
            store.stations(services, lat=lat, lon=lon)
        assert info.value.reason == "invalid_location", (lat, lon)

    missing = tools.handle_stations(services, tools.TideStationsParams(query="battery", limit=25))
    assert isinstance(missing, ToolError)
    assert missing.details["reason"] == "invalid_limit"
    assert fake.calls == []


def test_stations_provider_and_transport_errors_return_tool_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("stations.json", {"error": {"message": "catalog down"}})]))
    result = tools.handle_stations(services, tools.TideStationsParams(query="battery"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "provider_error"
    assert "catalog down" in result.message

    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("stations.json", {"count": 0})]))
    result = tools.handle_stations(services, tools.TideStationsParams(query="battery"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_response"


# ── predictions ───────────────────────────────────────────────────────────────


def test_predictions_default_range_and_params(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("product=predictions", PREDICTIONS_FIXTURE)])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path, settings={"request_timeout_seconds": 35})
    result = store.predictions(services, "8518750")
    today = _today()
    assert result["ok"] is True
    assert result["service"] == "predictions"
    assert result["provider"] == "NOAA Tides & Currents"
    assert result["station"] == "8518750"
    assert result["datum"] == "MLLW"
    assert result["start_date"] == today
    assert result["end_date"] == today
    assert result["time_zone"] == "lst_ldt"
    assert result["high_low"] is False
    assert result["interval"] == "default"
    assert result["count"] == 4
    assert result["units"] == {
        "value_ft": "ft",
        "value_m": "m",
        "datum": "MLLW",
        "requested": "english",
    }
    assert result["predictions"][0] == {
        "time": "2027-01-02 03:48", "value_ft": 4.469, "value_m": 1.362
    }
    assert result["predictions"][1]["value_m"] == 0.115
    first_url = fake.calls[0]["url"]
    assert first_url.startswith(
        "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter?"
    )
    assert _query(first_url) == {
        "product": ["predictions"],
        "application": ["Eva"],
        "begin_date": [today.replace("-", "")],
        "end_date": [today.replace("-", "")],
        "datum": ["MLLW"],
        "station": ["8518750"],
        "time_zone": ["lst_ldt"],
        "units": ["english"],
        "format": ["json"],
    }
    assert fake.calls[0]["timeout"] == 35


def test_predictions_dates_days_and_high_low(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher([
        ("product=predictions", HILO_FIXTURE),
    ])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)

    ranged = store.predictions(services, "8518750", start_date="2027-01-02", end_date="2027-01-04")
    assert ranged["start_date"] == "2027-01-02"
    assert ranged["end_date"] == "2027-01-04"
    assert _query(fake.calls[-1]["url"])["begin_date"] == ["20270102"]
    assert _query(fake.calls[-1]["url"])["end_date"] == ["20270104"]
    assert "interval" not in _query(fake.calls[-1]["url"])

    days = store.predictions(services, "8518750", start_date="2027-01-02", days=7)
    assert days["end_date"] == "2027-01-08"
    assert _query(fake.calls[-1]["url"])["end_date"] == ["20270108"]
    assert days["count"] == 2
    assert days["predictions"][0]["type"] == "H"
    assert days["predictions"][1]["type"] == "L"
    assert "interval" not in _query(fake.calls[-1]["url"])

    single = store.predictions(services, "8518750", date="2027-01-02")
    assert single["start_date"] == single["end_date"] == "2027-01-02"

    end_only = store.predictions(services, "8518750", end_date="2027-01-03")
    assert end_only["start_date"] == end_only["end_date"] == "2027-01-03"

    hilo = store.predictions(services, "8518750", date="2027-01-02", high_low=True)
    assert hilo["high_low"] is True
    assert hilo["interval"] == "hilo"
    assert _query(fake.calls[-1]["url"])["interval"] == ["hilo"]

    via_tools = tools.handle_predictions(
        services,
        tools.TidePredictionsParams(
            station="8518750", start_date="2027-01-02", days=2, high_low=True
        ),
    )
    assert isinstance(via_tools, dict)
    assert via_tools["end_date"] == "2027-01-03"


def test_predictions_date_validation_and_conflicts(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    fake = FakeFetcher([("product=predictions", PREDICTIONS_FIXTURE)])
    monkeypatch.setattr(store, "fetch_json", fake)

    bad_cases = [
        ("bad", None, None, None, "invalid_date"),
        ("2027-02-30", None, None, None, "invalid_date"),
        (None, "2027-13-01", None, None, "invalid_date"),
        (None, "2027-01-05", "2027-01-04", None, "invalid_date"),
        (None, "2027-01-02", "2027-01-09", None, "invalid_date"),  # 8 days
        (None, None, None, 0, "invalid_days"),
        (None, None, None, 8, "invalid_days"),
        ("2027-01-02", "2027-01-02", None, None, "invalid_request"),
        (None, "2027-01-02", "2027-01-03", 2, "invalid_request"),
    ]
    for day, start, end, days, reason in bad_cases:
        result = tools.handle_predictions(
            services,
            tools.TidePredictionsParams(
                station="8518750",
                date=day,
                start_date=start,
                end_date=end,
                days=days,
            ),
        )
        assert isinstance(result, ToolError), (day, start, end, days)
        assert result.details["reason"] == reason, (day, start, end, days)
    assert fake.calls == []

    with pytest.raises(store.TideError) as info:
        store.predictions(services, "8518750", days=True)
    assert info.value.reason == "invalid_days"

    for bad_station in ("", "no spaces", "123", "x" * 20, "8518750;drop"):
        result = tools.handle_predictions(
            services, tools.TidePredictionsParams(station=bad_station)
        )
        assert isinstance(result, ToolError), bad_station
        assert result.details["reason"] == "invalid_station", bad_station
    assert fake.calls == []


def test_predictions_drops_malformed_rows_and_provider_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    fixture = {
        "predictions": [
            {"t": "2027-01-02 03:48", "v": "4.469"},
            {"t": "", "v": "1.0"},
            {"t": "2027-01-02 04:00", "v": "bad"},
            "nonsense",
        ]
    }
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("product=predictions", fixture)]))
    result = store.predictions(services, "8518750")
    assert result["count"] == 1
    assert result["predictions"][0]["value_ft"] == 4.469

    monkeypatch.setattr(
        store, "fetch_json",
        FakeFetcher([("product=predictions", {"error": {"message": "station is not valid"}})]),
    )
    provider = tools.handle_predictions(services, tools.TidePredictionsParams(station="0000000"))
    assert isinstance(provider, ToolError)
    assert provider.details["reason"] == "provider_error"
    assert "station is not valid" in provider.message

    monkeypatch.setattr(
        store, "fetch_json", FakeFetcher([("product=predictions", {"ok": True})])
    )
    malformed = tools.handle_predictions(services, tools.TidePredictionsParams(station="8518750"))
    assert isinstance(malformed, ToolError)
    assert malformed.details["reason"] == "invalid_response"


# ── current water level ────────────────────────────────────────────────────────


def test_current_normalizes_latest_and_metadata(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("product=water_level", WATER_LEVEL_FIXTURE)])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)
    result = store.current(services, "8518750")
    today = date.fromisoformat(_today())
    assert result["ok"] is True
    assert result["service"] == "water_level"
    assert result["station"] == {
        "id": "8518750",
        "name": "The Battery",
        "lat": 40.7006,
        "lon": -74.0142,
    }
    assert result["datum"] == "MLLW"
    assert result["count"] == 2
    assert result["latest"] == {
        "time": "2027-01-02 08:42",
        "value_ft": 2.687,
        "value_m": 0.819,
        "sigma_ft": 0.052,
        "sigma_m": 0.016,
        "flags": "0,0,0,0",
        "quality": "p",
        "quality_label": "preliminary",
    }
    assert "message" not in result
    assert result["window"] == {
        "begin_date": (today - timedelta(days=1)).isoformat(),
        "end_date": (today + timedelta(days=1)).isoformat(),
    }
    params = _query(fake.calls[0]["url"])
    assert params == {
        "product": ["water_level"],
        "application": ["Eva"],
        "begin_date": [(today - timedelta(days=1)).strftime("%Y%m%d")],
        "end_date": [(today + timedelta(days=1)).strftime("%Y%m%d")],
        "datum": ["MLLW"],
        "station": ["8518750"],
        "time_zone": ["lst_ldt"],
        "units": ["english"],
        "format": ["json"],
    }


def test_current_empty_rows_and_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher([("product=water_level", {
            "metadata": {"id": "8518750", "name": "The Battery", "lat": "40.7006", "lon": "-74.0142"},
            "data": [],
        })]),
    )
    empty = store.current(services, "8518750")
    assert empty["ok"] is True
    assert empty["count"] == 0
    assert empty["latest"] is None
    assert "No water level observations" in empty["message"]

    missing = tools.handle_current(services, tools.TideCurrentParams(station="8518750"))
    assert isinstance(missing, dict)
    assert missing["latest"] is None

    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher([("product=water_level", {"error": {"message": "The station is not a valid station"}})]),
    )
    provider = tools.handle_current(services, tools.TideCurrentParams(station="0000000"))
    assert isinstance(provider, ToolError)
    assert provider.details["reason"] == "provider_error"
    assert "not a valid station" in provider.message

    bad = tools.handle_current(services, tools.TideCurrentParams(station="bad id"))
    assert isinstance(bad, ToolError)
    assert bad.details["reason"] == "invalid_station"


# ── marine forecast ────────────────────────────────────────────────────────────


def test_marine_forecast_normalizes_current_and_next_24h(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("marine-api.open-meteo.com", _marine_fixture())])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)
    result = store.marine(services, 18.46, -66.1)
    assert result["ok"] is True
    assert result["service"] == "marine"
    assert result["provider"] == "Open-Meteo Marine API"
    assert result["location"] == {
        "requested": {"lat": 18.46, "lon": -66.1},
        "returned": {"lat": 18.5, "lon": -66.08333},
    }
    assert result["timezone"] == "GMT"
    assert result["forecast_days"] == 3
    assert result["current"] == {
        "time": "2027-01-02T13:45",
        "wave_height_m": 1.32,
        "wave_height_ft": 4.33,
        "wave_period_s": 9.55,
        "sea_surface_temperature_c": 28.3,
        "sea_surface_temperature_f": 82.9,
    }
    assert result["hourly_available"] == 72
    assert result["hourly_window_hours"] == 24
    assert len(result["hourly"]) == 24
    assert result["hourly"][0]["time"] == "2027-01-02T14:00"
    assert result["hourly"][-1]["time"] == "2027-01-03T13:00"
    first = result["hourly"][0]
    assert first["wave_height_m"] == 2.4
    assert first["wave_height_ft"] == 7.87
    assert first["wave_period_s"] == 12.0
    assert first["wave_direction_deg"] == 140.0
    assert first["sea_surface_temperature_c"] == 28.2
    assert first["sea_surface_temperature_f"] == 82.8
    summary = result["summary"]
    assert summary["hours"] == 24
    assert summary["wave_height_m_min"] == 1.0
    assert summary["wave_height_m_max"] == 3.3
    assert summary["wave_height_ft_max"] == 10.83
    assert summary["wave_period_s_min"] == 8.0
    assert summary["wave_period_s_max"] == 12.0
    assert summary["sea_surface_temperature_c_mean"] == 28.1
    assert summary["sea_surface_temperature_c_min"] == 28.0
    assert summary["sea_surface_temperature_c_max"] == 28.2

    url = fake.calls[0]["url"]
    assert url.startswith("https://marine-api.open-meteo.com/v1/marine?")
    assert _query(url) == {
        "latitude": ["18.46"],
        "longitude": ["-66.1"],
        "hourly": ["wave_height,wave_period,wave_direction,sea_surface_temperature"],
        "current": ["wave_height,wave_period,sea_surface_temperature"],
        "forecast_days": ["3"],
    }


def test_marine_handles_nulls_and_missing_current_time(tmp_path, monkeypatch):
    store = submodule("store")
    fixture = _marine_fixture()
    fixture["current"]["wave_height"] = None
    fixture["hourly"]["wave_direction"][14] = None
    fixture["hourly"]["sea_surface_temperature"][14] = None
    fixture["hourly"]["wave_height"][14] = None
    fixture["hourly"]["wave_period"] = fixture["hourly"]["wave_period"][:20]
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("marine-api", fixture)]))
    result = store.marine(_services(tmp_path), 18.46, -66.1)
    assert result["current"]["wave_height_m"] is None
    assert result["current"]["wave_height_ft"] is None
    assert result["current"]["sea_surface_temperature_f"] == 82.9
    first = result["hourly"][0]
    assert first["wave_height_m"] is None
    assert first["wave_direction_deg"] is None
    assert first["sea_surface_temperature_c"] is None
    assert first["wave_period_s"] == 12.0
    waves = [p["wave_height_m"] for p in result["hourly"] if p["wave_height_m"] is not None]
    assert result["summary"]["wave_height_m_min"] == min(waves)
    assert result["summary"]["wave_height_m_max"] == max(waves)

    fixture2 = _marine_fixture()
    fixture2.pop("current")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("marine-api", fixture2)]))
    fallback = store.marine(_services(tmp_path), 18.46, -66.1)
    assert fallback["current"] is None
    assert fallback["hourly"][0]["time"] == "2027-01-02T00:00"
    assert len(fallback["hourly"]) == 24


def test_marine_validation_and_provider_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    fake = FakeFetcher([("marine-api", _marine_fixture())])
    monkeypatch.setattr(store, "fetch_json", fake)

    for lat, lon, reason in [
        (91, 0, "invalid_location"),
        (-90.1, 0, "invalid_location"),
        (0, 180.1, "invalid_location"),
        (0, -181, "invalid_location"),
    ]:
        result = tools.handle_marine(services, tools.MarineForecastParams(latitude=lat, longitude=lon))
        assert isinstance(result, ToolError), (lat, lon)
        assert result.details["reason"] == reason, (lat, lon)
    for lat, lon in [("bad", 0), (None, 0)]:
        with pytest.raises(store.TideError) as info:
            store.marine(services, lat, lon)
        assert info.value.reason == "invalid_location", (lat, lon)
    assert fake.calls == []

    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher([("marine-api", {"error": True, "reason": "Latitude must be in range of -90 to 90°."})]),
    )
    provider = tools.handle_marine(services, tools.MarineForecastParams(latitude=18.46, longitude=-66.1))
    assert isinstance(provider, ToolError)
    assert provider.details["reason"] == "provider_error"
    assert "Latitude must be in range" in provider.message

    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher([("marine-api", {"error": True, "reason": "Model unavailable"})]),
    )
    provider2 = tools.handle_marine(services, tools.MarineForecastParams(latitude=18.46, longitude=-66.1))
    assert isinstance(provider2, ToolError)
    assert provider2.details["reason"] == "provider_error"
    assert "Model unavailable" in provider2.message

    monkeypatch.setattr(
        store, "fetch_json", FakeFetcher([("marine-api", {"current": {"time": "2027-01-02T13:45"}})])
    )
    missing = tools.handle_marine(services, tools.MarineForecastParams(latitude=18.46, longitude=-66.1))
    assert isinstance(missing, ToolError)
    assert missing.details["reason"] == "invalid_response"


# ── fetch_json ────────────────────────────────────────────────────────────────


class _FakeUrlResponse:
    def __init__(self, body: bytes):
        self._buffer = io.BytesIO(body)

    def read(self, size=-1):
        return self._buffer.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_fetch_json_validates_url_and_maps_errors(monkeypatch):
    store = submodule("store")
    for url in (
        "http://api.tidesandcurrents.noaa.gov/api/prod/datagetter",
        "https://user:pass@api.tidesandcurrents.noaa.gov/x",
        "not-a-url",
    ):
        with pytest.raises(store.TideError) as info:
            store.fetch_json("GET", url)
        assert info.value.reason == "invalid_url", url

    def fake_urlopen(request, timeout=0):
        body = json.dumps({"error": {"message": "The station is not a valid station"}}).encode()
        raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, io.BytesIO(body))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store.TideError) as info:
        store.fetch_json("GET", "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter?station=bad")
    assert info.value.reason == "bad_request"
    assert info.value.status == 400
    assert "not a valid station" in str(info.value)

    def rate_limit(request, timeout=0):
        body = b'{"error": {"message": "Rate limit exceeded"}}'
        raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {}, io.BytesIO(body))

    monkeypatch.setattr(urllib.request, "urlopen", rate_limit)
    with pytest.raises(store.TideError) as info:
        store.fetch_json("GET", "https://marine-api.open-meteo.com/v1/marine")
    assert info.value.reason == "rate_limited"
    assert info.value.status == 429

    def open_meteo_error(request, timeout=0):
        body = b'{"error": true, "reason": "Latitude must be in range of -90 to 90."}'
        raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, io.BytesIO(body))

    monkeypatch.setattr(urllib.request, "urlopen", open_meteo_error)
    with pytest.raises(store.TideError) as info:
        store.fetch_json("GET", "https://marine-api.open-meteo.com/v1/marine?latitude=999")
    assert info.value.reason == "bad_request"
    assert "Latitude must be in range" in str(info.value)

    def invalid_json(request, timeout=0):
        return _FakeUrlResponse(b"<html>oops</html>")

    monkeypatch.setattr(urllib.request, "urlopen", invalid_json)
    with pytest.raises(store.TideError) as info:
        store.fetch_json("GET", "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter")
    assert info.value.reason == "invalid_response"

    def huge(request, timeout=0):
        return _FakeUrlResponse(b"{" + b" " * store.MAX_BODY_BYTES + b"}")

    monkeypatch.setattr(urllib.request, "urlopen", huge)
    with pytest.raises(store.TideError) as info:
        store.fetch_json("GET", "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter")
    assert info.value.reason == "response_too_large"

    def network(request, timeout=0):
        raise urllib.error.URLError("dns failure")

    monkeypatch.setattr(urllib.request, "urlopen", network)
    with pytest.raises(store.TideError) as info:
        store.fetch_json("GET", "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter")
    assert info.value.reason == "network_error"


def test_fetch_json_sends_user_agent_timeout_and_accepts_json(monkeypatch):
    store = submodule("store")
    seen = {}

    def fake_urlopen(request, timeout=0):
        seen["url"] = request.full_url
        seen["headers"] = dict(request.header_items())
        seen["timeout"] = timeout
        seen["method"] = request.get_method()
        return _FakeUrlResponse(b'{"ok": true}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    payload = store.fetch_json(
        "GET",
        "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter?station=8518750",
        timeout=12,
    )
    assert payload == {"ok": True}
    assert seen["url"].startswith("https://api.tidesandcurrents.noaa.gov/")
    assert seen["timeout"] == 12
    assert seen["method"] == "GET"
    headers = {k.lower(): v for k, v in seen["headers"].items()}
    assert headers["user-agent"] == store.USER_AGENT
    assert headers["accept"] == "application/json"


# ── handlers, TestHost and CLI ─────────────────────────────────────────────────


def test_handlers_return_tool_errors_instead_of_raising(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("surprise")

    monkeypatch.setattr(store, "fetch_json", boom)
    for handler, args in [
        (tools.handle_stations, tools.TideStationsParams(query="battery")),
        (tools.handle_predictions, tools.TidePredictionsParams(station="8518750")),
        (tools.handle_current, tools.TideCurrentParams(station="8518750")),
        (tools.handle_marine, tools.MarineForecastParams(latitude=18.46, longitude=-66.1)),
    ]:
        result = handler(services, args)
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "internal_error"

    assert isinstance(tools.handle_status(_services(tmp_path)), dict)


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher([
            ("stations.json", STATIONS_FIXTURE),
            ("product=predictions", PREDICTIONS_FIXTURE),
            ("product=water_level", WATER_LEVEL_FIXTURE),
            ("marine-api", _marine_fixture()),
        ]),
    )
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="tide-watch") as host:
        status = host.call_tool("tide_status", {})
        assert status["providers"]["noaa_tides"]["datum"] == "MLLW"

        stations = host.call_tool("tide_stations", {"query": "battery"})
        assert stations["stations"][0]["id"] == "8518750"

        predictions = host.call_tool(
            "tide_predictions", {"station": "8518750", "date": "2027-01-02"}
        )
        assert predictions["count"] == 4

        current = host.call_tool("tide_current", {"station": "8518750"})
        assert current["latest"]["value_ft"] == 2.687

        marine = host.call_tool("marine_forecast", {"latitude": 18.46, "longitude": -66.1})
        assert marine["summary"]["hours"] == 24

        with pytest.raises(ArgumentError):
            host.call_tool("tide_predictions", {"station": "8518750", "days": "many"})
        with pytest.raises(ArgumentError):
            host.call_tool("marine_forecast", {"latitude": "north", "longitude": -66})


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher([
            ("stations.json", STATIONS_FIXTURE),
            ("product=predictions", HILO_FIXTURE),
            ("product=water_level", WATER_LEVEL_FIXTURE),
            ("marine-api", _marine_fixture()),
        ]),
    )
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="tide-watch") as host:
        root = host.run_command("tide", {})
        assert root.status == 0 and "Usage:" in root.text
        assert "eva tide marine" in root.text

        status_json = host.run_command("tide status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["plugin"] == "tide-watch"
        status_text = host.run_command("tide status", {})
        assert status_text.status == 0
        assert "NOAA" in status_text.text and "Open-Meteo" in status_text.text

        stations_json = host.run_command("tide stations", {"query": "battery", "json": True})
        assert stations_json.status == 0
        assert json.loads(stations_json.text)["stations"][0]["id"] == "8518750"
        stations_text = host.run_command("tide stations", {"query": "battery"})
        assert "8518750" in stations_text.text and "The Battery, NY" in stations_text.text
        nearest_text = host.run_command(
            "tide stations", {"lat": 40.7, "lon": -74.0, "limit": 2}
        )
        assert nearest_text.status == 0
        assert "km" in nearest_text.text

        pred_json = host.run_command(
            "tide predictions",
            {"station": "8518750", "date": "2027-01-02", "high_low": True, "json": True},
        )
        assert pred_json.status == 0
        payload = json.loads(pred_json.text)
        assert payload["predictions"][0]["type"] == "H"
        pred_text = host.run_command(
            "tide predictions",
            {"station": "8518750", "date": "2027-01-02", "high_low": True},
        )
        assert pred_text.status == 0
        assert "4.469 ft" in pred_text.text and " H " in pred_text.text

        now_json = host.run_command("tide now", {"station": "8518750", "json": True})
        assert now_json.status == 0
        assert json.loads(now_json.text)["latest"]["value_m"] == 0.819
        now_text = host.run_command("tide now", {"station": "8518750"})
        assert now_text.status == 0
        assert "The Battery" in now_text.text and "2.687 ft" in now_text.text

        marine_json = host.run_command(
            "tide marine", {"lat": 18.46, "lon": -66.1, "json": True}
        )
        assert marine_json.status == 0
        assert json.loads(marine_json.text)["current"]["wave_height_ft"] == 4.33
        marine_text = host.run_command("tide marine", {"lat": 18.46, "lon": -66.1})
        assert marine_text.status == 0
        assert "next 24h" in marine_text.text and "SST" in marine_text.text

        failed_station = host.run_command("tide now", {})
        assert failed_station.status == 1 and failed_station.text.startswith("✗")
        failed_pred = host.run_command("tide predictions", {})
        assert failed_pred.status == 1 and failed_pred.text.startswith("✗")
        failed_date = host.run_command(
            "tide predictions", {"station": "8518750", "date": "2027-02-30"}
        )
        assert failed_date.status == 1 and failed_date.text.startswith("✗")
        failed_stations = host.run_command("tide stations", {})
        assert failed_stations.status == 1 and failed_stations.text.startswith("✗")
        failed_marine = host.run_command("tide marine", {})
        assert failed_marine.status == 1 and failed_marine.text.startswith("✗")
        failed_lat = host.run_command("tide marine", {"lat": 999, "lon": 0})
        assert failed_lat.status == 1 and failed_lat.text.startswith("✗")
