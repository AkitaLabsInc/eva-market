"""Vessel Watch offline tests: manifest, status, lookup, nearby and CLI."""

from __future__ import annotations

import json
import math
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from vessel_watch_test_support import ROOT, load_package, submodule

KEY = "0123456789abcdef0123456789abcdef01234567"

SEARCH_QM2 = {
    "SHIPNAME": "QUEEN MARY 2",
    "MMSI": "310627000",
    "IMO": "9241061",
    "SHIP_ID": "371681",
    "CALLSIGN": "ZCEF6",
    "TYPE_NAME": "Passenger Ship",
    "DWT": "19189",
    "FLAG": "BM",
    "COUNTRY": "Bermuda",
    "YEAR_BUILT": "2003",
    "MT_URL": "http://www.marinetraffic.com/en/ais/details/ships/shipid:371681/mmsi:310627000",
}

SEARCH_QUEEN_R = {
    "SHIPNAME": "QUEEN R",
    "MMSI": "230071310",
    "IMO": "0",
    "SHIP_ID": "6102",
    "CALLSIGN": "OG9917",
    "TYPE_NAME": "Passenger",
    "DWT": "",
    "FLAG": "FI",
    "COUNTRY": "Finland",
    "YEAR_BUILT": "",
    "MT_URL": "http://www.marinetraffic.com/en/ais/details/ships/shipid:6102",
}

POSITION_QM2 = [
    {
        "MMSI": "310627000",
        "IMO": "9241061",
        "SHIP_ID": "371681",
        "LAT": "50.510560",
        "LON": "-3.452753",
        "SPEED": "42",
        "HEADING": "347",
        "COURSE": "321",
        "STATUS": "1",
        "TIMESTAMP": "2020-10-13T12:21:16.000Z",
        "DSRC": "TER",
        "UTC_SECONDS": "16",
        "SHIPNAME": "QUEEN MARY 2",
        "SHIPTYPE": "60",
        "CALLSIGN": "ZCEF6",
        "FLAG": "BM",
        "TYPE_NAME": "Passenger Ship",
        "AIS_TYPE_SUMMARY": "Passenger",
        "DESTINATION": "TORQUAY",
        "ETA": "2020-10-14T13:00:00.000Z",
    }
]

AREA_ROWS = [
    {
        "MMSI": "538006210",
        "IMO": "9314105",
        "SHIP_ID": "475106",
        "LAT": "50.510560",
        "LON": "-3.452753",
        "SPEED": "42",
        "HEADING": "273",
        "COURSE": "49",
        "STATUS": "0",
        "TIMESTAMP": "2020-10-15T12:26:10.000Z",
        "DSRC": "TER",
        "SHIPNAME": "SUNNY STAR",
        "SHIPTYPE": "89",
        "CALLSIGN": "V7TZ6",
        "FLAG": "MH",
        "TYPE_NAME": "Oil/Chemical Tanker",
        "AIS_TYPE_SUMMARY": "Tanker",
        "DESTINATION": "PIRAEUS ANCHORAGE",
        "ETA": "2020-10-26T06:00:00.000Z",
    },
    {
        "MMSI": "355281000",
        "IMO": "9590826",
        "SHIP_ID": "416371",
        "LAT": "50.800000",
        "LON": "-3.100000",
        "SPEED": "144",
        "HEADING": "95",
        "COURSE": "94",
        "STATUS": "0",
        "TIMESTAMP": "2020-10-15T12:26:02.000Z",
        "DSRC": "TER",
        "SHIPNAME": "CELEBRITY CONSTELLATION",
        "FLAG": "MT",
        "TYPE_NAME": "Passenger Ship",
        "DESTINATION": "PIRAEUS",
    },
    {"MMSI": "999999999", "SHIPNAME": "NO POSITION"},
]


@pytest.fixture(autouse=True)
def _no_env_key(monkeypatch):
    monkeypatch.delenv("MARINETRAFFIC_API_KEY", raising=False)


def _services(tmp_path, *, settings=None, secrets=None):
    merged = {"marinetraffic_api_key": KEY} if settings is None else dict(settings)
    return FakeServices(
        profile_home=tmp_path, settings=merged, secrets=secrets or {}
    ).to_services()


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, *, timeout=15, redact=()):
        self.calls.append(
            {"url": url, "timeout": timeout, "redact": tuple(redact)}
        )
        for fragment, payload in self.routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url)
                return payload
        raise AssertionError(f"unexpected request: {url}")


def _split(url: str):
    parts = urllib.parse.urlsplit(url)
    return parts.scheme, parts.netloc, parts.path, urllib.parse.parse_qs(parts.query)


def _query(url: str):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_declares_tools_settings_and_manifest_version():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["vessel_lookup", "vessel_nearby", "vessel_status"]
    for tool in module.plugin.tools:
        assert tool.toolset == "vessel"
        assert tool.summary and tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: vessel-watch" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    block = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    declared = [
        line.strip()[2:].strip()
        for line in block.splitlines()
        if line.strip().startswith("- ")
    ]
    assert sorted(declared) == names
    for setting in (
        "marinetraffic_api_key:",
        "request_timeout_seconds:",
        "max_limit:",
    ):
        assert setting in text
    assert "MARINETRAFFIC_API_KEY" in text
    assert (ROOT / "README.md").is_file()
    assert "MIT License" in (ROOT / "LICENSE").read_text(encoding="utf-8")


def test_cli_commands_are_registered():
    module = load_package()
    cli_names = {
        ext.name
        for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {
        "vessel",
        "vessel status",
        "vessel lookup",
        "vessel nearby",
    } <= cli_names


# ── status and key resolution ─────────────────────────────────────────────────


def test_status_without_key_is_honest_and_never_exposes_keys(tmp_path):
    store = submodule("store")
    result = store.status(_services(tmp_path, settings={}))
    assert result["ok"] is True
    assert result["configured"] is False
    assert result["api_key_source"] is None
    assert result["paid_api"] is True
    assert result["provider"] == "MarineTraffic"
    assert result["endpoints"]["base_url"] == "https://services.marinetraffic.com/api"
    assert "/shipsearch/{api_key}" in result["endpoints"]["shipsearch"]
    assert "v=6" in result["endpoints"]["single_vessel"]
    assert "v=8" in result["endpoints"]["area_bbox"]
    assert result["limits"]["hard_max_limit"] == 50
    assert result["limits"]["max_limit"] == 25
    assert result["request_timeout_seconds"] == 15
    assert any("No MarineTraffic API key" in note for note in result["notes"])
    assert any("paid" in note.lower() for note in result["notes"])
    assert result["verified_against"].endswith("checked 2027-01-02")


def test_status_key_sources_precedence_and_redaction(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setenv("MARINETRAFFIC_API_KEY", "env-secret-key")
    env_result = store.status(_services(tmp_path, settings={}))
    assert env_result["configured"] is True
    assert env_result["api_key_source"] == "env:MARINETRAFFIC_API_KEY"
    assert "env-secret-key" not in json.dumps(env_result)

    setting_result = store.status(
        _services(tmp_path, settings={"marinetraffic_api_key": "setting-secret-key"})
    )
    assert setting_result["api_key_source"] == "settings.marinetraffic_api_key"
    assert "setting-secret-key" not in json.dumps(setting_result)
    assert "env-secret-key" not in json.dumps(setting_result)

    monkeypatch.delenv("MARINETRAFFIC_API_KEY", raising=False)
    secret_result = store.status(
        _services(tmp_path, settings={}, secrets={"MARINETRAFFIC_API_KEY": "secret-key-value"})
    )
    assert secret_result["api_key_source"] == "secrets:MARINETRAFFIC_API_KEY"
    assert "secret-key-value" not in json.dumps(secret_result)


def test_settings_are_clamped(tmp_path):
    store = submodule("store")
    high = store.status(
        _services(
            tmp_path,
            settings={"marinetraffic_api_key": KEY, "max_limit": 500, "request_timeout_seconds": 500},
        )
    )
    assert high["limits"]["max_limit"] == 50
    assert high["request_timeout_seconds"] == 60
    low = store.status(
        _services(
            tmp_path,
            settings={"marinetraffic_api_key": KEY, "max_limit": 0, "request_timeout_seconds": 1},
        )
    )
    assert low["limits"]["max_limit"] == 1
    assert low["request_timeout_seconds"] == 5
    custom = store.status(
        _services(
            tmp_path,
            settings={"marinetraffic_api_key": KEY, "max_limit": 7, "request_timeout_seconds": 25},
        )
    )
    assert custom["limits"]["max_limit"] == 7
    assert custom["request_timeout_seconds"] == 25
    assert custom["limits"]["default_lookup_limit"] == 5
    assert custom["limits"]["default_nearby_limit"] == 7


# ── lookup ────────────────────────────────────────────────────────────────────


def test_lookup_by_name_merges_search_and_position(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/shipsearch", [SEARCH_QM2, SEARCH_QUEEN_R]),
            (
                "/exportvessel/",
                lambda url: POSITION_QM2 if "shipid=371681" in url else [],
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.lookup(_services(tmp_path), "Queen Mary", limit=2, timespan_minutes=60)
    assert result["ok"] is True and result["found"] is True
    assert result["query"] == {"kind": "name", "value": "Queen Mary"}
    assert result["count"] == 2 and result["matched"] == 2
    assert result["truncated"] is False and result["limit"] == 2
    assert result["include_position"] is True
    first = result["vessels"][0]
    assert first["mmsi"] == "310627000" and first["imo"] == "9241061"
    assert first["name"] == "QUEEN MARY 2"
    assert first["flag"] == "BM" and first["country"] == "Bermuda"
    assert first["type"] == "Passenger Ship"
    assert first["ship_id"] == "371681" and first["callsign"] == "ZCEF6"
    assert first["lat"] == pytest.approx(50.51056)
    assert first["lon"] == pytest.approx(-3.452753)
    assert first["speed"] == 4.2
    assert first["course"] == 321.0 and first["heading"] == 347.0
    assert first["destination"] == "TORQUAY"
    assert first["eta"] == "2020-10-14T13:00:00.000Z"
    assert first["nav_status"] == "1" and first["position_source"] == "TER"
    assert first["last_seen"] == "2020-10-13T12:21:16.000Z"
    assert first["marinetraffic_url"].startswith("http://www.marinetraffic.com/")
    second = result["vessels"][1]
    assert second["mmsi"] == "230071310" and second["name"] == "QUEEN R"
    assert second["imo"] is None and second["lat"] is None and second["lon"] is None
    assert any("no recent position" in note for note in result["notes"])
    assert len(fake.calls) == 3

    scheme, netloc, path, query = _split(fake.calls[0]["url"])
    assert scheme == "https" and netloc == "services.marinetraffic.com"
    assert path == f"/api/shipsearch/{KEY}"
    assert query == {"protocol": ["jsono"], "shipname": ["Queen Mary"]}
    assert fake.calls[0]["redact"] == (KEY,)
    assert fake.calls[0]["timeout"] == 15

    scheme, netloc, path, query = _split(fake.calls[1]["url"])
    assert path == f"/api/exportvessel/{KEY}"
    assert query == {
        "v": ["6"],
        "protocol": ["jsono"],
        "timespan": ["60"],
        "shipid": ["371681"],
    }
    assert fake.calls[1]["redact"] == (KEY,)


def test_lookup_by_imo_mmsi_auto_label_and_no_position(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/shipsearch", [SEARCH_QM2]),
            ("/exportvessel/", POSITION_QM2),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)

    imo_result = store.lookup(services, "IMO 9241061")
    assert imo_result["query"] == {"kind": "imo", "value": "9241061"}
    assert _query(fake.calls[0]["url"]) == {"protocol": ["jsono"], "imo": ["9241061"]}
    assert imo_result["vessels"][0]["lat"] == pytest.approx(50.51056)

    mmsi_result = store.lookup(services, "310627000")
    assert mmsi_result["query"] == {"kind": "mmsi", "value": "310627000"}
    assert _query(fake.calls[2]["url"]) == {
        "protocol": ["jsono"],
        "mmsi": ["310627000"],
    }

    explicit = store.lookup(services, "9241061", kind="imo", include_position=False)
    assert explicit["query"]["kind"] == "imo"
    assert explicit["include_position"] is False
    assert explicit["vessels"][0]["lat"] is None
    assert len(fake.calls) == 5


def test_parse_lookup_query_matrix():
    store = submodule("store")
    assert store.parse_lookup_query("IMO 9241061")[:2] == ("imo", "9241061")
    assert store.parse_lookup_query("mmsi: 310627000")[:2] == ("mmsi", "310627000")
    assert store.parse_lookup_query("  Queen   Mary 2 ")[:2] == ("name", "Queen Mary 2")
    assert store.parse_lookup_query("9241061")[:2] == ("imo", "9241061")
    assert store.parse_lookup_query("310627000")[:2] == ("mmsi", "310627000")
    assert store.parse_lookup_query("9241061", "imo")[:2] == ("imo", "9241061")
    for bad in (
        ("", "auto"),
        ("   ", "auto"),
        ("AB", "auto"),
        ("12345678", "auto"),
        ("IMO 12345", "auto"),
        ("9241061", "mmsi"),
        ("310627000", "imo"),
        ("Queen Mary", "imo"),
        ("IMO 9241061", "mmsi"),
        ("Queen Mary", "callsign"),
        ("x" * 81, "name"),
    ):
        with pytest.raises(store.VesselError) as exc:
            store.parse_lookup_query(bad[0], bad[1])
        assert exc.value.reason == "invalid_arguments", bad


def test_lookup_no_results_is_normal_not_an_error(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("/shipsearch", [])])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.lookup(_services(tmp_path), "No Such Vessel")
    assert result["ok"] is True and result["found"] is False
    assert result["count"] == 0 and result["matched"] == 0
    assert result["vessels"] == [] and result["truncated"] is False
    assert len(fake.calls) == 1


def test_lookup_truncates_and_respects_max_limit_setting(tmp_path, monkeypatch):
    store = submodule("store")
    rows = [
        dict(SEARCH_QM2, SHIPNAME=f"QUEEN {index}", MMSI=f"31062700{index}", SHIP_ID=str(100 + index))
        for index in range(4)
    ]
    fake = FakeFetcher([("/shipsearch", rows), ("/exportvessel/", POSITION_QM2)])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path, settings={"marinetraffic_api_key": KEY, "max_limit": 2})
    result = store.lookup(services, "QUEEN", limit=5)
    assert result["limit"] == 2
    assert result["matched"] == 4 and result["count"] == 2
    assert result["truncated"] is True
    assert any("more search match" in note for note in result["notes"])
    with pytest.raises(store.VesselError) as exc:
        store.lookup(services, "QUEEN", limit=51)
    assert exc.value.reason == "invalid_arguments"


def test_lookup_without_key_returns_tool_error(tmp_path):
    tools = submodule("tools")
    result = tools.handle_lookup(
        _services(tmp_path, settings={}), tools.LookupParams(query="Queen Mary")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "missing_api_key"
    assert "marinetraffic_api_key" in result.message
    assert "MARINETRAFFIC_API_KEY" in result.message


def test_lookup_handler_validates_blank_and_bad_queries(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    for bad in ("", "  ", "AB", "12345678", "IMO 12345"):
        result = tools.handle_lookup(services, tools.LookupParams(query=bad))
        assert isinstance(result, ToolError), bad
        assert result.details["reason"] == "invalid_arguments", bad


def test_lookup_keeps_identity_when_position_has_provider_error(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher(
        [
            ("/shipsearch", [SEARCH_QM2, SEARCH_QUEEN_R]),
            ("/exportvessel/", {"errors": [{"code": "54", "detail": "NO DATA"}]}),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = tools.handle_lookup(
        _services(tmp_path), tools.LookupParams(query="Queen", limit=2)
    )
    assert isinstance(result, dict)
    assert result["count"] == 2
    assert all(vessel["lat"] is None for vessel in result["vessels"])
    assert any("position unavailable" in note for note in result["notes"])


def test_lookup_uses_mmsi_when_ship_id_missing_and_skips_unidentifiable(tmp_path, monkeypatch):
    store = submodule("store")
    no_ship_id = {key: value for key, value in SEARCH_QM2.items() if key != "SHIP_ID"}
    unidentifiable = {"SHIPNAME": "MYSTERY BOAT", "IMO": "0", "MMSI": ""}
    fake = FakeFetcher(
        [
            ("/shipsearch", [no_ship_id, unidentifiable]),
            ("/exportvessel/", POSITION_QM2),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.lookup(_services(tmp_path), "Queen", limit=2)
    assert len(fake.calls) == 2
    assert _query(fake.calls[1]["url"])["mmsi"] == ["310627000"]
    assert "shipid" not in _query(fake.calls[1]["url"])
    assert any("position skipped" in note for note in result["notes"])
    assert result["vessels"][1]["name"] == "MYSTERY BOAT"
    assert result["vessels"][0]["mmsi"] == "310627000"


def test_lookup_aborts_on_position_auth_error(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher(
        [
            ("/shipsearch", [SEARCH_QM2]),
            (
                "/exportvessel/",
                store.VesselError(
                    "MarineTraffic request failed (HTTP 401): SERVICE KEY NOT FOUND (code 10)",
                    reason="auth",
                    status=401,
                    code="10",
                ),
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = tools.handle_lookup(_services(tmp_path), tools.LookupParams(query="Queen Mary"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "auth"
    assert result.details["status"] == 401
    assert result.details["code"] == "10"


def test_normalize_vessel_handles_sentinels_and_bad_values():
    store = submodule("store")
    item = store._normalize_vessel(
        {
            "MMSI": "123456789",
            "IMO": "0",
            "SHIPNAME": "  TEST   BOAT ",
            "LAT": "95.0",
            "LON": "-3.45",
            "SPEED": "-1",
            "HEADING": "511",
            "COURSE": "-1",
            "STATUS": "0",
            "TIMESTAMP": " 2026-01-01T00:00:00Z ",
            "FLAG": "CA",
            "TYPE_NAME": "Tug",
            "DESTINATION": "",
            "MT_URL": "javascript:alert(1)",
        }
    )
    assert item["imo"] is None and item["name"] == "TEST BOAT"
    assert item["lat"] is None and item["lon"] == -3.45
    assert item["speed"] is None
    assert item["heading"] is None and item["course"] is None
    assert item["destination"] is None
    assert item["last_seen"] == "2026-01-01T00:00:00Z"
    assert item["flag"] == "CA" and item["type"] == "Tug"
    assert item["marinetraffic_url"] is None


# ── nearby ────────────────────────────────────────────────────────────────────


def test_nearby_bbox_query_normalizes_sorts_and_skips_unpositioned(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("/exportvessels/", AREA_ROWS)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.nearby(
        _services(tmp_path),
        lamin=50.3,
        lomin=-3.6,
        lamax=50.7,
        lomax=-3.2,
        limit=10,
        timespan_minutes=30,
    )
    assert len(fake.calls) == 1
    scheme, netloc, path, query = _split(fake.calls[0]["url"])
    assert scheme == "https" and netloc == "services.marinetraffic.com"
    assert path == f"/api/exportvessels/{KEY}"
    assert query == {
        "v": ["8"],
        "protocol": ["jsono"],
        "msgtype": ["extended"],
        "MINLAT": ["50.300000"],
        "MAXLAT": ["50.700000"],
        "MINLON": ["-3.600000"],
        "MAXLON": ["-3.200000"],
        "timespan": ["30"],
    }
    assert fake.calls[0]["redact"] == (KEY,)
    assert result["query"]["mode"] == "bbox"
    assert result["query"]["lamin"] == pytest.approx(50.3)
    assert result["query"]["lomin"] == pytest.approx(-3.6)
    assert result["query"]["lamax"] == pytest.approx(50.7)
    assert result["query"]["lomax"] == pytest.approx(-3.2)
    assert result["query"]["timespan_minutes"] == 30
    assert result["count"] == 2 and result["matched"] == 2
    assert result["truncated"] is False
    first, second = result["vessels"]
    assert first["mmsi"] == "538006210" and first["name"] == "SUNNY STAR"
    assert first["flag"] == "MH" and first["type"] == "Oil/Chemical Tanker"
    assert first["speed"] == 4.2 and first["course"] == 49.0
    assert first["destination"] == "PIRAEUS ANCHORAGE"
    assert first["distance_km"] < second["distance_km"]
    assert second["mmsi"] == "355281000" and second["speed"] == 14.4
    assert any("no usable position" in note for note in result["notes"])
    assert result["provider"] == "MarineTraffic"
    assert "disclosure" in result

    truncated = store.nearby(
        _services(tmp_path),
        lamin=50.3,
        lomin=-3.6,
        lamax=50.7,
        lomax=-3.2,
        limit=1,
    )
    assert truncated["count"] == 1 and truncated["matched"] == 2
    assert truncated["truncated"] is True
    assert any("more vessel" in note for note in truncated["notes"])


def test_nearby_radius_converts_to_bbox(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("/exportvessels/", AREA_ROWS)])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path, settings={"marinetraffic_api_key": KEY, "max_limit": 50})
    result = store.nearby(services, lat=50.5, lon=-3.4, radius_km=25, limit=5)
    assert result["query"]["mode"] == "radius"
    assert result["query"]["lat"] == pytest.approx(50.5)
    assert result["query"]["lon"] == pytest.approx(-3.4)
    assert result["query"]["radius_km"] == pytest.approx(25.0)
    query = _query(fake.calls[-1]["url"])
    assert float(query["MINLAT"][0]) == pytest.approx(50.5 - 25 / 111.32, abs=1e-4)
    assert float(query["MAXLAT"][0]) == pytest.approx(50.5 + 25 / 111.32, abs=1e-4)
    dlon = 25 / (111.32 * math.cos(math.radians(50.5)))
    assert float(query["MINLON"][0]) == pytest.approx(-3.4 - dlon, abs=1e-4)
    assert float(query["MAXLON"][0]) == pytest.approx(-3.4 + dlon, abs=1e-4)
    assert "timespan" not in query
    assert result["vessels"][0]["mmsi"] == "538006210"
    assert any("bounding box" in note for note in result["notes"])


def test_nearby_argument_validation_returns_tool_error(tmp_path):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    cases = [
        {},
        {"lat": 50.0},
        {"lon": -3.0},
        {"radius_km": 10.0},
        {"lamin": 50.0, "lomin": -4.0},
        {"lamin": 51.0, "lomin": -4.0, "lamax": 50.0, "lomax": -3.0},
        {"lamin": 50.0, "lomin": 170.0, "lamax": 51.0, "lomax": -170.0},
        {"lat": 50.0, "lon": -3.0, "radius_km": 0.5},
        {"lat": 90.0, "lon": -3.0, "radius_km": 10.0},
        {"lat": 50.0, "lon": 179.5, "radius_km": 100.0},
        {
            "lat": 50.0,
            "lon": -3.0,
            "lamin": 50.0,
            "lomin": -4.0,
            "lamax": 51.0,
            "lomax": -2.0,
        },
    ]
    for kwargs in cases:
        result = tools.handle_nearby(services, tools.NearbyParams(**kwargs))
        assert isinstance(result, ToolError), kwargs
        assert result.details["reason"] == "invalid_arguments", kwargs
    with pytest.raises(store.VesselError) as exc:
        store.nearby(services, lat=50.0, lon=-3.0, radius_km=300.0)
    assert exc.value.reason == "invalid_arguments"


def test_nearby_without_key_returns_tool_error(tmp_path):
    tools = submodule("tools")
    result = tools.handle_nearby(
        _services(tmp_path, settings={}),
        tools.NearbyParams(lamin=50.0, lomin=-4.0, lamax=51.0, lomax=-3.0),
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "missing_api_key"


def test_nearby_provider_errors_map_to_tool_error(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher(
        [
            (
                "/exportvessels/",
                store.VesselError(
                    "MarineTraffic request failed (HTTP 403): forbidden",
                    reason="forbidden",
                    status=403,
                ),
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = tools.handle_nearby(
        _services(tmp_path),
        tools.NearbyParams(lamin=50.0, lomin=-4.0, lamax=51.0, lomax=-3.0),
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "forbidden"
    assert result.details["status"] == 403


def test_tool_params_reject_out_of_range_or_extra_values():
    tools = submodule("tools")
    with pytest.raises(Exception):
        tools.LookupParams(query="Queen Mary", limit=51)
    with pytest.raises(Exception):
        tools.LookupParams(query="Queen Mary", kind="callsign")
    with pytest.raises(Exception):
        tools.NearbyParams(lat=50.0, lon=-3.0, radius_km=300.0)
    with pytest.raises(Exception):
        tools.LookupParams(query="Queen Mary", unknown_field=True)


# ── CLI and TestHost ──────────────────────────────────────────────────────────


def test_cli_status_lookup_nearby_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/shipsearch", [SEARCH_QM2, SEARCH_QUEEN_R]),
            (
                "/exportvessel/",
                lambda url: POSITION_QM2 if "shipid=371681" in url else [],
            ),
            ("/exportvessels/", AREA_ROWS),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = FakeServices(
        profile_home=tmp_path,
        settings={"marinetraffic_api_key": KEY, "max_limit": 10},
    )
    with TestHost(module.plugin, services=services, plugin_id="vessel-watch") as host:
        root = host.run_command("vessel", {})
        assert root.status == 0 and "Usage:" in root.text

        status_result = host.run_command("vessel status", {"json": True})
        assert status_result.status == 0
        parsed = json.loads(status_result.text)
        assert parsed["configured"] is True
        assert parsed["api_key_source"] == "settings.marinetraffic_api_key"
        assert KEY not in status_result.text
        status_text = host.run_command("vessel status", {})
        assert status_text.status == 0
        assert "key configured" in status_text.text
        assert "paid API" in status_text.text

        lookup_json = host.run_command(
            "vessel lookup", {"query": "Queen Mary", "limit": 2, "json": True}
        )
        assert lookup_json.status == 0
        payload = json.loads(lookup_json.text)
        assert payload["count"] == 2
        assert payload["vessels"][0]["speed"] == 4.2
        assert KEY not in lookup_json.text

        lookup_text = host.run_command(
            "vessel lookup", {"query": "Queen Mary", "no_position": True}
        )
        assert lookup_text.status == 0
        assert "QUEEN MARY 2" in lookup_text.text
        assert "position unknown" in lookup_text.text

        nearby_json = host.run_command(
            "vessel nearby",
            {
                "lamin": 50.3,
                "lomin": -3.6,
                "lamax": 50.7,
                "lomax": -3.2,
                "limit": 1,
                "json": True,
            },
        )
        assert nearby_json.status == 0
        assert json.loads(nearby_json.text)["count"] == 1

        nearby_text = host.run_command(
            "vessel nearby", {"lat": 50.5, "lon": -3.4, "radius_km": 25, "limit": 1}
        )
        assert nearby_text.status == 0
        assert "within 25 km" in nearby_text.text
        assert "SUNNY STAR" in nearby_text.text

        failed = host.run_command("vessel lookup", {"query": "AB"})
        assert failed.status == 1 and failed.text.startswith("✗")
        failed_nearby = host.run_command("vessel nearby", {})
        assert failed_nearby.status == 1 and failed_nearby.text.startswith("✗")

        argv_lookup = host.run_command(
            "vessel lookup", ["Queen Mary", "--no-position", "--json"]
        )
        assert argv_lookup.status == 0
        assert json.loads(argv_lookup.text)["include_position"] is False

        tool_result = host.call_tool(
            "vessel_lookup",
            {"query": "Queen Mary", "limit": 2, "include_position": False},
        )
        assert tool_result["count"] == 2
        status_tool = host.call_tool("vessel_status", {})
        assert status_tool["configured"] is True


def test_cli_without_key_status_ok_then_lookup_and_nearby_fail(tmp_path):
    module = load_package()
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="vessel-watch") as host:
        status_result = host.run_command("vessel status", {"json": True})
        assert status_result.status == 0
        assert json.loads(status_result.text)["configured"] is False
        status_text = host.run_command("vessel status", {})
        assert status_text.status == 0
        assert "key not configured" in status_text.text
        failed = host.run_command("vessel lookup", {"query": "Queen Mary"})
        assert failed.status == 1 and failed.text.startswith("✗")
        assert "marinetraffic_api_key" in failed.text
        failed_nearby = host.run_command(
            "vessel nearby",
            {"lamin": 50.0, "lomin": -4.0, "lamax": 51.0, "lomax": -3.0},
        )
        assert failed_nearby.status == 1 and failed_nearby.text.startswith("✗")


def test_cli_nearby_accepts_bbox_as_argv_positionals(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("/exportvessels/", AREA_ROWS)]))
    services = FakeServices(
        profile_home=tmp_path, settings={"marinetraffic_api_key": KEY}
    )
    with TestHost(module.plugin, services=services, plugin_id="vessel-watch") as host:
        result = host.run_command(
            "vessel nearby", ["50.3", "-3.6", "50.7", "-3.2", "--limit", "1", "--json"]
        )
        assert result.status == 0
        payload = json.loads(result.text)
        assert payload["query"]["mode"] == "bbox"
        assert payload["count"] == 1
