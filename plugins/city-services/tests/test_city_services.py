"""City Services: registry, 311/waste normalization, CLI and offline transport."""
from __future__ import annotations

import json
import urllib.parse
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from city_services_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC).timestamp()

NYC_ROWS = [
    {
        "unique_key": "71661494",
        "created_date": "2027-01-01T02:24:27.000",
        "complaint_type": "Street Condition",
        "descriptor": "Pothole",
        "status": "Open",
        "borough": "MANHATTAN",
        "incident_address": "3 AVENUE",
        "latitude": "40.763431",
        "longitude": "-73.965212",
    },
    {
        "unique_key": "71664055",
        "created_date": "2027-01-01T02:06:27.000",
        "complaint_type": "Illegal Fireworks",
        "descriptor": "N/A",
        "status": "In Progress",
        "borough": "MANHATTAN",
        "intersection_street_1": "WEST 141 STREET",
        "intersection_street_2": "WEST 142 STREET",
    },
    {
        "unique_key": "71664056",
        "created_date": "2027-01-01T01:00:00.000",
        "complaint_type": "Noise - Residential",
        "status": "Open",
        "street_name": "BROADWAY",
        "latitude": "95.0",
        "longitude": "-73.0",
    },
    {"complaint_type": "missing id"},
    "junk",
]

VAN_PAYLOAD = {
    "total_count": 20408,
    "results": [
        {
            "department": "ENG - Streets Operations",
            "service_request_type": "Pothole Case",
            "status": "Open",
            "service_request_open_timestamp": "2027-01-02T04:53:43+00:00",
            "address": "3629 E GEORGIA ST",
            "local_area": "Hastings-Sunrise",
            "latitude": 49.27828719726,
            "longitude": -123.02494849566,
        },
        {
            "department": "ENG - Sanitation Services",
            "service_request_type": "",
            "status": "Close",
            "service_request_open_timestamp": "2027-01-01T04:53:43+00:00",
            "address": None,
            "local_area": None,
        },
        "junk",
    ],
}

TOR_PACKAGE = {
    "success": True,
    "result": {
        "metadata_modified": "2026-11-23T20:52:54.096581",
        "resources": [
            {"id": "uuid-2025", "name": "pickup-schedule-2025", "datastore_active": True},
            {"id": "uuid-2026", "name": "pickup-schedule-2026", "datastore_active": True},
            {"id": "uuid-2027", "name": "pickup-schedule-2027", "datastore_active": False},
            {"id": "doc-1", "name": "pickup-schedule-2026-readme", "datastore_active": True},
        ],
    },
}

TOR_SCHEDULE = {
    "success": True,
    "result": {
        "total": 5,
        "records": [
            {
                "Calendar": "Tuesday1",
                "WeekStarting": "12/29/26",
                "GreenBin": "T",
                "Garbage": "T",
                "Recycling": "0",
                "YardWaste": "0",
                "ChristmasTree": "0",
            },
            {
                "Calendar": "Tuesday1",
                "WeekStarting": "12/22/26",
                "GreenBin": "T",
                "Garbage": "0",
                "Recycling": "T",
                "YardWaste": "T",
                "ChristmasTree": "0",
            },
            {
                "Calendar": "Thursday1",
                "WeekStarting": "12/31/26",
                "GreenBin": "R",
                "Garbage": "R",
                "Recycling": "0",
                "YardWaste": "0",
                "ChristmasTree": "0",
            },
            {
                "Calendar": "Friday2",
                "WeekStarting": "01/01/27",
                "GreenBin": "F",
                "Garbage": "0",
                "Recycling": "F",
                "YardWaste": "0",
                "ChristmasTree": "F",
            },
            {"Calendar": "", "WeekStarting": "bad", "GreenBin": "T"},
            "junk",
        ],
    },
}

TOR_AREAS = {
    "features": [
        {"attributes": {"AREA_NAME": "Wednesday2"}},
        {"attributes": {"AREA_NAME": "Tuesday1"}},
        {"attributes": {"AREA_NAME": "No Collection"}},
        {"attributes": {"AREA_NAME": "Tuesday1"}},
        {"attributes": {"AREA_NAME": ""}},
        {"attributes": {}},
    ]
}

CAL_ROWS = [
    {
        "address": "12231 CANFIELD RD SW",
        "quadrant": "SW",
        "community": "CANYON MEADOWS",
        "commodity": "Black",
        "current_season": "WINTER",
        "winter_start": "2026-11-01T00:00:00.000",
        "winter_end": "2027-04-17T00:00:00.000",
        "collection_day_winter": "Wednesday",
        "collection_day_summer": "Tuesday",
        "create_dt_utc": "2026-12-25T12:11:58.000Z",
    },
    {
        "address": "12231 CANFIELD RD SW",
        "quadrant": "SW",
        "community": "CANYON MEADOWS",
        "commodity": "Blue",
        "current_season": "WINTER",
        "winter_start": "2026-11-01T00:00:00.000",
        "winter_end": "2027-04-17T00:00:00.000",
        "collection_day_winter": "Wednesday",
        "collection_day_summer": "Tuesday",
        "create_dt_utc": "2026-12-25T12:11:58.000Z",
    },
    {
        "address": "12231 CANFIELD RD SW",
        "quadrant": "SW",
        "community": "CANYON MEADOWS",
        "commodity": "Green",
        "current_season": "WINTER",
        "winter_start": "2026-11-01T00:00:00.000",
        "winter_end": "2027-04-17T00:00:00.000",
        "collection_day_winter": "Wednesday",
        "collection_day_summer": "Tuesday",
        "create_dt_utc": "2026-12-25T12:11:58.000Z",
    },
    {
        "address": "26 SANDALWOOD HT NW",
        "quadrant": "NW",
        "community": "SANDSTONE VALLEY",
        "commodity": "Blue",
        "current_season": "SUMMER",
        "summer_start": "2027-04-19T00:00:00.000",
        "summer_end": "2027-10-31T00:00:00.000",
        "collection_day_winter": "Thursday",
        "collection_day_summer": "Friday",
        "create_dt_utc": "2026-12-24T12:00:00.000Z",
    },
    "junk",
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
    assert names == ["city_311", "city_status", "city_waste"]
    assert all(tool.toolset == "city-services" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: city-services" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == ["city", "city requests", "city status", "city waste"]


def test_status_registry_and_no_network(tmp_path):
    store_mod = submodule("store")
    calls = []

    def fetch(url, headers):
        calls.append(url)
        raise AssertionError("status must not fetch")

    store = store_mod.CityStore(
        _services(tmp_path, request_timeout_seconds=9), fetcher=fetch, clock=lambda: NOW
    )
    result = store.status()
    assert result["ok"] is True
    assert result["plugin"] == "city-services"
    assert result["version"] == "0.1.0"
    assert result["verified_at"] == "2027-01-02"
    assert result["capabilities"] == {
        "city_311": ["nyc", "vancouver"],
        "city_waste": ["toronto", "calgary"],
        "registered_cities": ["nyc", "toronto", "vancouver", "calgary"],
    }
    assert result["settings"]["request_timeout_seconds"] == 9
    assert result["cities"]["nyc"]["311"]["status"] == "verified"
    assert result["cities"]["vancouver"]["311"]["status"] == "verified"
    assert result["cities"]["toronto"]["311"]["status"] == "unavailable"
    assert result["cities"]["toronto"]["waste"]["status"] == "verified"
    assert result["cities"]["calgary"]["waste"]["status"] == "verified"
    assert result["cities"]["calgary"]["311"]["status"] == "not_covered"
    assert calls == []


def test_nyc_311_normalized_query_and_clamps(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"data.cityofnewyork.us/resource/erm2-nwe9.json": NYC_ROWS})
    store = store_mod.CityStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.records_311("new york", days=7, limit=5)
    assert result["ok"] is True
    assert result["city"] == "nyc"
    assert result["label"] == "New York City, NY"
    assert result["days"] == 7
    assert result["since"] == "2026-12-26T12:00:00"
    assert result["count"] == 3
    assert result["retrieved"] == 5
    assert result["latest_created"] == "2027-01-01T02:24:27.000"
    first = result["records"][0]
    assert first == {
        "city": "nyc",
        "id": "71661494",
        "type": "Street Condition",
        "descriptor": "Pothole",
        "status": "Open",
        "created": "2027-01-01T02:24:27.000",
        "address": "3 AVENUE",
        "area": "MANHATTAN",
        "url": "https://data.cityofnewyork.us/d/erm2-nwe9",
        "lat": 40.763431,
        "lon": -73.965212,
    }
    second = result["records"][1]
    assert second["descriptor"] is None
    assert second["address"] == "WEST 141 STREET & WEST 142 STREET"
    third = result["records"][2]
    assert third["address"] == "BROADWAY"
    assert third["lat"] is None and third["lon"] is None
    assert len(calls) == 1
    url, headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "data.cityofnewyork.us"
    assert parsed.path == "/resource/erm2-nwe9.json"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["$limit"] == ["5"]
    assert query["$order"] == ["created_date DESC"]
    assert query["$where"] == ["created_date >= '2026-12-26T12:00:00'"]
    assert "unique_key" in query["$select"][0]
    assert headers["User-Agent"].startswith("EvaCityServices/0.1")
    assert headers["Accept"] == "application/json"

    # Free-text query is escaped into the SoQL where clause; clamps apply.
    fetch2, calls2 = _fetcher({"data.cityofnewyork.us/resource/erm2-nwe9.json": []})
    store2 = store_mod.CityStore(_services(tmp_path), fetcher=fetch2, clock=lambda: NOW)
    clamped = store2.records_311("nyc", query="O'Brien 50%", days=99, limit=99)
    assert clamped["days"] == 30
    assert clamped["since"] == "2026-12-03T12:00:00"
    assert clamped["count"] == 0
    query2 = urllib.parse.parse_qs(urllib.parse.urlsplit(calls2[0][0]).query)
    where = query2["$where"][0]
    assert "O''BRIEN 50" in where
    assert "%" not in where.replace("%'", "").replace("'%", "")
    assert "upper(complaint_type) like" in where
    assert query2["$limit"] == ["25"]


def test_vancouver_311_normalized_and_query(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {"opendata.vancouver.ca/api/explore/v2.1/catalog/datasets/3-1-1-service-requests/records": VAN_PAYLOAD}
    )
    store = store_mod.CityStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.records_311("vancouver", query="Pothole", days=7, limit=5)
    assert result["ok"] is True
    assert result["city"] == "vancouver"
    assert result["count"] == 2
    assert result["retrieved"] == 3
    assert result["total"] == 20408
    assert result["since"] == "2026-12-26"
    first = result["records"][0]
    assert first == {
        "city": "vancouver",
        "id": None,
        "type": "Pothole Case",
        "descriptor": "ENG - Streets Operations",
        "status": "Open",
        "created": "2027-01-02T04:53:43+00:00",
        "address": "3629 E GEORGIA ST",
        "area": "Hastings-Sunrise",
        "url": "https://opendata.vancouver.ca/explore/dataset/3-1-1-service-requests/",
        "lat": 49.278287,
        "lon": -123.024948,
    }
    assert result["records"][1]["type"] == "Unknown"
    assert result["records"][1]["descriptor"] == "ENG - Sanitation Services"
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0][0]).query)
    assert query["limit"] == ["5"]
    assert query["where"] == [
        "service_request_open_timestamp >= date'2026-12-26' and search(\"Pothole\")"
    ]
    assert "order_by" in query
    assert query["order_by"] == ["service_request_open_timestamp desc"]
    assert "id is null" in result["note"]


def test_311_unavailable_unknown_and_upstream_errors(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"erm2-nwe9": {"error": {"message": "boom"}}})
    store = store_mod.CityStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.CityError) as info:
        store.records_311("toronto")
    assert info.value.reason == "unavailable"
    assert "2021-12-05" in str(info.value)
    with pytest.raises(store_mod.CityError) as info:
        store.records_311("paris")
    assert info.value.reason == "unknown_city"
    assert "nyc" in str(info.value) and "vancouver" in str(info.value)
    with pytest.raises(store_mod.CityError) as info:
        store.records_311("")
    assert info.value.reason == "invalid_city"
    with pytest.raises(store_mod.CityError) as info:
        store.records_311("nyc")
    assert info.value.reason == "upstream_error"

    fetch_list, _ = _fetcher({"erm2-nwe9": "not-a-list"})
    store_list = store_mod.CityStore(_services(tmp_path), fetcher=fetch_list, clock=lambda: NOW)
    with pytest.raises(store_mod.CityError) as info:
        store_list.records_311("nyc")
    assert info.value.reason == "bad_upstream_response"

    fetch_ods, _ = _fetcher(
        {"3-1-1-service-requests": {"error_code": "ODSQLSyntaxError", "message": "bad where"}}
    )
    store_ods = store_mod.CityStore(_services(tmp_path), fetcher=fetch_ods, clock=lambda: NOW)
    with pytest.raises(store_mod.CityError) as info:
        store_ods.records_311("vancouver")
    assert info.value.reason == "upstream_error"
    assert "bad where" in str(info.value)


def test_toronto_waste_areas_and_schedule_modes(tmp_path):
    store_mod = submodule("store")

    # Area-level mode (no query): only layer 3 is called.
    fetch, calls = _fetcher({"FeatureServer/3/query": TOR_AREAS})
    store = store_mod.CityStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.waste("toronto")
    assert result["mode"] == "areas"
    assert result["count"] == 3
    assert [row["area"] for row in result["records"]] == ["Tuesday1", "Wednesday2", "No Collection"]
    assert result["records"][0]["day"] == "Tuesday"
    assert result["records"][0]["zone"] == "1"
    assert result["records"][0]["date"] is None
    assert result["records"][2]["collection_type"] == "none"
    assert "No address lookup is available" in result["note"]
    assert len(calls) == 1
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0][0]).query)
    assert query["returnDistinctValues"] == ["true"]
    assert query["outFields"] == ["AREA_NAME,AREA_DESC"]

    # Address-like query falls back to areas with an explicit note.
    fetch2, calls2 = _fetcher({"FeatureServer/3/query": TOR_AREAS})
    store2 = store_mod.CityStore(_services(tmp_path), fetcher=fetch2, clock=lambda: NOW)
    fallback = store2.waste("toronto", query="123 Main St")
    assert fallback["mode"] == "areas"
    assert "did not match a calendar area" in fallback["note"]

    # Calendar query: package_show picks the latest active datastore resource (2026).
    routes = {
        "package_show": TOR_PACKAGE,
        "datastore_search": TOR_SCHEDULE,
    }
    fetch3, calls3 = _fetcher(routes)
    store3 = store_mod.CityStore(_services(tmp_path), fetcher=fetch3, clock=lambda: NOW)
    sched = store3.waste("toronto", query="tuesday 1", limit=20)
    assert sched["mode"] == "calendar"
    assert sched["schedule"]["schedule_year"] == 2026
    assert sched["schedule"]["resource_id"] == "uuid-2026"
    assert sched["schedule"]["resource_name"] == "pickup-schedule-2026"
    assert sched["count"] == 5
    assert sched["retrieved"] == 6
    assert sched["schedule_rows_normalized"] == 10
    rows = sched["records"]
    assert [row["date"] for row in rows] == [
        "2026-12-29",
        "2026-12-29",
        "2026-12-22",
        "2026-12-22",
        "2026-12-22",
    ]
    assert [row["collection_type"] for row in rows] == [
        "garbage",
        "organics",
        "recycling",
        "organics",
        "yard",
    ]
    assert all(row["day"] == "Tuesday" for row in rows)
    assert all(row["area"] == "Tuesday1" for row in rows)
    assert "pickup-schedule-2026" in sched["note"]
    assert "2027" in sched["note"]
    pkg_query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls3[0][0]).query)
    assert pkg_query["id"] == ["solid-waste-pickup-schedule"]
    ds_query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls3[1][0]).query)
    assert ds_query["resource_id"] == ["uuid-2026"]
    assert ds_query["limit"] == ["1000"]

    # Weekday mode covers both Tuesday areas; limit slices after sorting.
    fetch4, calls4 = _fetcher(routes)
    store4 = store_mod.CityStore(_services(tmp_path), fetcher=fetch4, clock=lambda: NOW)
    weekday = store4.waste("toronto", query="Tuesday", limit=2)
    assert weekday["mode"] == "weekday"
    assert weekday["count"] == 2
    assert len(calls4) == 2

    # The 2026 schedule is flagged as stale because NOW is in 2027.
    assert "No 2027 schedule resource" in sched["note"]


def test_toronto_waste_empty_and_bad_responses(tmp_path):
    store_mod = submodule("store")
    empty_pkg = {
        "success": True,
        "result": {
            "resources": [
                {"id": "x", "name": "readme", "datastore_active": True},
            ]
        },
    }
    fetch, _ = _fetcher({"package_show": empty_pkg})
    store = store_mod.CityStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.CityError) as info:
        store.waste("toronto", query="Tuesday1")
    assert info.value.reason == "bad_upstream_response"

    fail_pkg = {"success": False}
    fetch2, _ = _fetcher({"package_show": fail_pkg})
    store2 = store_mod.CityStore(_services(tmp_path), fetcher=fetch2, clock=lambda: NOW)
    with pytest.raises(store_mod.CityError) as info:
        store2.waste("toronto", query="Tuesday1")
    assert info.value.reason == "bad_upstream_response"


def test_calgary_waste_lookup_validation_and_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"data.calgary.ca/resource/jq4t-b745.json": CAL_ROWS})
    store = store_mod.CityStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.waste("calgary", query="Canyon Meadows", limit=4)
    assert result["ok"] is True
    assert result["city"] == "calgary"
    assert result["count"] == 4
    assert result["retrieved"] == 5
    assert [row["collection_type"] for row in result["records"]] == [
        "garbage",
        "recycling",
        "organics",
        "recycling",
    ]
    first = result["records"][0]
    assert first == {
        "city": "calgary",
        "address": "12231 CANFIELD RD SW",
        "area": "CANYON MEADOWS",
        "community": "CANYON MEADOWS",
        "quadrant": "SW",
        "collection_type": "garbage",
        "date": None,
        "day": "Wednesday",
        "season": "WINTER",
        "season_start": "2026-11-01",
        "season_end": "2027-04-17",
        "source": "City of Calgary Open Data (jq4t-b745)",
    }
    last = result["records"][3]
    assert last["address"] == "26 SANDALWOOD HT NW"
    assert last["collection_type"] == "recycling"
    assert last["day"] == "Friday"
    assert last["season"] == "SUMMER"
    assert last["season_start"] == "2027-04-19"
    assert last["season_end"] == "2027-10-31"
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0][0]).query)
    assert query["$limit"] == ["4"]
    assert query["$where"] == [
        "upper(address) like '%CANYON MEADOWS%' or upper(community) like '%CANYON MEADOWS%'"
    ]
    assert query["$order"] == ["address ASC"]
    assert "commodity" in query["$select"][0]

    # Query is required; apostrophes are doubled in the SoQL literal.
    fetch2, calls2 = _fetcher({"jq4t-b745": []})
    store2 = store_mod.CityStore(_services(tmp_path), fetcher=fetch2, clock=lambda: NOW)
    with pytest.raises(store_mod.CityError) as info:
        store2.waste("calgary")
    assert info.value.reason == "query_required"
    empty = store2.waste("calgary", query="St. John's")
    assert empty["count"] == 0
    assert "ST. JOHN''S" in urllib.parse.parse_qs(urllib.parse.urlsplit(calls2[0][0]).query)["$where"][0]

    with pytest.raises(store_mod.CityError) as info:
        store2.waste("calgary", query="%%%")
    assert info.value.reason == "invalid_query"

    with pytest.raises(store_mod.CityError) as info:
        store2.waste("montreal")
    assert info.value.reason == "unknown_city"
    assert "toronto" in str(info.value) and "calgary" in str(info.value)


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        return _FakeResponse(NYC_ROWS)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    store = store_mod.CityStore(
        _services(tmp_path, request_timeout_seconds=9), clock=lambda: NOW
    )
    result = store.records_311("nyc", limit=5)
    assert result["count"] == 3
    assert captured["url"].startswith("https://data.cityofnewyork.us/resource/erm2-nwe9.json?")
    assert captured["headers"]["user-agent"].startswith("EvaCityServices/0.1")
    assert captured["headers"]["accept"] == "application/json"
    assert captured["timeout"] == 9.0
    assert captured["method"] == "GET"

    def http_error(request, timeout=None):
        raise store_mod.urllib.error.HTTPError(request.full_url, 503, "down", {}, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_error)
    with pytest.raises(store_mod.CityError) as info:
        store.records_311("nyc")
    assert info.value.reason == "http" and "HTTP 503" in str(info.value)

    def url_error(request, timeout=None):
        raise store_mod.urllib.error.URLError("no dns")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.CityError) as info:
        store.records_311("nyc")
    assert info.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"<html>nope</html>"),
    )
    with pytest.raises(store_mod.CityError) as info:
        store.records_311("nyc")
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(NYC_ROWS),
    )
    with pytest.raises(store_mod.CityError) as info:
        store.records_311("nyc")
    assert info.value.reason == "too_large"


def test_tool_handlers_toolerror_and_params_validation(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    unknown = tools_mod.city_311(services, tools_mod.City311Params(city="paris"))
    assert isinstance(unknown, ToolError)
    assert unknown.details["reason"] == "unknown_city"
    assert "nyc" in str(unknown.message)

    toronto = tools_mod.city_311(services, tools_mod.City311Params(city="toronto"))
    assert isinstance(toronto, ToolError)
    assert toronto.details["reason"] == "unavailable"

    def boom(self, *args, **kwargs):
        raise store_mod.CityError("NYC 311 Socrata: HTTP 503.", reason="http")

    monkeypatch.setattr(store_mod.CityStore, "_get_json", boom)
    failed = tools_mod.city_311(services, tools_mod.City311Params(city="nyc"))
    assert isinstance(failed, ToolError)
    assert failed.details["reason"] == "http"
    assert "503" in str(failed.message)

    waste_failed = tools_mod.city_waste(services, tools_mod.CityWasteParams(city="calgary"))
    assert isinstance(waste_failed, ToolError)
    assert waste_failed.details["reason"] == "query_required"

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.CityStore, "records_311", kaboom)
    generic = tools_mod.city_311(services, tools_mod.City311Params(city="nyc"))
    assert isinstance(generic, ToolError)
    assert generic.details["reason"] == "error"
    assert "RuntimeError" in str(generic.message)
    status_ok = tools_mod.status(services)
    assert isinstance(status_ok, dict) and status_ok["ok"] is True

    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        tools_mod.City311Params(city="nyc", limit=26)
    with pytest.raises(ValidationError):
        tools_mod.City311Params(city="nyc", days=31)
    with pytest.raises(ValidationError):
        tools_mod.City311Params(city="")
    with pytest.raises(ValidationError):
        tools_mod.CityWasteParams(city="toronto", limit=0)
    assert tools_mod.City311Params(city="nyc").days == 7
    assert tools_mod.City311Params(city="nyc").limit == 15
    assert tools_mod.CityWasteParams(city="toronto").limit == 25


def test_cli_commands_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="city-services", services=services)

    root_cmd = _cli_handler(module, "city")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva city status" in root_result.text
    assert "city requests" in root_result.text

    status_cmd = _cli_handler(module, "city status")
    plain = status_cmd(ctx, {})
    assert plain.status == 0
    assert "311: nyc, vancouver" in plain.text
    assert "waste: toronto, calgary" in plain.text
    as_json = status_cmd(ctx, {"json": True})
    assert as_json.status == 0
    assert json.loads(as_json.text)["verified_at"] == "2027-01-02"

    requests_cmd = _cli_handler(module, "city requests")
    missing = requests_cmd(ctx, {"city": None})
    assert missing.status == 1 and missing.text.startswith("✗") and "required" in missing.text
    bad_city = requests_cmd(ctx, {"city": "paris"})
    assert bad_city.status == 1 and bad_city.text.startswith("✗")

    def fake_get(self, source, url, params=None):
        if "erm2-nwe9" in url:
            return NYC_ROWS
        if "3-1-1-service-requests" in url:
            return VAN_PAYLOAD
        if "package_show" in url:
            return TOR_PACKAGE
        if "datastore_search" in url:
            return TOR_SCHEDULE
        if "FeatureServer/3/query" in url:
            return TOR_AREAS
        if "jq4t-b745" in url:
            return CAL_ROWS
        raise AssertionError(url)

    monkeypatch.setattr(store_mod.CityStore, "_get_json", fake_get)

    nyc = requests_cmd(ctx, {"city": "nyc", "query": None, "days": 7, "limit": 3})
    assert nyc.status == 0
    assert "New York City, NY 311: 3 request(s)" in nyc.text
    assert "71661494" in nyc.text
    nyc_json = requests_cmd(ctx, {"city": "nyc", "query": "noise", "days": None, "limit": None, "json": True})
    assert json.loads(nyc_json.text)["count"] == 3

    van = requests_cmd(ctx, {"city": "vancouver", "query": "Pothole", "days": 7, "limit": 2})
    assert van.status == 0
    assert "Vancouver, BC 311: 2 request(s)" in van.text

    waste_cmd = _cli_handler(module, "city waste")
    missing_waste = waste_cmd(ctx, {"city": None})
    assert missing_waste.status == 1 and missing_waste.text.startswith("✗")
    toronto = waste_cmd(
        ctx, {"city": "toronto", "query": "Tuesday1", "limit": 3, "json": False}
    )
    assert toronto.status == 0
    assert "Toronto, ON waste: 3 row(s)" in toronto.text
    calgary = waste_cmd(ctx, {"city": "calgary", "query": "Canyon Meadows", "limit": 3})
    assert calgary.status == 0
    assert "Calgary, AB waste: 3 row(s)" in calgary.text
    calgary_json = waste_cmd(
        ctx, {"city": "calgary", "query": "Canyon Meadows", "limit": 3, "json": True}
    )
    assert json.loads(calgary_json.text)["count"] == 3
