"""Safety Feed: manifest, Socrata normalization, filtering, CLI and errors (offline)."""
from __future__ import annotations

import json
import urllib.parse
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from safety_feed_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 16, 0, tzinfo=UTC).timestamp()  # 08:00 PST

SEATTLE_ROWS = [
    {
        "address": "5320 S Wallace St",
        "type": "Water Job Minor",
        "datetime": "2027-01-02T07:48:00.000",
        "latitude": "47.497833",
        "longitude": "-122.266984",
        "report_location": {"type": "Point", "coordinates": [-122.266984, 47.497833]},
        "incident_number": "F270000637",
    },
    {
        "address": "123 Main St",
        "type": "Aid Response",
        "datetime": "2027-01-02T03:10:00.000",
        "latitude": None,
        "longitude": None,
        "report_location": {"type": "Point", "coordinates": [-122.3, 47.6]},
        "incident_number": "F270000001",
    },
    {
        "address": "Outside Window",
        "type": "Auto Fire Alarm",
        "datetime": "2027-01-02T01:00:00.000",
        "latitude": "47.5",
        "longitude": "-122.2",
        "incident_number": "F270000000",
    },
    {"type": "Missing time", "incident_number": "bad"},
    {
        "address": "Dup",
        "type": "Aid Response",
        "datetime": "2027-01-02T07:00:00.000",
        "latitude": "bad",
        "longitude": "bad",
        "incident_number": "F270000637",
    },
    "junk",
    {"datetime": "2027-01-02T04:00:00.000", "incident_number": "F270000002"},
]

SF_ROWS = [
    {
        "row_id": "162655004154",
        "incident_number": "260765943",
        "incident_id": "1626550",
        "incident_datetime": "2026-12-31T23:35:00.000",
        "incident_category": "Assault",
        "incident_description": "Battery, Of A Police Officer",
        "resolution": "Cite or Arrest Adult",
        "intersection": "GRANT AVE \\ VALLEJO ST",
        "latitude": "37.79877471923828",
        "longitude": "-122.4072036743164",
        "point": {"type": "Point", "coordinates": [-122.407203674, 37.798774719]},
        "data_as_of": "2027-01-01T09:36:45.000",
        "data_loaded_at": "2027-01-01T10:03:17.000",
    },
    {
        "row_id": "162655019090",
        "incident_number": "260765943",
        "incident_id": "1626550",
        "incident_datetime": "2026-12-31T23:35:00.000",
        "incident_category": "Disorderly Conduct",
        "resolution": "Cite or Arrest Adult",
        "intersection": "GRANT AVE \\ VALLEJO ST",
        "latitude": "37.79877471923828",
        "longitude": "-122.4072036743164",
        "data_as_of": "2027-01-01T09:36:45.000",
        "data_loaded_at": "2027-01-01T10:03:17.000",
    },
    {
        "row_id": "162655204134",
        "incident_number": "260765959",
        "incident_id": "1626552",
        "incident_datetime": "2026-12-31T21:00:00.000",
        "incident_category": "Assault",
        "incident_subcategory": "Simple Assault",
        "resolution": "Open or Active",
        "intersection": "MARKET ST",
        "latitude": None,
        "longitude": None,
        "point": {"type": "Point", "coordinates": [-122.41, 37.78]},
        "data_as_of": "2027-01-01T09:36:45.000",
        "data_loaded_at": "2027-01-01T10:03:17.000",
    },
    {
        "row_id": "z",
        "incident_number": "260765960",
        "incident_datetime": "2026-12-29T10:00:00.000",
        "incident_category": "Larceny Theft",
    },
    {
        "row_id": "y",
        "incident_datetime": "not-a-date",
        "incident_category": "Assault",
    },
]

SF_LATEST = [
    {
        "row_id": "162655004154",
        "incident_number": "260765943",
        "incident_datetime": "2026-12-31T23:35:00.000",
        "incident_category": "Assault",
        "data_as_of": "2027-01-01T09:36:45.000",
        "data_loaded_at": "2027-01-01T10:03:17.000",
    }
]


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


def _q(url):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


class _FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, (bytes, bytearray)):
            self._body = bytes(payload)
        else:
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
    assert names == ["safety_incidents", "safety_sources", "safety_status"]
    assert all(tool.toolset == "safety-feed" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: safety-feed" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "911" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "safety",
        "safety incidents",
        "safety sources",
        "safety status",
    ]


def test_status_and_sources_no_network(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, request_timeout_seconds=9)

    def fetch(url, headers):
        raise AssertionError("status/sources must not fetch")

    store = store_mod.SafetyStore(services, fetcher=fetch, clock=lambda: NOW)
    status = store.status()
    assert status["ok"] is True
    assert status["plugin"] == "safety-feed"
    assert status["version"] == "0.1.0"
    assert status["verified_at"] == "2027-01-02"
    assert status["checked_at"] == "2027-01-02T16:00:00Z"
    assert status["verified_cities"] == ["seattle", "sf"]
    assert status["supported_cities"] == ["seattle", "sf"]
    assert status["timeout_seconds"] == 9.0
    assert status["settings_errors"] == []
    assert [source["city"] for source in status["sources"]] == ["seattle", "sf"]
    assert all(source["verified"] is True for source in status["sources"])
    assert status["sources"][0]["dataset_id"] == "kzjm-xkqj"
    assert status["sources"][1]["dataset_id"] == "wg3w-h783"
    assert status["filters"]["since_hours"] == {"default": 6, "min": 1, "max": 48}
    assert status["filters"]["limit"] == {"default": 20, "min": 1, "max": 25}
    assert "call 911" in status["emergency"]
    ethics = " ".join(status["ethics"]).lower()
    assert "scanner audio" in ethics
    assert "personal identification" in ethics
    assert "call 911" in ethics
    assert "911" in status["disclaimer"]

    sources = store.sources()
    assert sources["ok"] is True
    assert sources["count"] == 2
    assert sources["supported_cities"] == ["seattle", "sf"]
    seattle, sf = sources["sources"]
    assert seattle["api_endpoint"] == "https://data.seattle.gov/resource/kzjm-xkqj.json"
    assert sf["api_endpoint"] == "https://data.sfgov.org/resource/wg3w-h783.json"
    assert sf["portal_url"].startswith("https://data.sf.gov/")
    assert seattle["fields"]["datetime"] == "datetime"
    assert sf["fields"]["status"].startswith("resolution")
    assert sf["fields"]["address"] == "intersection"
    assert sources["field_mapping"]["sf"]["type"] == "incident_category"
    assert "scanner audio" in sources["notes"][-1].lower()


def test_seattle_incidents_normalized_filtered_and_limited(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"data.seattle.gov/resource/kzjm-xkqj.json": SEATTLE_ROWS})
    services = _services(tmp_path, request_timeout_seconds=9)
    store = store_mod.SafetyStore(services, fetcher=fetch, clock=lambda: NOW)

    result = store.incidents("seattle")
    assert result["ok"] is True
    assert result["city"] == "seattle"
    assert result["label"] == "Seattle, WA"
    assert result["dataset_id"] == "kzjm-xkqj"
    assert result["source"] == "Seattle Fire Department Real-Time Fire 911 Dispatch"
    assert result["source_url"] == "https://data.seattle.gov/resource/kzjm-xkqj.json"
    assert result["fetched_at"] == "2027-01-02T16:00:00Z"
    assert result["since_hours"] == 6
    assert result["limit"] == 20
    assert result["type_filter"] is None
    assert result["retrieved"] == 7
    assert result["skipped"] == 2
    assert result["deduplicated"] == 1
    assert result["filtered_out"] == 1
    assert result["count"] == 3
    assert result["feed_latest_queried"] is False
    assert result["latest_incident_at"] == "2027-01-02T07:48:00.000"
    assert result["feed_latest_incident_at"] == "2027-01-02T07:48:00.000"
    assert result["feed_data_as_of"] is None
    assert result["timezone"] == "America/Los_Angeles"

    items = result["incidents"]
    assert [item["id"] for item in items] == ["F270000637", "F270000001", "F270000002"]
    first = items[0]
    assert set(first) == {
        "city", "id", "type", "address", "datetime", "lat", "lon",
        "status", "source", "source_url",
    }
    assert first["city"] == "seattle"
    assert first["type"] == "Water Job Minor"
    assert first["address"] == "5320 S Wallace St"
    assert first["datetime"] == "2027-01-02T07:48:00.000"
    assert first["lat"] == 47.497833 and first["lon"] == -122.266984
    assert first["status"] is None
    assert first["source"] == "Seattle Fire Department Real-Time Fire 911 Dispatch"
    assert first["source_url"] == "https://data.seattle.gov/resource/kzjm-xkqj.json"

    second = items[1]
    assert second["id"] == "F270000001"
    assert second["lat"] == 47.6 and second["lon"] == -122.3
    assert second["type"] == "Aid Response"

    third = items[2]
    assert third["type"] == "Unknown"
    assert third["address"] is None
    assert third["lat"] is None and third["lon"] is None

    assert len(calls) == 1
    url, headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https" and parsed.netloc == "data.seattle.gov"
    assert parsed.path == "/resource/kzjm-xkqj.json"
    query = _q(url)
    assert query == {
        "$where": ["datetime > '2027-01-02T02:00:00'"],
        "$order": ["datetime DESC"],
        "$limit": ["80"],
    }
    assert headers["User-Agent"].startswith("EvaSafetyFeed/0.1")
    assert headers["Accept"] == "application/json"
    assert "call 911" in result["disclaimer"]
    assert "Pacific" in result["note"]


def test_sf_incidents_dedupe_lag_fields_and_aliases(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {
            "data.sfgov.org/resource/wg3w-h783.json": SF_ROWS,
            "data.seattle.gov/resource/kzjm-xkqj.json": SEATTLE_ROWS,
        }
    )
    store = store_mod.SafetyStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    for alias in ("sf", "SF", "san-francisco", "San Francisco", "sfgov"):
        result = store.incidents(alias, since_hours=48)
        assert result["city"] == "sf"
        assert result["label"] == "San Francisco, CA"
        assert result["source"] == "San Francisco Police Department Incident Reports"
        url = calls[-1][0]
        assert url.startswith("https://data.sfgov.org/resource/wg3w-h783.json?")
        query = _q(url)
        assert query["$where"] == ["incident_datetime > '2026-12-31T08:00:00'"]
        assert query["$order"] == ["incident_datetime DESC, row_id DESC"]
        assert query["$limit"] == ["80"]

    result = store.incidents("sf", since_hours=48)
    assert result["retrieved"] == 5
    assert result["skipped"] == 1
    assert result["deduplicated"] == 1
    assert result["filtered_out"] == 1
    assert result["count"] == 2
    assert result["feed_data_as_of"] == "2027-01-01T09:36:45.000"
    assert result["feed_data_loaded_at"] == "2027-01-01T10:03:17.000"
    assert result["feed_latest_queried"] is False
    items = result["incidents"]
    assert [item["id"] for item in items] == ["260765943", "260765959"]
    first = items[0]
    assert first["city"] == "sf"
    assert first["type"] == "Assault"
    assert first["address"] == "GRANT AVE \\ VALLEJO ST"
    assert first["datetime"] == "2026-12-31T23:35:00.000"
    assert first["lat"] == 37.798775 and first["lon"] == -122.407204
    assert first["status"] == "Cite or Arrest Adult"
    second = items[1]
    assert second["type"] == "Assault"
    assert second["address"] == "MARKET ST"
    assert second["lat"] == 37.78 and second["lon"] == -122.41
    assert second["status"] == "Open or Active"

    sea = store.incidents("Sea")
    assert sea["city"] == "seattle"
    assert calls[-1][0].startswith("https://data.seattle.gov/resource/kzjm-xkqj.json?")

    for bad in ("chicago", "toronto", "atlantis", " "):
        with pytest.raises(store_mod.SafetyError) as info:
            store.incidents(bad)
        assert info.value.reason in ("unknown_city", "invalid_city")
    assert "seattle" in str(info.value) and "sf" in str(info.value)


def test_type_filter_is_encoded_safely_and_combined(tmp_path):
    store_mod = submodule("store")
    calls = []

    def fetch(url, headers):
        calls.append(url)
        return []

    store = store_mod.SafetyStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    # Empty results trigger the one-row latest fallback; both queries carry the clause.
    result = store.incidents("seattle", type="x' OR 1=1 --", limit=5)
    assert result["count"] == 0
    assert result["feed_latest_queried"] is True
    assert len(calls) == 2
    main_where = _q(calls[0])["$where"][0]
    assert main_where.startswith("datetime > '2027-01-02T02:00:00' AND ")
    assert main_where.endswith("contains(lower(type), 'x'' or 1=1 --')")
    latest_where = _q(calls[1])["$where"][0]
    assert latest_where == "contains(lower(type), 'x'' or 1=1 --')"
    assert _q(calls[1])["$limit"] == ["1"]
    assert result["type_filter"] == "x' OR 1=1 --"
    assert _q(calls[0])["$limit"] == ["20"]  # max(5 * 4, 20)

    result = store.incidents("sf", type="  Assault  ", limit=25)
    assert result["type_filter"] == "Assault"
    where = _q(calls[-2])["$where"][0]
    assert where == (
        "incident_datetime > '2027-01-02T02:00:00' AND "
        "contains(lower(incident_category), 'assault')"
    )
    assert _q(calls[-2])["$limit"] == ["100"]  # min(max(25 * 4, 20), 100)

    # contains() treats % and _ literally (no LIKE wildcard semantics).
    store.incidents("seattle", type="%_ fire")
    where = _q(calls[-2])["$where"][0]
    assert "contains(lower(type), '%_ fire')" in where

    store.incidents("seattle", type="   ")
    assert "contains(" not in _q(calls[-2])["$where"][0]

    for bad_type in ("x" * 81, "bad\x00type"):
        with pytest.raises(store_mod.SafetyError) as info:
            store.incidents("seattle", type=bad_type)
        assert info.value.reason == "invalid_type"


def test_client_side_filter_and_dedupe_with_type_filter(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"data.sfgov.org/resource/wg3w-h783.json": SF_ROWS})
    store = store_mod.SafetyStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.incidents("sf", since_hours=48, type="assault")
    # row 2 (Disorderly Conduct) and row 4 (outside window) are filtered out client-side.
    assert result["count"] == 2
    assert result["filtered_out"] == 2
    assert result["deduplicated"] == 0
    assert [item["id"] for item in result["incidents"]] == ["260765943", "260765959"]
    assert all(item["type"] == "Assault" for item in result["incidents"])
    assert len(calls) == 1


def test_empty_window_reports_feed_latest_and_lag_honestly(tmp_path):
    store_mod = submodule("store")
    calls = []

    def fetch(url, headers):
        calls.append(url)
        if _q(url).get("$limit") == ["1"]:
            return SF_LATEST
        return []

    store = store_mod.SafetyStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.incidents("sf", since_hours=6)
    assert result["ok"] is True
    assert result["count"] == 0
    assert result["incidents"] == []
    assert result["feed_latest_queried"] is True
    assert result["feed_latest_incident_at"] == "2026-12-31T23:35:00.000"
    assert result["feed_data_as_of"] == "2027-01-01T09:36:45.000"
    assert result["feed_data_loaded_at"] == "2027-01-01T10:03:17.000"
    assert "No matching incidents in the last 6h window" in result["note"]
    assert "feed may lag" in result["note"]
    assert len(calls) == 2
    assert "$where" in _q(calls[0])
    assert "$where" not in _q(calls[1])

    # A failure in the optional lag check must not turn the main result into an error.
    def flaky(url, headers):
        calls.append(url)
        if _q(url).get("$limit") == ["1"]:
            raise RuntimeError("latest failed")
        return []

    store2 = store_mod.SafetyStore(_services(tmp_path), fetcher=flaky, clock=lambda: NOW)
    result2 = store2.incidents("sf")
    assert result2["ok"] is True
    assert result2["count"] == 0
    assert result2["feed_latest_incident_at"] is None
    assert "Latest-item check failed" in result2["note"]


def test_limit_clamping_and_argument_validation(tmp_path):
    store_mod = submodule("store")
    rows = SEATTLE_ROWS * 1
    fetch, calls = _fetcher({"data.seattle.gov": rows})
    store = store_mod.SafetyStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.incidents("seattle", since_hours=999, limit=999)
    assert result["since_hours"] == 48
    assert result["limit"] == 25
    assert _q(calls[0][0])["$limit"] == ["100"]
    assert _q(calls[0][0])["$where"] == ["datetime > '2026-12-31T08:00:00'"]
    result = store.incidents("seattle", since_hours=0, limit=0)
    assert result["since_hours"] == 1
    assert result["limit"] == 1
    result = store.incidents("seattle", since_hours=None, limit=None)
    assert result["since_hours"] == 6 and result["limit"] == 20
    for bad in ("abc", True):
        with pytest.raises(store_mod.SafetyError) as info:
            store.incidents("seattle", since_hours=bad)
        assert info.value.reason == "invalid_argument"


def test_upstream_failures_stay_toolerrors(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")

    fetch, _ = _fetcher({"data.seattle.gov": RuntimeError("boom")})
    store = store_mod.SafetyStore(_services(tmp_path), fetcher=fetch)
    with pytest.raises(store_mod.SafetyError) as info:
        store.incidents("seattle")
    assert info.value.reason == "network"

    fetch, _ = _fetcher({"data.seattle.gov": {"error": True, "message": "Unrecognized arguments"}})
    store = store_mod.SafetyStore(_services(tmp_path), fetcher=fetch)
    with pytest.raises(store_mod.SafetyError) as info:
        store.incidents("seattle")
    assert info.value.reason == "upstream_error"
    assert "Unrecognized arguments" in str(info.value)

    for bad_payload in ({"wrong": []}, "not a list", None):
        fetch, _ = _fetcher({"data.seattle.gov": bad_payload})
        store = store_mod.SafetyStore(_services(tmp_path), fetcher=fetch)
        with pytest.raises(store_mod.SafetyError) as info:
            store.incidents("seattle")
        assert info.value.reason == "bad_upstream_response"

    fetch, _ = _fetcher({"data.seattle.gov": b"<html>oops</html>"})
    store = store_mod.SafetyStore(_services(tmp_path), fetcher=fetch)
    with pytest.raises(store_mod.SafetyError) as info:
        store.incidents("seattle")
    assert info.value.reason == "bad_upstream_response"

    services = _services(tmp_path)
    unknown = tools_mod.incidents(services, tools_mod.IncidentsParams(city="chicago"))
    assert isinstance(unknown, ToolError)
    assert unknown.details["reason"] == "unknown_city"

    def boom(self, *args, **kwargs):
        raise store_mod.SafetyError("Seattle feed: HTTP 503.", reason="http")

    monkeypatch.setattr(store_mod.SafetyStore, "incidents", boom)
    result = tools_mod.incidents(services, tools_mod.IncidentsParams(city="seattle"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "http"
    assert "HTTP 503" in str(result.message)

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.SafetyStore, "incidents", kaboom)
    generic = tools_mod.incidents(services, tools_mod.IncidentsParams(city="seattle"))
    assert isinstance(generic, ToolError)
    assert generic.details["reason"] == "error"
    assert "RuntimeError" in str(generic.message)

    for method_name, handler in (("status", tools_mod.status), ("sources", tools_mod.sources)):
        monkeypatch.setattr(store_mod.SafetyStore, method_name, kaboom)
        generic = handler(services)
        assert isinstance(generic, ToolError)
        assert generic.details["reason"] == "error"
        assert "RuntimeError" in str(generic.message)


def test_params_validation_defaults_and_datetime_helpers(tmp_path):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    from pydantic import ValidationError

    defaults = tools_mod.IncidentsParams(city="seattle")
    assert defaults.since_hours == 6
    assert defaults.limit == 20
    assert defaults.type is None
    with pytest.raises(ValidationError):
        tools_mod.IncidentsParams(city="seattle", since_hours=49)
    with pytest.raises(ValidationError):
        tools_mod.IncidentsParams(city="seattle", since_hours=0)
    with pytest.raises(ValidationError):
        tools_mod.IncidentsParams(city="seattle", limit=26)
    with pytest.raises(ValidationError):
        tools_mod.IncidentsParams(city="seattle", limit=0)
    with pytest.raises(ValidationError):
        tools_mod.IncidentsParams(city="")
    with pytest.raises(ValidationError):
        tools_mod.IncidentsParams(city="seattle", type="x" * 81)

    assert store_mod._parse_published_local("2027-01-02T07:48:00.000") == datetime(
        2027, 1, 2, 7, 48
    )
    assert store_mod._parse_published_local("2027-01-02T15:00:00Z") == datetime(
        2027, 1, 2, 7, 0
    )
    assert store_mod._parse_published_local("summer") is None
    assert store_mod._coord_pair("bad", "1") == (None, None)
    assert store_mod._coord_pair("91", "0") == (None, None)
    assert store_mod._clean(" a\n b ") == "a b"


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    state = {"payload": SEATTLE_ROWS}
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        payload = state["payload"]
        if isinstance(payload, Exception):
            raise payload
        return _FakeResponse(payload)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=9)
    store = store_mod.SafetyStore(services, clock=lambda: NOW)
    result = store.incidents("seattle", limit=5)
    assert result["count"] == 3
    assert captured["url"].startswith("https://data.seattle.gov/resource/kzjm-xkqj.json?")
    query = _q(captured["url"])
    assert query["$limit"] == ["20"]
    assert captured["headers"]["user-agent"].startswith("EvaSafetyFeed/0.1")
    assert captured["headers"]["accept"] == "application/json"
    assert captured["timeout"] == 9.0
    assert captured["method"] == "GET"

    def http_error(request, timeout=None):
        raise store_mod.urllib.error.HTTPError(
            request.full_url, 503, "Service Unavailable", {}, None
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_error)
    with pytest.raises(store_mod.SafetyError) as info:
        store.incidents("seattle")
    assert info.value.reason == "http"
    assert "HTTP 503" in str(info.value)

    def rate_limited(request, timeout=None):
        raise store_mod.urllib.error.HTTPError(
            request.full_url, 429, "Too Many Requests", {}, None
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", rate_limited)
    with pytest.raises(store_mod.SafetyError) as info:
        store.incidents("seattle")
    assert info.value.reason == "rate_limited"

    def url_error(request, timeout=None):
        raise store_mod.urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.SafetyError) as info:
        store.incidents("seattle")
    assert info.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"<html>not json</html>"),
    )
    with pytest.raises(store_mod.SafetyError) as info:
        store.incidents("seattle")
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(SEATTLE_ROWS),
    )
    with pytest.raises(store_mod.SafetyError) as info:
        store.incidents("seattle")
    assert info.value.reason == "too_large"


def test_cli_commands_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="safety-feed", services=services)

    root_cmd = _cli_handler(module, "safety")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva safety status" in root_result.text
    assert "call 911" in root_result.text

    status_cmd = _cli_handler(module, "safety status")
    status_result = status_cmd(ctx, {})
    assert status_result.status == 0
    assert "Safety Feed: 2 verified feed(s) (seattle, sf)" in status_result.text
    assert "call 911" in status_result.text
    json_status = status_cmd(ctx, {"json": True})
    assert json_status.status == 0
    parsed = json.loads(json_status.text)
    assert parsed["ok"] is True
    assert parsed["verified_cities"] == ["seattle", "sf"]

    sources_cmd = _cli_handler(module, "safety sources")
    sources_result = sources_cmd(ctx, {})
    assert sources_result.status == 0
    assert "kzjm-xkqj" in sources_result.text and "wg3w-h783" in sources_result.text
    assert json.loads(sources_cmd(ctx, {"json": True}).text)["count"] == 2

    incidents_cmd = _cli_handler(module, "safety incidents")
    missing = incidents_cmd(ctx, {"city": None})
    assert missing.status == 1 and missing.text.startswith("✗") and "--city" in missing.text

    def fake_fetch(self, source, url, *, headers=None):
        if "data.sfgov.org" in url:
            if _q(url).get("$limit") == ["1"]:
                return SF_LATEST
            return SF_ROWS
        return SEATTLE_ROWS

    monkeypatch.setattr(store_mod.SafetyStore, "_fetch_json", fake_fetch)

    human = incidents_cmd(
        ctx,
        {
            "city": "seattle",
            "since_hours": 6,
            "type": None,
            "limit": 5,
            "json": False,
        },
    )
    assert human.status == 0
    assert "Safety incidents (seattle): 3 item(s)" in human.text
    assert "F270000637" in human.text
    assert "call 911" in human.text

    as_json = incidents_cmd(
        ctx,
        {"city": "seattle", "since_hours": 6, "type": None, "limit": 5, "json": True},
    )
    assert as_json.status == 0
    payload = json.loads(as_json.text)
    assert payload["count"] == 3
    assert payload["query"]["since_hours"] == 6

    empty = incidents_cmd(
        ctx,
        {"city": "sf", "since_hours": 1, "type": None, "limit": 5, "json": False},
    )
    assert empty.status == 0
    assert "No matching incidents" in empty.text
    assert "2026-12-31T23:35:00.000" in empty.text

    unknown = incidents_cmd(
        ctx,
        {"city": "chicago", "since_hours": 6, "type": None, "limit": 5, "json": False},
    )
    assert unknown.status == 1 and unknown.text.startswith("✗")
    assert "seattle" in unknown.text and "sf" in unknown.text

    def boom(self, *args, **kwargs):
        raise store_mod.SafetyError("Seattle Real Time Fire 911 Calls (seattle): HTTP 503.", reason="http")

    monkeypatch.setattr(store_mod.SafetyStore, "_fetch_json", boom)
    failed = incidents_cmd(
        ctx,
        {"city": "seattle", "since_hours": 6, "type": None, "limit": 5, "json": False},
    )
    assert failed.status == 1 and failed.text.startswith("✗")
    assert "HTTP 503" in failed.text
