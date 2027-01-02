"""Space Weather plugin: SWPC feeds, normalization, tools and CLI (offline)."""
from __future__ import annotations

import json
import math
import urllib.error
from datetime import UTC, datetime, timedelta

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from space_weather_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 15, 20, tzinfo=UTC).timestamp()
CHECKED_ON = "2027-01-02"

KP_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json"
WIND_URL = "https://services.swpc.noaa.gov/json/rtsw/rtsw_wind_1m.json"
ALERTS_URL = "https://services.swpc.noaa.gov/products/alerts.json"
AURORA_URL = "https://services.swpc.noaa.gov/json/ovation_aurora_latest.json"

KP_ROWS = [
    {"time_tag": "2027-01-01T09:00:00", "Kp": 4.67, "a_running": 22, "station_count": 8},
    {"time_tag": "2027-01-01T12:00:00", "Kp": 5.33, "a_running": 30, "station_count": 8},
    {"time_tag": "2027-01-01T15:00:00", "Kp": 3.67, "a_running": 12, "station_count": 7},
    {"time_tag": "2027-01-01T18:00:00", "Kp": 5.0, "a_running": 28, "station_count": 7},
    {"time_tag": "2027-01-01T21:00:00", "Kp": 6.33, "a_running": 40, "station_count": 7},
    {"time_tag": "2027-01-02T00:00:00", "Kp": 7.0, "a_running": 48, "station_count": 6},
    {"time_tag": "2027-01-02T03:00:00", "Kp": 8.67, "a_running": 60, "station_count": 6},
    {"time_tag": "2027-01-02T06:00:00", "Kp": 9.0, "a_running": 66, "station_count": 6},
    {"time_tag": "2027-01-02T09:00:00", "Kp": 4.33, "a_running": 18, "station_count": 6},
    {"time_tag": "2027-01-02T12:00:00", "Kp": 1.67, "a_running": 6, "station_count": 6},
]

WIND_ROWS = [
    {
        "time_tag": "2027-01-02T06:00:00",
        "active": True,
        "source": "SOLAR1",
        "proton_speed": 520.0,
        "proton_density": None,
        "proton_temperature": 120000,
    },
    {
        "time_tag": "2027-01-01T20:00:00",
        "active": False,
        "source": "ACE",
        "proton_speed": 999.0,
        "proton_density": 9.9,
        "proton_temperature": 9,
    },
    {
        "time_tag": "2027-01-02T15:00:00",
        "active": True,
        "source": "SOLAR1",
        "proton_speed": 502.5,
        "proton_density": 1.26,
        "proton_temperature": 103903,
    },
    {
        "time_tag": "2027-01-02T00:00:00",
        "active": True,
        "source": "SOLAR1",
        "proton_speed": 500.0,
        "proton_density": 2.0,
        "proton_temperature": 110000,
    },
    {
        "time_tag": "2027-01-01T10:00:00",
        "active": True,
        "source": "SOLAR1",
        "proton_speed": 470.0,
        "proton_density": 3.0,
        "proton_temperature": 90000,
    },
    {
        "time_tag": "2027-01-01T16:00:00",
        "active": True,
        "source": "SOLAR1",
        "proton_speed": 480.0,
        "proton_density": 1.5,
        "proton_temperature": 100000,
    },
    {
        "time_tag": "2027-01-02T12:00:00",
        "active": True,
        "source": "SOLAR1",
        "proton_speed": 540.0,
        "proton_density": 1.0,
        "proton_temperature": 130000,
    },
    {
        "time_tag": "2027-01-02T01:00:00",
        "active": True,
        "source": "SOLAR1",
        "proton_speed": None,
        "proton_density": None,
        "proton_temperature": None,
    },
]

ALERTS_ROWS = [
    {
        "product_id": "K04W",
        "issue_datetime": "2027-01-02 05:00:18.337",
        "message": (
            "Space Weather Message Code: WARK04\r\n"
            "Serial Number: 5483\r\n"
            "Issue Time: 2027 Jan 02 0500 UTC\r\n\r\n"
            "EXTENDED WARNING: Geomagnetic K-index of 4 expected\r\n"
        ),
    },
    {
        "product_id": "TIIA",
        "issue_datetime": "2027-01-02 02:02:29.270",
        "message": "Space Weather Message Code: ALTTP2\r\nALERT: Type II Radio Emission\r\n",
    },
    {
        "product_id": "EF3A",
        "issue_datetime": "2027-01-01 23:59:56.810",
        "message": "Space Weather Message Code: ALTEF3\r\nCONTINUED ALERT\r\n",
    },
]


def _aurora_payload():
    values = {(270.0, 64.0): 42, (359.0, 64.0): 3, (0.0, 40.0): 1}
    coordinates = []
    for lon in (0, 90, 180, 270, 359):
        for lat in (-90, 0, 40, 44, 64, 90):
            coordinates.append([lon, lat, values.get((float(lon), float(lat)), 0)])
    return {
        "Observation Time": "2027-01-02T15:07:00Z",
        "Forecast Time": "2027-01-02T15:59:00Z",
        "Data Format": "[Longitude, Latitude, Aurora]",
        "coordinates": coordinates,
        "type": "aurora",
    }


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        if url in routes:
            value = routes[url]
            if isinstance(value, Exception):
                raise value
            return value
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


def _store(routes, tmp_path, clock=NOW, **settings):
    store_mod = submodule("store")
    fetch, calls = _fetcher(routes)
    services = _services(tmp_path, **settings)
    store = store_mod.SpaceStore(services, fetcher=fetch, clock=lambda: clock)
    return store, calls


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


class _FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, bytes):
            self._body = payload
        elif isinstance(payload, str):
            self._body = payload.encode("utf-8")
        else:
            self._body = json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_urlopen(routes, captured=None):
    def fake_urlopen(request, timeout=None):
        if captured is not None:
            captured.append((request, timeout))
        value = routes.get(request.full_url)
        if value is None:
            raise AssertionError(f"unexpected URL: {request.full_url}")
        if isinstance(value, Exception):
            raise value
        return _FakeResponse(value)

    return fake_urlopen


# -- manifest / registration -------------------------------------------------


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "space_alerts",
        "space_aurora",
        "space_kp",
        "space_solar_wind",
        "space_status",
    ]
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    for snippet in (
        "name: space-weather",
        "label: Space Weather",
        "kind: standalone",
        "version: 0.1.0",
        "author: Akita Labs",
        "license: MIT",
        "manifest_version: 2",
        'requires_hermes: ">=1.1.0"',
        "provides_hooks: []",
        "provides_middleware: []",
        "request_timeout_seconds:",
        "tags:",
    ):
        assert snippet in text
    cli_names = sorted(
        item.name for item in module.plugin.extensions if getattr(item, "name", "").startswith("space")
        and hasattr(item, "callback")
    )
    assert cli_names == [
        "space",
        "space alerts",
        "space aurora",
        "space kp",
        "space status",
        "space wind",
    ]
    assert (ROOT / "README.md").is_file()
    assert (ROOT / "LICENSE").is_file()
    assert (ROOT / ".gitignore").is_file()


def test_status_is_offline_registry(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, request_timeout_seconds=19)
    store = store_mod.SpaceStore(services, fetcher=None, clock=lambda: NOW)
    result = store.status()
    assert result["ok"] is True
    assert result["plugin"] == "space-weather"
    assert result["version"] == "0.1.0"
    assert result["checked_on"] == CHECKED_ON
    assert set(result["sources"]) == {"kp", "solar_wind", "alerts", "aurora"}
    assert result["sources"]["kp"]["endpoint"] == KP_URL
    assert result["sources"]["solar_wind"]["endpoint"] == WIND_URL
    assert result["sources"]["alerts"]["endpoint"] == ALERTS_URL
    assert result["sources"]["aurora"]["endpoint"] == AURORA_URL
    assert all(source["keyless"] is True for source in result["sources"].values())
    assert "404" in result["sources"]["solar_wind"]["last_check"]
    assert result["limits"]["kp_hours_max"] == 48
    assert result["limits"]["solar_wind_hours_max"] == 24
    assert result["limits"]["solar_wind_max_points"] == 120
    assert result["limits"]["alerts_limit_max"] == 20
    assert result["settings"]["request_timeout_seconds"] == 19
    assert any("official NOAA advisories prevail" in note for note in result["notes"])


# -- Kp ----------------------------------------------------------------------


def test_g_scale_mapping():
    store_mod = submodule("store")
    assert store_mod.g_scale_from_kp(4.99) is None
    assert store_mod.g_scale_from_kp(5.0) == "G1"
    assert store_mod.g_scale_from_kp(5.67) == "G1"
    assert store_mod.g_scale_from_kp(6.0) == "G2"
    assert store_mod.g_scale_from_kp(7.33) == "G3"
    assert store_mod.g_scale_from_kp(8.0) == "G4"
    assert store_mod.g_scale_from_kp(9.0) == "G5"
    assert store_mod.g_scale_from_kp(9.5) == "G5"
    assert store_mod.g_scale_from_kp(None) is None


def test_kp_24h_window_normalization_and_summary(tmp_path):
    store, calls = _store({KP_URL: KP_ROWS}, tmp_path)
    result = store.kp()
    assert calls and calls[0][0] == KP_URL
    assert result["ok"] is True
    assert result["hours"] == 24
    assert result["count"] == 7
    assert result["latest_kp"] == 1.67
    assert result["latest_time_utc"] == "2027-01-02T12:00:00Z"
    assert result["max_kp"] == 9.0
    assert result["max_kp_time_utc"] == "2027-01-02T06:00:00Z"
    assert result["max_g_scale"] == "G5"
    assert result["storm_rows"] == 5
    assert result["current"]["kp"] == 1.67
    assert result["current"]["g_scale"] is None
    assert "derived" in result["g_scale_basis"]
    assert "official NOAA advisories prevail" in result["g_scale_basis"]
    points = result["points"]
    assert [p["time_utc"] for p in points] == sorted(p["time_utc"] for p in points)
    assert points[0] == {
        "time_utc": "2027-01-01T18:00:00Z",
        "kp": 5.0,
        "g_scale": "G1",
        "g_scale_derived": True,
        "a_running": 28,
        "station_count": 7,
    }
    assert [p["g_scale"] for p in points] == ["G1", "G2", "G3", "G4", "G5", None, None]
    assert points[-1]["g_scale_derived"] is False
    assert "no storm-level" not in result["summary"]
    assert "5 storm-level" in result["summary"]


def test_kp_48h_window_includes_more_rows(tmp_path):
    store, _ = _store({KP_URL: KP_ROWS}, tmp_path)
    result = store.kp(hours=48)
    assert result["hours"] == 48
    assert result["count"] == 10
    assert result["storm_rows"] == 6
    assert result["max_g_scale"] == "G5"
    assert result["points"][1]["time_utc"] == "2027-01-01T12:00:00Z"
    assert result["points"][1]["g_scale"] == "G1"


def test_kp_empty_window_and_argument_validation(tmp_path):
    store, _ = _store({KP_URL: KP_ROWS}, tmp_path)
    result = store.kp(hours=1)
    assert result["ok"] is True
    assert result["count"] == 0
    assert result["current"] is None
    assert result["max_kp"] is None
    assert result["summary"] == "No Kp rows in the last 1h."
    store_mod = submodule("store")
    for bad in (0, 49, -3, "abc", 1.5, True):
        with pytest.raises(store_mod.SpaceError) as excinfo:
            store.kp(hours=bad)
        assert excinfo.value.reason == "invalid_arguments"
    assert 48 in range(0, 60)


def test_kp_malformed_payloads(tmp_path):
    store_mod = submodule("store")
    for payload in ({"not": "a list"}, [{"Kp": None}], [{"time_tag": "nonsense", "Kp": 5}]):
        store, _ = _store({KP_URL: payload}, tmp_path)
        with pytest.raises(store_mod.SpaceError) as excinfo:
            store.kp()
        assert excinfo.value.reason == "bad_upstream_response"


# -- solar wind --------------------------------------------------------------


def test_solar_wind_active_rows_metrics_and_window(tmp_path):
    store, calls = _store({WIND_URL: WIND_ROWS}, tmp_path)
    result = store.solar_wind()
    assert calls[0][0] == WIND_URL
    assert result["ok"] is True
    assert result["hours"] == 24
    assert result["count"] == 5
    assert result["returned_points"] == 5
    assert result["downsampled"] is False
    assert result["active_only"] is True
    assert result["sources"] == ["SOLAR1"]
    assert [p["time_utc"] for p in result["points"]] == [
        "2027-01-01T16:00:00Z",
        "2027-01-02T00:00:00Z",
        "2027-01-02T06:00:00Z",
        "2027-01-02T12:00:00Z",
        "2027-01-02T15:00:00Z",
    ]
    assert result["points"][2]["density_p_cm3"] is None
    assert "active" not in result["points"][0]
    assert result["latest"] == {
        "time_utc": "2027-01-02T15:00:00Z",
        "speed_km_s": 502.5,
        "density_p_cm3": 1.26,
        "temperature_k": 103903,
        "source": "SOLAR1",
    }
    speed = result["metrics"]["speed_km_s"]
    assert speed["latest"] == 502.5
    assert speed["min"] == 480.0
    assert speed["max"] == 540.0
    assert speed["avg"] == 508.5
    density = result["metrics"]["density_p_cm3"]
    assert density["latest"] == 1.26
    assert density["min"] == 1.0
    assert density["max"] == 2.0
    assert density["avg"] == 1.44
    temp = result["metrics"]["temperature_k"]
    assert temp["latest"] == 103903
    assert temp["min"] == 100000
    assert temp["max"] == 130000
    assert temp["avg"] == 112780.6
    encoded = json.dumps(result)
    assert "999" not in encoded  # inactive ACE row excluded
    assert "/products/solar-wind/plasma-1-day.json" in result["note"]


def test_solar_wind_falls_back_when_no_active_rows(tmp_path):
    rows = [
        {
            "time_tag": "2027-01-02T10:00:00",
            "active": False,
            "source": "ACE",
            "proton_speed": 410.0,
            "proton_density": 2.2,
            "proton_temperature": 90000,
        },
        {
            "time_tag": "2027-01-02T12:00:00",
            "active": False,
            "source": "IMAP",
            "proton_speed": 420.0,
            "proton_density": 2.0,
            "proton_temperature": 91000,
        },
    ]
    store, _ = _store({WIND_URL: rows}, tmp_path)
    result = store.solar_wind(hours=6)
    assert result["active_only"] is False
    assert result["sources"] == ["ACE", "IMAP"]
    assert result["count"] == 2
    assert result["metrics"]["speed_km_s"]["avg"] == 415.0


def test_solar_wind_downsampling_caps_points(tmp_path):
    rows = []
    start = datetime(2027, 1, 2, 10, 1, tzinfo=UTC)
    for index in range(300):
        stamp = start + timedelta(minutes=index)
        rows.append(
            {
                "time_tag": stamp.strftime("%Y-%m-%dT%H:%M:%S"),
                "active": True,
                "source": "SOLAR1",
                "proton_speed": 400.0 + index,
                "proton_density": 1.0,
                "proton_temperature": 100000 + index,
            }
        )
    store, _ = _store({WIND_URL: rows}, tmp_path)
    result = store.solar_wind(hours=24)
    assert result["count"] == 300
    assert result["returned_points"] == 120
    assert len(result["points"]) == 120
    assert result["downsampled"] is True
    assert result["max_points"] == 120
    points = result["points"]
    assert points[0]["time_utc"] == "2027-01-02T10:01:00Z"
    assert points[-1]["time_utc"] == rows[-1]["time_tag"] + "Z"
    assert [p["time_utc"] for p in points] == sorted(p["time_utc"] for p in points)
    assert result["metrics"]["speed_km_s"]["latest"] == 699.0
    assert result["metrics"]["speed_km_s"]["max"] == 699.0
    assert result["metrics"]["speed_km_s"]["min"] == 400.0


def test_solar_wind_hours_validation_and_malformed(tmp_path):
    store_mod = submodule("store")
    store, _ = _store({WIND_URL: WIND_ROWS}, tmp_path)
    for bad in (0, 25, -1, "x"):
        with pytest.raises(store_mod.SpaceError) as excinfo:
            store.solar_wind(hours=bad)
        assert excinfo.value.reason == "invalid_arguments"
    for payload in ({"x": 1}, [], [{"time_tag": "2027-01-02T00:00:00"}]):
        bad_store, _ = _store({WIND_URL: payload}, tmp_path)
        with pytest.raises(store_mod.SpaceError) as excinfo:
            bad_store.solar_wind()
        assert excinfo.value.reason == "bad_upstream_response"


# -- alerts ------------------------------------------------------------------


def test_alerts_normalized_order_and_limit(tmp_path):
    store, calls = _store({ALERTS_URL: ALERTS_ROWS}, tmp_path)
    result = store.alerts(limit=2)
    assert calls[0][0] == ALERTS_URL
    assert result["ok"] is True
    assert result["limit"] == 2
    assert result["count"] == 2
    assert result["total"] == 3
    alerts = result["alerts"]
    assert [item["product"] for item in alerts] == ["K04W", "TIIA"]
    assert alerts[0]["issued"] == "2027-01-02T05:00:18Z"
    assert alerts[0]["message"].startswith("Space Weather Message Code: WARK04\n")
    assert "\r" not in alerts[0]["message"]
    assert not alerts[0]["message"].endswith("\n")
    assert alerts[1]["issued"] == "2027-01-02T02:02:29Z"
    default = store.alerts()
    assert default["limit"] == 10
    assert default["count"] == 3
    assert [item["product"] for item in default["alerts"]] == ["K04W", "TIIA", "EF3A"]


def test_alerts_validation_malformed_and_skips(tmp_path):
    store_mod = submodule("store")
    store, _ = _store({ALERTS_URL: ALERTS_ROWS}, tmp_path)
    for bad in (0, 21, -5, "x"):
        with pytest.raises(store_mod.SpaceError) as excinfo:
            store.alerts(limit=bad)
        assert excinfo.value.reason == "invalid_arguments"
    payload = [
        "not a dict",
        {"product_id": "X", "issue_datetime": "not-a-date", "message": "Hello\r\nWorld"},
        {"product_id": "Y", "issue_datetime": None, "message": "   "},
    ]
    store2, _ = _store({ALERTS_URL: payload}, tmp_path)
    result = store2.alerts(limit=20)
    assert result["total"] == 1
    assert result["alerts"] == [
        {"issued": "not-a-date", "product": "X", "message": "Hello\nWorld"}
    ]
    for bad_payload in ({"x": 1}, "nope"):
        store3, _ = _store({ALERTS_URL: bad_payload}, tmp_path)
        with pytest.raises(store_mod.SpaceError) as excinfo:
            store3.alerts()
        assert excinfo.value.reason == "bad_upstream_response"


# -- aurora ------------------------------------------------------------------


def test_aurora_grid_summary_without_coordinates(tmp_path):
    store, calls = _store({AURORA_URL: _aurora_payload()}, tmp_path)
    result = store.aurora()
    assert calls[0][0] == AURORA_URL
    assert result["ok"] is True
    assert result["observation_time"] == "2027-01-02T15:07:00Z"
    assert result["forecast_time"] == "2027-01-02T15:59:00Z"
    assert result["data_format"] == "[Longitude, Latitude, Aurora]"
    assert result["query"] is None
    grid = result["grid"]
    assert grid["points"] == 30
    assert grid["resolution_degrees"] == 1
    assert grid["max_probability_percent"] == 42
    assert grid["max_at"] == {"grid_lon": 270.0, "lon": -90.0, "grid_lat": 64.0, "lat": 64.0}
    assert grid["nonzero_points"] >= 3


def test_aurora_nearest_grid_and_longitude_wrap(tmp_path):
    store, _ = _store({AURORA_URL: _aurora_payload()}, tmp_path)
    toronto = store.aurora(lat=43.65, lon=-79.38)
    query = toronto["query"]
    assert query["grid_lon"] == 270.0
    assert query["grid_lat"] == 44.0
    assert query["probability_percent"] == 0
    assert query["lat"] == 43.65
    assert query["lon"] == -79.38
    assert math.isclose(query["distance_degrees"], 10.63, abs_tol=0.01)

    reykjavik = store.aurora(lat=64.15, lon=-21.94)
    assert reykjavik["query"]["grid_lon"] == 359.0
    assert reykjavik["query"]["grid_lat"] == 64.0
    assert reykjavik["query"]["probability_percent"] == 3
    assert math.isclose(reykjavik["query"]["distance_degrees"], 20.94, abs_tol=0.01)

    # lon -0.12 -> 359.88; grid 0 is nearer than 359 thanks to wrap-around.
    london = store.aurora(lat=51.5, lon=-0.12)
    assert london["query"]["grid_lon"] == 0.0
    assert london["query"]["grid_lat"] == 44.0
    assert london["query"]["probability_percent"] == 0
    assert math.isclose(london["query"]["distance_degrees"], 7.5, abs_tol=0.01)


def test_aurora_argument_and_payload_errors(tmp_path):
    store_mod = submodule("store")
    store, _ = _store({AURORA_URL: _aurora_payload()}, tmp_path)
    with pytest.raises(store_mod.SpaceError) as excinfo:
        store.aurora(lat=43.0)
    assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.SpaceError) as excinfo:
        store.aurora(lon=-79.0)
    assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.SpaceError) as excinfo:
        store.aurora(lat=91.0, lon=0.0)
    assert excinfo.value.reason == "invalid_arguments"
    for bad in ({"Observation Time": "x"}, {"coordinates": []}, {"coordinates": [["a", 1, 2]]}):
        store2, _ = _store({AURORA_URL: bad}, tmp_path)
        with pytest.raises(store_mod.SpaceError) as excinfo:
            store2.aurora()
        assert excinfo.value.reason == "bad_upstream_response"


# -- tools -------------------------------------------------------------------


def test_tools_success_paths(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    routes = {
        KP_URL: KP_ROWS,
        WIND_URL: WIND_ROWS,
        ALERTS_URL: ALERTS_ROWS,
        AURORA_URL: _aurora_payload(),
    }
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", _fake_urlopen(routes))

    status = tools.status(services)
    assert status["plugin"] == "space-weather"
    kp = tools.kp(services, tools.SpaceKpParams(hours=48))
    assert kp["count"] == 10
    wind = tools.solar_wind(services, tools.SpaceSolarWindParams(hours=6))
    assert wind["count"] == 2
    alerts = tools.alerts(services, tools.SpaceAlertsParams(limit=1))
    assert alerts["count"] == 1
    aurora = tools.aurora(services, tools.SpaceAuroraParams(lat=43.65, lon=-79.38))
    assert aurora["query"]["grid_lat"] == 44.0
    summary = tools.aurora(services, tools.SpaceAuroraParams())
    assert summary["query"] is None


def test_tools_error_mapping_never_raise(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    error = tools.kp(services, tools.SpaceKpParams(hours=99))
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "invalid_arguments"

    def raise_space(*args, **kwargs):
        raise store_mod.SpaceError("kp: HTTP 503", reason="http")

    monkeypatch.setattr(store_mod.SpaceStore, "kp", raise_space)
    error = tools.kp(services, tools.SpaceKpParams())
    assert isinstance(error, ToolError)
    assert error.message == "kp: HTTP 503"
    assert error.details["reason"] == "http"

    def raise_runtime(*args, **kwargs):
        raise RuntimeError("weird failure")

    monkeypatch.setattr(store_mod.SpaceStore, "solar_wind", raise_runtime)
    error = tools.solar_wind(services, tools.SpaceSolarWindParams())
    assert isinstance(error, ToolError)
    assert "RuntimeError" in error.message
    assert error.details["reason"] == "error"

    monkeypatch.setattr(store_mod.SpaceStore, "alerts", raise_space)
    error = tools.alerts(services, tools.SpaceAlertsParams())
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "http"

    monkeypatch.setattr(store_mod.SpaceStore, "aurora", raise_space)
    error = tools.aurora(services, tools.SpaceAuroraParams())
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "http"


def test_tools_invalid_schema_rejected():
    module = load_package()
    tools = submodule("tools")
    with pytest.raises(Exception):
        tools.SpaceAuroraParams(lat=120.0, lon=0.0)
    with pytest.raises(Exception):
        tools.SpaceKpParams(hours="not-an-int")
    with pytest.raises(Exception):
        tools.SpaceAlertsParams(limit=1, extra_field=True)
    assert module.TOOLSET == "space-weather"


# -- HTTP transport ----------------------------------------------------------


def test_injected_fetcher_encoding_and_size_limit(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(tmp_path)
    fetch, calls = _fetcher({KP_URL: KP_ROWS})
    store = store_mod.SpaceStore(services, fetcher=fetch, clock=lambda: NOW)
    result = store.kp()
    assert result["count"] == 7
    assert calls[0][1]["User-Agent"].startswith("EvaSpaceWeather/0.1")
    assert calls[0][1]["Accept"] == "application/json"

    def bad_fetch(url, headers):
        raise RuntimeError("boom")

    store_bad = store_mod.SpaceStore(services, fetcher=bad_fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.SpaceError) as excinfo:
        store_bad.kp()
    assert excinfo.value.reason == "network"
    assert "RuntimeError" in str(excinfo.value)

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 20)
    fetch_big, _ = _fetcher({KP_URL: KP_ROWS})
    store_big = store_mod.SpaceStore(services, fetcher=fetch_big, clock=lambda: NOW)
    with pytest.raises(store_mod.SpaceError) as excinfo:
        store_big.kp()
    assert excinfo.value.reason == "too_large"


def test_production_urlopen_headers_and_timeout(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(tmp_path, request_timeout_seconds=7)
    store = store_mod.SpaceStore(services, clock=lambda: NOW)
    captured = []
    monkeypatch.setattr(
        store_mod.urllib.request, "urlopen", _fake_urlopen({KP_URL: KP_ROWS}, captured)
    )
    result = store.kp(hours=48)
    assert result["count"] == 10
    request, timeout = captured[0]
    assert request.full_url == KP_URL
    assert request.get_header("User-agent").startswith("EvaSpaceWeather/0.1")
    assert request.get_header("Accept") == "application/json"
    assert request.get_method() == "GET"
    assert timeout == 7.0


def test_production_urlopen_error_mapping(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(tmp_path)
    store = store_mod.SpaceStore(services, clock=lambda: NOW)

    def http_error(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 503, "Service Unavailable", None, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_error)
    with pytest.raises(store_mod.SpaceError) as excinfo:
        store.kp()
    assert excinfo.value.reason == "http"
    assert "HTTP 503" in str(excinfo.value)

    def url_error(request, timeout=None):
        raise urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.SpaceError) as excinfo:
        store.kp()
    assert excinfo.value.reason == "network"
    assert "network error (URLError)" in str(excinfo.value)

    def timeout_error(request, timeout=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", timeout_error)
    with pytest.raises(store_mod.SpaceError) as excinfo:
        store.kp()
    assert excinfo.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"<html>not json</html>"),
    )
    with pytest.raises(store_mod.SpaceError) as excinfo:
        store.kp()
    assert excinfo.value.reason == "bad_upstream_response"
    assert "not valid JSON" in str(excinfo.value)

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 20)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(KP_ROWS),
    )
    with pytest.raises(store_mod.SpaceError) as excinfo:
        store.kp()
    assert excinfo.value.reason == "too_large"


# -- CLI ---------------------------------------------------------------------


def test_cli_commands_text_json_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="space-weather", services=services)

    root = _cli_handler(module, "space")(ctx, {})
    assert root.status == 0
    assert "eva space status" in root.text
    assert "eva space aurora" in root.text

    status_payload = store_mod.SpaceStore(services, clock=lambda: NOW).status()
    monkeypatch.setattr(store_mod.SpaceStore, "status", lambda self: status_payload)
    text = _cli_handler(module, "space status")(ctx, {})
    assert text.status == 0
    assert "Space Weather:" in text.text
    assert KP_URL in text.text
    as_json = _cli_handler(module, "space status")(ctx, {"json": True})
    assert as_json.status == 0
    assert json.loads(as_json.text)["sources"]["kp"]["endpoint"] == KP_URL

    kp_payload = store_mod.SpaceStore(
        services, fetcher=_fetcher({KP_URL: KP_ROWS})[0], clock=lambda: NOW
    ).kp()
    monkeypatch.setattr(store_mod.SpaceStore, "kp", lambda self, hours=24: kp_payload)
    text = _cli_handler(module, "space kp")(ctx, {"hours": 24})
    assert text.status == 0
    assert "Kp (last 24h)" in text.text
    assert "G5 (derived)" in text.text
    as_json = _cli_handler(module, "space kp")(ctx, {"hours": 24, "json": True})
    assert json.loads(as_json.text)["max_g_scale"] == "G5"

    wind_payload = store_mod.SpaceStore(
        services, fetcher=_fetcher({WIND_URL: WIND_ROWS})[0], clock=lambda: NOW
    ).solar_wind()
    monkeypatch.setattr(
        store_mod.SpaceStore, "solar_wind", lambda self, hours=24: wind_payload
    )
    text = _cli_handler(module, "space wind")(ctx, {"hours": 24})
    assert text.status == 0
    assert "Solar wind (last 24h)" in text.text
    assert "502.5 km/s" in text.text
    as_json = _cli_handler(module, "space wind")(ctx, {"hours": 24, "json": True})
    assert json.loads(as_json.text)["count"] == 5

    alerts_payload = store_mod.SpaceStore(
        services, fetcher=_fetcher({ALERTS_URL: ALERTS_ROWS})[0], clock=lambda: NOW
    ).alerts()
    monkeypatch.setattr(
        store_mod.SpaceStore, "alerts", lambda self, limit=10: alerts_payload
    )
    text = _cli_handler(module, "space alerts")(ctx, {"limit": 10})
    assert text.status == 0
    assert "SWPC alerts: 3 of 3" in text.text
    assert "K04W" in text.text
    as_json = _cli_handler(module, "space alerts")(ctx, {"limit": 10, "json": True})
    assert json.loads(as_json.text)["total"] == 3

    aurora_payload = store_mod.SpaceStore(
        services, fetcher=_fetcher({AURORA_URL: _aurora_payload()})[0], clock=lambda: NOW
    ).aurora(lat=43.65, lon=-79.38)
    monkeypatch.setattr(
        store_mod.SpaceStore, "aurora", lambda self, lat=None, lon=None: aurora_payload
    )
    text = _cli_handler(module, "space aurora")(
        ctx, {"lat": 43.65, "lon": -79.38}
    )
    assert text.status == 0
    assert "nearest grid cell" in text.text
    assert "probability 0%" in text.text
    as_json = _cli_handler(module, "space aurora")(
        ctx, {"lat": 43.65, "lon": -79.38, "json": True}
    )
    assert json.loads(as_json.text)["query"]["grid_lon"] == 270.0

    def raise_space(*args, **kwargs):
        raise store_mod.SpaceError("kp: HTTP 503", reason="http")

    monkeypatch.setattr(store_mod.SpaceStore, "kp", raise_space)
    failed = _cli_handler(module, "space kp")(ctx, {"hours": 24})
    assert failed.status == 1
    assert failed.text.startswith("✗ ")
    assert "HTTP 503" in failed.text

    def raise_runtime(*args, **kwargs):
        raise RuntimeError("weird failure")

    monkeypatch.setattr(store_mod.SpaceStore, "alerts", raise_runtime)
    failed = _cli_handler(module, "space alerts")(ctx, {"limit": 10})
    assert failed.status == 1
    assert failed.text.startswith("✗ ")
    assert "RuntimeError" in failed.text
