"""Civic 311: manifest, Open511/Open311 normalization, registry, CLI (offline)."""
from __future__ import annotations

import json
import urllib.parse
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from civic_311_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 6, 0, tzinfo=UTC).timestamp()

ROAD_EVENTS = {
    "events": [
        {
            "id": "drivebc.ca/1",
            "headline": "INCIDENT",
            "status": "ACTIVE",
            "severity": "MAJOR",
            "event_type": "INCIDENT",
            "description": "Multi-line\nclosure",
            "created": "2027-01-01T00:00:00-08:00",
            "updated": "2027-01-02T05:00:00-08:00",
            "geography": {"type": "Point", "coordinates": [-123.1, 49.25]},
            "roads": [{"name": "Highway 99"}],
            "url": "https://api.open511.gov.bc.ca/events/drivebc.ca/1",
        },
        {
            "id": "drivebc.ca/2",
            "headline": "CONSTRUCTION",
            "status": "ACTIVE",
            "severity": "MINOR",
            "event_type": "CONSTRUCTION",
            "description": "Line closure",
            "updated": "2027-01-02T06:00:00-08:00",
            "geography": {
                "type": "LineString",
                "coordinates": [[-123.0, 49.0], [-122.0, 50.0]],
            },
            "roads": [{"name": "Highway 1"}, {"name": "Highway 1"}],
            "url": "javascript:alert(1)",
        },
        {
            "id": "drivebc.ca/3",
            "headline": "ROAD_CONDITION",
            "status": "ACTIVE",
            "severity": "MODERATE",
            "event_type": "ROAD_CONDITION",
            "description": "Fog",
            "created": "2027-01-02T01:00:00-08:00",
            "geography": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [-124.0, 48.0],
                        [-122.0, 48.0],
                        [-122.0, 50.0],
                        [-124.0, 50.0],
                        [-124.0, 48.0],
                    ]
                ],
            },
            "roads": [],
        },
        {
            "id": "drivebc.ca/1",
            "headline": "DUPLICATE",
            "status": "ACTIVE",
            "severity": "MINOR",
            "updated": "2027-01-03T00:00:00Z",
            "geography": {"type": "Point", "coordinates": [-120.0, 49.0]},
        },
        {"id": "", "headline": "missing id"},
        {"headline": "no id at all"},
    ],
    "pagination": {"offset": "0"},
}

SERVICES = [
    {
        "service_code": "CODE1",
        "service_name": "Pothole",
        "description": "Fix pothole",
        "group": "Streets",
        "type": "realtime",
        "metadata": False,
        "keywords": "road, street",
    },
    {"service_code": "CODE2", "service_name": "Graffiti"},
    {"service_code": "CODE1", "service_name": "Duplicate"},
    {"service_name": "No code"},
    "junk",
    {"service_code": "CODE3", "service_name": "Metadata service", "metadata": True},
]

REQUESTS = [
    {
        "service_request_id": "REQ-1",
        "status": "open",
        "service_code": "CODE1",
        "service_name": "Pothole",
        "description": "Deep\npothole",
        "address": "123 Main St",
        "lat": 42.3,
        "long": -71.1,
        "requested_datetime": "2027-01-02T01:00:00Z",
        "updated_datetime": "2027-01-02T02:00:00Z",
    },
    {
        "service_request_id": "REQ-2",
        "status": "OPEN",
        "service_code": "CODE2",
        "lat": None,
        "long": None,
        "address": "",
        "requested_datetime": "2027-01-01T01:00:00Z",
    },
    {"service_request_id": "REQ-1", "status": "open", "service_code": "CODE1"},
    {
        "service_request_id": "REQ-3",
        "status": "closed",
        "service_code": "CODE2",
        "lat": "bad",
        "long": "-71.0",
        "requested_datetime": "2026-12-31T00:00:00Z",
        "updated_datetime": "2027-01-01T00:00:00Z",
    },
    {"service_code": "CODE1"},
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
    assert names == sorted(
        ["civic_status", "civic_road_events", "civic_311_services", "civic_311_requests"]
    )
    assert all(tool.toolset == "civic-311" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: civic-311" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    for key in ("open511_base", "cities", "request_timeout_seconds"):
        assert f"  {key}:" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "civic",
        "civic requests",
        "civic roads",
        "civic services",
        "civic status",
    ]


def test_status_registry_verified_flags_and_timeout(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, request_timeout_seconds=9)
    calls = []

    def fetch(url, headers):
        calls.append(url)
        raise AssertionError("status must not fetch")

    store = store_mod.CivicStore(services, fetcher=fetch, clock=lambda: NOW)
    result = store.status()
    assert result["ok"] is True
    assert result["plugin"] == "civic-311"
    assert result["version"] == "0.1.0"
    assert result["timeout_seconds"] == 9.0
    assert result["settings"]["request_timeout_seconds"] == 9
    assert result["settings_errors"] == []
    assert result["open511"]["base_url"] == "https://api.open511.gov.bc.ca"
    assert result["open511"]["verified"] is True
    assert result["open511"]["verified_at"] == "2027-01-02"
    assert result["open511"]["jurisdiction_id"] == "drivebc.ca"
    assert result["open511"]["max_limit"] == 50
    assert result["verified_cities"] == ["boston", "chicago", "san-francisco"]
    assert result["link_only_cities"] == ["montreal", "vancouver"]
    assert result["unavailable_cities"] == ["ottawa", "surrey", "toronto"]
    assert result["cities"]["boston"]["verified"] is True
    assert result["cities"]["boston"]["base_url"] == "https://311.boston.gov/open311/v2"
    assert result["cities"]["boston"]["verified_at"] == "2027-01-02"
    assert result["cities"]["chicago"]["base_url"].startswith("http://")
    assert result["cities"]["san-francisco"]["jurisdiction_id"] is None
    for slug in ("montreal", "vancouver", "ottawa", "surrey", "toronto"):
        assert result["cities"][slug]["verified"] is False
        assert result["cities"][slug]["base_url"] is None
        assert result["cities"][slug]["portal_url"].startswith("http")
    assert calls == []


def test_road_events_normalized_sorted_and_filtered(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.open511.gov.bc.ca/events": ROAD_EVENTS})
    store = store_mod.CivicStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.road_events(limit=10)
    assert result["ok"] is True
    assert result["source"] == "open511"
    assert result["base_url"] == "https://api.open511.gov.bc.ca"
    assert result["jurisdiction"] == "bc"
    assert result["fetched_at"] == "2027-01-02T06:00:00Z"
    assert result["retrieved"] == 6
    assert result["skipped"] == 2
    assert result["count"] == 3
    assert [event["id"] for event in result["events"]] == [
        "drivebc.ca/1",
        "drivebc.ca/3",
        "drivebc.ca/2",
    ]

    first = result["events"][0]
    assert first["road"] == "Highway 99"
    assert first["title"] == "INCIDENT"
    assert first["description"] == "Multi-line closure"
    assert first["status"] == "active"
    assert first["severity"] == "major"
    assert first["event_type"] == "incident"
    assert first["lat"] == 49.25 and first["lon"] == -123.1
    assert first["updated"] == "2027-01-02T05:00:00-08:00"
    assert first["url"] == "https://api.open511.gov.bc.ca/events/drivebc.ca/1"

    second = result["events"][1]
    assert second["id"] == "drivebc.ca/3"
    assert second["severity"] == "moderate"
    assert second["lat"] == 49.0 and second["lon"] == -123.0
    assert second["updated"] == "2027-01-02T01:00:00-08:00"
    assert second["road"] is None
    assert second["url"] is None

    third = result["events"][2]
    assert third["id"] == "drivebc.ca/2"
    assert third["road"] == "Highway 1"
    assert third["lat"] == 49.5 and third["lon"] == -122.5
    assert third["url"] is None

    assert len(calls) == 1
    url, headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https" and parsed.netloc == "api.open511.gov.bc.ca"
    assert parsed.path == "/events"
    query = urllib.parse.parse_qs(parsed.query)
    assert query == {
        "format": ["json"],
        "status": ["ACTIVE"],
        "limit": ["10"],
        "jurisdiction": ["drivebc.ca"],
    }
    assert headers["User-Agent"].startswith("EvaCivic311/0.1")
    assert headers["Accept"] == "application/json"
    assert "Open Government Licence - British Columbia" in result["note"]


def test_road_events_bbox_jurisdiction_limit_and_validation(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.open511.gov.bc.ca/events": ROAD_EVENTS})
    store = store_mod.CivicStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    result = store.road_events(
        jurisdiction="all", bbox="-123.5,49.0,-122.5,49.5", limit=5
    )
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)
    assert "jurisdiction" not in query
    assert query["bbox"] == ["-123.5000,49.0000,-122.5000,49.5000"]
    assert query["limit"] == ["5"]
    assert result["jurisdiction"] == "all"
    assert result["query"]["bbox"] == "-123.5000,49.0000,-122.5000,49.5000"

    limit_result = store.road_events(limit=1)
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)
    assert query["limit"] == ["1"]
    assert [event["id"] for event in limit_result["events"]] == ["drivebc.ca/1"]

    clamp_result = store.road_events(limit=999)
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)
    assert query["limit"] == ["50"]
    assert clamp_result["query"]["limit"] == 50

    store.road_events(jurisdiction="BC")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)
    assert query["jurisdiction"] == ["drivebc.ca"]

    store.road_events(jurisdiction="drivebc.ca")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)
    assert query["jurisdiction"] == ["drivebc.ca"]

    for bad_bbox in ("1,2,3", "49,-123,50,-122", "0,0,0,1", "a,b,c,d"):
        with pytest.raises(store_mod.CivicError) as info:
            store.road_events(bbox=bad_bbox)
        assert info.value.reason == "invalid_bbox"

    for bad_jurisdiction in ("bad jurisdiction", "https://evil.example", "../etc", "a..b"):
        with pytest.raises(store_mod.CivicError) as info:
            store.road_events(jurisdiction=bad_jurisdiction)
        assert info.value.reason == "invalid_jurisdiction"


def test_road_events_custom_base_and_invalid_settings(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"open511.example.org/events": ROAD_EVENTS})
    services = _services(tmp_path, open511_base="https://open511.example.org/")
    store = store_mod.CivicStore(services, fetcher=fetch, clock=lambda: NOW)

    result = store.road_events(limit=3)
    url = calls[0][0]
    assert url.startswith("https://open511.example.org/events?")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert "jurisdiction" not in query
    assert result["jurisdiction"] == "all"
    assert result["base_url"] == "https://open511.example.org"
    assert "Open511 data from open511.example.org" in result["note"]

    store.road_events(jurisdiction="bc")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)
    assert query["jurisdiction"] == ["drivebc.ca"]

    status = store.status()
    assert status["open511"]["base_url"] == "https://open511.example.org"
    assert status["open511"]["verified"] is False
    assert status["open511"]["jurisdiction_id"] is None
    assert status["open511"]["valid"] is True
    assert status["settings"]["open511_base"] == "https://open511.example.org/"

    for bad_base in (
        "http://api.open511.gov.bc.ca",
        "https://localhost:8080",
        "https://api.open511.gov.bc.ca/?x=1",
        "https://user:pass@api.open511.gov.bc.ca",
        "ftp://api.open511.gov.bc.ca",
    ):
        bad_store = store_mod.CivicStore(_services(tmp_path, open511_base=bad_base))
        with pytest.raises(store_mod.CivicError) as info:
            bad_store.road_events()
        assert info.value.reason == "invalid_settings"
        bad_status = bad_store.status()
        assert bad_status["open511"]["valid"] is False
        assert bad_status["settings_errors"]


def test_road_events_upstream_failures_stay_toolerrors(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")

    fetch, _ = _fetcher({"api.open511.gov.bc.ca/events": RuntimeError("boom")})
    store = store_mod.CivicStore(_services(tmp_path), fetcher=fetch)
    with pytest.raises(store_mod.CivicError) as info:
        store.road_events()
    assert info.value.reason == "network"

    fetch, _ = _fetcher({"api.open511.gov.bc.ca/events": {"wrong": []}})
    store = store_mod.CivicStore(_services(tmp_path), fetcher=fetch)
    with pytest.raises(store_mod.CivicError) as info:
        store.road_events()
    assert info.value.reason == "bad_upstream_response"

    fetch, _ = _fetcher({"api.open511.gov.bc.ca/events": {"events": None}})
    store = store_mod.CivicStore(_services(tmp_path), fetcher=fetch)
    with pytest.raises(store_mod.CivicError) as info:
        store.road_events()
    assert info.value.reason == "bad_upstream_response"

    fetch, calls = _fetcher({})
    store = store_mod.CivicStore(_services(tmp_path), fetcher=fetch)
    with pytest.raises(store_mod.CivicError) as info:
        store.road_events()
    assert info.value.reason == "network"
    assert len(calls) == 1


def test_services_verified_cities_and_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {
            "311.boston.gov/open311/v2/services.json": SERVICES,
            "311api.cityofchicago.org/open311/v2/services.json": SERVICES,
            "mobile311.sfgov.org/open311/v2/services.json": SERVICES,
        }
    )
    store = store_mod.CivicStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    result = store.services("boston")
    assert result["count"] == 3
    assert result["skipped"] == 2
    assert result["city"] == "boston"
    assert result["label"] == "Boston, MA"
    assert result["fetched_at"] == "2027-01-02T06:00:00Z"
    assert [item["service_code"] for item in result["services"]] == ["CODE1", "CODE2", "CODE3"]
    first = result["services"][0]
    assert first == {
        "service_code": "CODE1",
        "name": "Pothole",
        "description": "Fix pothole",
        "group": "Streets",
        "type": "realtime",
        "metadata": False,
        "keywords": "road, street",
    }
    second = result["services"][1]
    assert second["name"] == "Graffiti"
    assert second["description"] is None
    assert "group" not in second
    assert result["services"][2]["metadata"] is True
    assert calls[0][0] == "https://311.boston.gov/open311/v2/services.json"

    store.services("SF")
    assert calls[-1][0] == "https://mobile311.sfgov.org/open311/v2/services.json"
    assert "jurisdiction_id" not in calls[-1][0]

    store.services("chicago")
    assert calls[-1][0] == "http://311api.cityofchicago.org/open311/v2/services.json"


def test_services_link_only_unavailable_unknown_and_toolerror(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    calls = []

    def fetch(url, headers):
        calls.append(url)
        raise AssertionError("must not fetch for unverified cities")

    store = store_mod.CivicStore(_services(tmp_path), fetcher=fetch)

    with pytest.raises(store_mod.CivicError) as info:
        store.services("montreal")
    assert info.value.reason == "link_only"
    assert "donnees.montreal.ca" in str(info.value)
    assert "No confirmed Open311 endpoint" in str(info.value)

    with pytest.raises(store_mod.CivicError) as info:
        store.services("vancouver")
    assert info.value.reason == "link_only"
    assert "opendata.vancouver.ca" in str(info.value)

    with pytest.raises(store_mod.CivicError) as info:
        store.services("toronto")
    assert info.value.reason == "unavailable"
    assert "toronto.ca" in str(info.value)

    with pytest.raises(store_mod.CivicError) as info:
        store.services("ottawa")
    assert info.value.reason == "unavailable"

    with pytest.raises(store_mod.CivicError) as info:
        store.services("surrey")
    assert info.value.reason == "unavailable"

    with pytest.raises(store_mod.CivicError) as info:
        store.services("atlantis")
    assert info.value.reason == "unknown_city"
    assert "boston" in str(info.value) and "verified" in str(info.value)

    services = _services(tmp_path)
    result = tools_mod.services_lookup(services, tools_mod.ServicesParams(city="montreal"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "link_only"
    result = tools_mod.services_lookup(services, tools_mod.ServicesParams(city="toronto"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "unavailable"
    result = tools_mod.requests_lookup(services, tools_mod.RequestsParams(city="montreal"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "link_only"
    assert calls == []


def test_requests_filters_normalization_and_limit(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"boston.gov/open311/v2/requests.json": REQUESTS})
    store = store_mod.CivicStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    result = store.requests("boston", limit=10)
    assert result["ok"] is True
    assert result["source"] == "open311"
    assert result["city"] == "boston"
    assert result["status"] == "open"
    assert result["retrieved"] == 5
    assert result["skipped"] == 1
    assert result["count"] == 3
    assert result["fetched_at"] == "2027-01-02T06:00:00Z"
    assert result["query"] == {
        "status": "open",
        "service_code": None,
        "page": 1,
        "page_size": 10,
        "limit": 10,
    }
    first = result["requests"][0]
    assert first["id"] == "REQ-1"
    assert first["service_code"] == "CODE1"
    assert first["status"] == "open"
    assert first["address"] == "123 Main St"
    assert first["lat"] == 42.3 and first["lon"] == -71.1
    assert first["requested_at"] == "2027-01-02T01:00:00Z"
    assert first["updated_at"] == "2027-01-02T02:00:00Z"
    assert first["description"] == "Deep pothole"
    assert first["service_name"] == "Pothole"
    second = result["requests"][1]
    assert second["id"] == "REQ-2"
    assert second["status"] == "open"
    assert second["lat"] is None and second["lon"] is None
    assert second["address"] is None and second["description"] is None
    assert second["updated_at"] == "2027-01-01T01:00:00Z"
    third = result["requests"][2]
    assert third["id"] == "REQ-3"
    assert third["status"] == "closed"
    assert third["lat"] is None and third["lon"] is None

    url = calls[0][0]
    assert url.startswith("https://311.boston.gov/open311/v2/requests.json?")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert query == {"status": ["open"], "page": ["1"], "page_size": ["10"]}

    filtered = store.requests("boston", status="closed", service_code="CODE 1&x", limit=2)
    url = calls[-1][0]
    assert "service_code=CODE+1%26x" in url
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert query["status"] == ["closed"]
    assert query["service_code"] == ["CODE 1&x"]
    assert query["page"] == ["1"]
    assert query["page_size"] == ["2"]
    assert len(filtered["requests"]) == 2
    assert filtered["status"] == "closed"
    assert filtered["query"]["service_code"] == "CODE 1&x"

    all_status = store.requests("boston", status="all", limit=1)
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)
    assert "status" not in query
    assert query["page_size"] == ["1"]
    assert all_status["status"] == "all"
    assert len(all_status["requests"]) == 1

    defaults = store.requests("boston")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)
    assert query["page_size"] == ["20"]
    assert defaults["query"]["limit"] == 20

    with pytest.raises(store_mod.CivicError) as info:
        store.requests("boston", status="pending")
    assert info.value.reason == "invalid_status"
    with pytest.raises(store_mod.CivicError) as info:
        store.requests("boston", service_code="bad\x00code")
    assert info.value.reason == "invalid_service_code"
    with pytest.raises(store_mod.CivicError) as info:
        store.requests("boston", service_code="x" * 201)
    assert info.value.reason == "invalid_service_code"


def test_requests_upstream_errors_and_malformed(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")

    fetch, _ = _fetcher(
        {"boston.gov": [{"code": 404, "description": "Invalid jurisdiction id"}]}
    )
    store = store_mod.CivicStore(_services(tmp_path), fetcher=fetch)
    with pytest.raises(store_mod.CivicError) as info:
        store.requests("boston")
    assert info.value.reason == "upstream_error"
    assert "404" in str(info.value) and "Invalid jurisdiction id" in str(info.value)

    fetch, _ = _fetcher({"boston.gov": {"code": 400, "description": "bad request"}})
    store = store_mod.CivicStore(_services(tmp_path), fetcher=fetch)
    with pytest.raises(store_mod.CivicError) as info:
        store.requests("boston")
    assert info.value.reason == "upstream_error"

    fetch, _ = _fetcher({"boston.gov": {"unexpected": True}})
    store = store_mod.CivicStore(_services(tmp_path), fetcher=fetch)
    with pytest.raises(store_mod.CivicError) as info:
        store.services("boston")
    assert info.value.reason == "bad_upstream_response"

    fetch, _ = _fetcher({"boston.gov": "not a list"})
    store = store_mod.CivicStore(_services(tmp_path), fetcher=fetch)
    with pytest.raises(store_mod.CivicError) as info:
        store.requests("boston")
    assert info.value.reason == "bad_upstream_response"

    fetch, _ = _fetcher({"boston.gov": b"<html>oops</html>"})
    store = store_mod.CivicStore(_services(tmp_path), fetcher=fetch)
    with pytest.raises(store_mod.CivicError) as info:
        store.services("boston")
    assert info.value.reason == "bad_upstream_response"

    def boom(self, *args, **kwargs):
        raise store_mod.CivicError("boston Open311: HTTP 503.", reason="http")

    monkeypatch.setattr(store_mod.CivicStore, "_fetch_json", boom)
    services = _services(tmp_path)
    result = tools_mod.requests_lookup(
        services, tools_mod.RequestsParams(city="boston", status="open")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "http"
    assert "HTTP 503" in str(result.message)


def test_custom_cities_registry_overlay_and_validation(tmp_path):
    store_mod = submodule("store")
    services_fetch = [
        {"service_code": "T1", "service_name": "Test service", "description": "d"}
    ]
    fetch, calls = _fetcher(
        {
            "311.testville.gov/open311/v2/services.json": services_fetch,
            "311.testville.gov/open311/v2/requests.json": REQUESTS,
            "311.boston.gov": SERVICES,
        }
    )
    custom = {
        "testville": {
            "label": "Testville, TS",
            "country": "TS",
            "status": "verified",
            "base_url": "https://311.testville.gov/open311/v2",
            "jurisdiction_id": "testville.gov",
            "portal_url": "https://testville.gov/311",
            "notes": "probed offline",
            "verified_at": "2026-12-01",
        },
        "boston": {
            "label": "Boston (link only)",
            "status": "link_only",
            "portal_url": "https://example.gov/311",
            "notes": "override",
        },
        "chicago": None,
    }
    services = _services(tmp_path, cities=json.dumps(custom))
    store = store_mod.CivicStore(services, fetcher=fetch, clock=lambda: NOW)
    status = store.status()
    assert status["verified_cities"] == ["san-francisco", "testville"]
    assert "boston" in status["link_only_cities"]
    assert "chicago" not in status["cities"]
    entry = status["cities"]["testville"]
    assert entry["verified"] is True
    assert entry["base_url"] == "https://311.testville.gov/open311/v2"
    assert entry["jurisdiction_id"] == "testville.gov"
    assert entry["verified_at"] == "2026-12-01"
    assert status["cities"]["boston"]["verified"] is False
    assert status["settings"]["cities_override"] is True

    result = store.services("testville")
    assert result["count"] == 1
    url = calls[-1][0]
    assert url == (
        "https://311.testville.gov/open311/v2/services.json?jurisdiction_id=testville.gov"
    )

    store.requests("testville", limit=5)
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)
    assert query["jurisdiction_id"] == ["testville.gov"]
    assert query["status"] == ["open"]
    assert query["page_size"] == ["5"]

    with pytest.raises(store_mod.CivicError) as info:
        store.services("boston")
    assert info.value.reason == "link_only"

    bad_settings = [
        "{not json",
        "[]",
        json.dumps({"bad name!": {"status": "link_only"}}),
        json.dumps({"foo": {"status": "weird"}}),
        json.dumps({"foo": {"status": "verified"}}),
        json.dumps({"foo": {"status": "verified", "base_url": "http://311.foo.gov/v2"}}),
        json.dumps({"foo": {"status": "link_only", "portal_url": "not a url"}}),
        json.dumps({"foo": {"status": "verified", "base_url": "https://311.foo.gov/v2", "jurisdiction_id": "../x"}}),
    ]
    for raw in bad_settings:
        bad_store = store_mod.CivicStore(_services(tmp_path, cities=raw))
        with pytest.raises(store_mod.CivicError) as info:
            bad_store.services("boston")
        assert info.value.reason == "invalid_settings"
        bad_status = bad_store.status()
        assert bad_status["ok"] is True
        assert bad_status["settings_errors"]
        assert "boston" in bad_status["cities"]


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    state = {"payload": ROAD_EVENTS}
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {
            key.lower(): value for key, value in request.header_items()
        }
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        return _FakeResponse(state["payload"])

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=9)
    store = store_mod.CivicStore(services, clock=lambda: NOW)
    result = store.road_events(limit=5)
    assert result["count"] == 3
    assert captured["url"] == (
        "https://api.open511.gov.bc.ca/events?format=json&status=ACTIVE"
        "&limit=5&jurisdiction=drivebc.ca"
    )
    assert captured["headers"]["user-agent"].startswith("EvaCivic311/0.1")
    assert captured["headers"]["accept"] == "application/json"
    assert captured["timeout"] == 9.0
    assert captured["method"] == "GET"

    state["payload"] = SERVICES
    services_result = store.services("boston")
    assert services_result["count"] == 3
    assert captured["url"] == "https://311.boston.gov/open311/v2/services.json"
    assert captured["timeout"] == 9.0

    def http_error(request, timeout=None):
        raise store_mod.urllib.error.HTTPError(
            request.full_url, 503, "Service Unavailable", {}, None
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_error)
    with pytest.raises(store_mod.CivicError) as info:
        store.road_events()
    assert info.value.reason == "http"
    assert "HTTP 503" in str(info.value)

    def url_error(request, timeout=None):
        raise store_mod.urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.CivicError) as info:
        store.road_events()
    assert info.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"<html>not json</html>"),
    )
    with pytest.raises(store_mod.CivicError) as info:
        store.road_events()
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(ROAD_EVENTS),
    )
    with pytest.raises(store_mod.CivicError) as info:
        store.road_events()
    assert info.value.reason == "too_large"


def test_tool_handlers_toolerror_and_params_validation(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def boom(self, *args, **kwargs):
        raise store_mod.CivicError("DriveBC Open511: HTTP 503.", reason="http")

    monkeypatch.setattr(store_mod.CivicStore, "_fetch_json", boom)
    road_result = tools_mod.road_events(
        services, tools_mod.RoadEventsParams(limit=5)
    )
    assert isinstance(road_result, ToolError)
    assert "HTTP 503" in str(road_result.message)
    assert road_result.details["reason"] == "http"

    services_result = tools_mod.services_lookup(
        services, tools_mod.ServicesParams(city="boston")
    )
    assert isinstance(services_result, ToolError)
    assert services_result.details["reason"] == "http"

    requests_result = tools_mod.requests_lookup(
        services, tools_mod.RequestsParams(city="boston", status="open")
    )
    assert isinstance(requests_result, ToolError)
    assert requests_result.details["reason"] == "http"

    status_result = tools_mod.status(services)
    assert isinstance(status_result, dict)
    assert status_result["ok"] is True

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.CivicStore, "road_events", kaboom)
    generic = tools_mod.road_events(services, tools_mod.RoadEventsParams(limit=1))
    assert isinstance(generic, ToolError)
    assert generic.details["reason"] == "error"
    assert "RuntimeError" in str(generic.message)

    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        tools_mod.RoadEventsParams(limit=51)
    with pytest.raises(ValidationError):
        tools_mod.RoadEventsParams(limit=0)
    with pytest.raises(ValidationError):
        tools_mod.RequestsParams(city="boston", status="bogus")
    with pytest.raises(ValidationError):
        tools_mod.ServicesParams(city="")
    assert tools_mod.RoadEventsParams().limit == 20
    assert tools_mod.RequestsParams(city="boston").status == "open"
    assert tools_mod.RequestsParams(city="boston").limit == 20


def test_cli_commands_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="civic-311", services=services)

    root_cmd = _cli_handler(module, "civic")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva civic status" in root_result.text

    status_cmd = _cli_handler(module, "civic status")
    status_result = status_cmd(ctx, {})
    assert status_result.status == 0
    assert "Civic 311" in status_result.text
    assert "verified: boston, chicago, san-francisco" in status_result.text
    json_status = status_cmd(ctx, {"json": True})
    assert json_status.status == 0
    parsed = json.loads(json_status.text)
    assert parsed["ok"] is True
    assert parsed["open511"]["verified"] is True

    services_cmd = _cli_handler(module, "civic services")
    missing = services_cmd(ctx, {"city": None})
    assert missing.status == 1 and missing.text.startswith("✗") and "required" in missing.text

    requests_cmd = _cli_handler(module, "civic requests")
    missing_requests = requests_cmd(ctx, {"city": None})
    assert missing_requests.status == 1 and missing_requests.text.startswith("✗")

    def fake_fetch(self, source, url, *, headers=None):
        if "/events" in url:
            return ROAD_EVENTS
        if "requests.json" in url:
            return REQUESTS
        if "services.json" in url:
            return SERVICES
        raise AssertionError(url)

    monkeypatch.setattr(store_mod.CivicStore, "_fetch_json", fake_fetch)

    roads_cmd = _cli_handler(module, "civic roads")
    roads_result = roads_cmd(ctx, {"jurisdiction": "bc", "bbox": None, "limit": 5})
    assert roads_result.status == 0
    assert "Road events (drivebc.ca)" in roads_result.text
    assert "drivebc.ca/1" in roads_result.text
    roads_json = roads_cmd(ctx, {"jurisdiction": "all", "bbox": None, "limit": 2, "json": True})
    assert roads_json.status == 0
    assert json.loads(roads_json.text)["count"] == 2

    services_result = services_cmd(ctx, {"city": "boston"})
    assert services_result.status == 0
    assert "CODE1 — Pothole" in services_result.text
    services_json = services_cmd(ctx, {"city": "boston", "json": True})
    assert json.loads(services_json.text)["count"] == 3

    requests_result = requests_cmd(
        ctx,
        {
            "city": "boston",
            "status": "open",
            "service_code": None,
            "limit": 5,
            "json": False,
        },
    )
    assert requests_result.status == 0
    assert "REQ-1" in requests_result.text and "Pothole" in requests_result.text
    requests_json = requests_cmd(
        ctx,
        {
            "city": "boston",
            "status": "all",
            "service_code": "CODE1",
            "limit": 2,
            "json": True,
        },
    )
    assert requests_json.status == 0
    assert json.loads(requests_json.text)["query"]["service_code"] == "CODE1"

    link_only = services_cmd(ctx, {"city": "montreal"})
    assert link_only.status == 1 and link_only.text.startswith("✗")
    assert "link_only" in link_only.text

    unavailable = requests_cmd(
        ctx,
        {"city": "toronto", "status": "open", "service_code": None, "limit": 5},
    )
    assert unavailable.status == 1 and unavailable.text.startswith("✗")
    assert "unavailable" in unavailable.text

    def boom(self, *args, **kwargs):
        raise store_mod.CivicError("DriveBC Open511: HTTP 503.", reason="http")

    monkeypatch.setattr(store_mod.CivicStore, "_fetch_json", boom)
    failed = roads_cmd(ctx, {"jurisdiction": "bc", "bbox": None, "limit": 5})
    assert failed.status == 1 and failed.text.startswith("✗")
    assert "HTTP 503" in failed.text
