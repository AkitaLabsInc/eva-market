"""Nearby Essentials: Overpass query safety, normalization, HTTP errors and CLI (offline)."""
from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from nearby_essentials_test_support import ROOT, load_package, submodule

USER_AGENT = "Eva Nearby Essentials/0.1"
ORIGIN = (43.6532, -79.3832)

PHARMACY_PAYLOAD = {
    "version": 0.6,
    "generator": "Overpass API 0.7.62.4",
    "osm3s": {
        "timestamp_osm_base": "2027-01-02T15:41:51Z",
        "copyright": "The data included in this document is from www.openstreetmap.org. The data is made available under ODbL.",
    },
    "elements": [
        {
            "type": "node",
            "id": 900001,
            "lat": 43.6532,
            "lon": -79.3832,
            "tags": {},
        },
        {
            "type": "node",
            "id": 281669588,
            "lat": 43.6518746,
            "lon": -79.378851,
            "tags": {
                "amenity": "pharmacy",
                "name": "Rexall",
                "addr:housenumber": "159",
                "addr:street": "Yonge Street",
                "addr:city": "Toronto",
                "phone": "+1 416-555-0100",
                "opening_hours": "08:00-22:00",
                "wheelchair": "yes",
                "website": "https://www.rexall.ca/storelocator/store/8161",
            },
        },
        {
            "type": "way",
            "id": 555002,
            "center": {"lat": 43.6568051, "lon": -79.3807008},
            "tags": {
                "amenity": "pharmacy",
                "name": "Shoppers Drug Mart",
                "brand": "Shoppers Drug Mart",
                "addr:full": "1 Bloor Street East, Toronto",
                "contact:phone": "+1 416-555-0200",
                "contact:website": "https://www.shoppersdrugmart.ca/",
                "wheelchair": "limited",
            },
        },
        {
            "type": "relation",
            "id": 777003,
            "center": {"lat": 43.6480, "lon": -79.3950},
            "tags": {
                "amenity": "pharmacy",
                "brand": "Unnamed Chain Pharmacy",
                "opening_hours": "24/7",
                "website": "javascript:alert(1)",
                "addr:street": "Spadina Avenue",
                "addr:city": "Toronto",
                "addr:postcode": "M5V 2T6",
            },
        },
        {"type": "way", "id": 666004, "tags": {"amenity": "pharmacy", "name": "No Center Way"}},
        {"type": "node", "id": 666005, "lat": 999, "lon": -79.3, "tags": {"name": "Bad Lat"}},
        {"type": "node", "id": "bad-id", "lat": 43.65, "lon": -79.38},
        {"type": "area", "id": 123, "lat": 43.65, "lon": -79.38},
        "not-an-element",
    ],
}

EMPTY_PAYLOAD = {"version": 0.6, "elements": []}


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="nearby-essentials",
    )


def _fetcher(routes):
    calls = []

    def fetch(url, headers, body):
        calls.append({"url": url, "headers": headers, "body": body})
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


class _FakeResponse:
    def __init__(self, payload=None, *, raw: bytes | None = None):
        self._body = raw if raw is not None else json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["nearby_categories", "nearby_search", "nearby_status"]
    assert all(tool.toolset == "nearby-essentials" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: nearby-essentials" in text
    assert "label: Nearby Essentials" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    for key in (
        "request_timeout_seconds",
        "default_radius_m",
        "default_limit",
        "use_mirror_fallback",
    ):
        assert f"  {key}:" in text
    assert "overpass-api.de" in text
    assert "overpass.kumi.systems" in text
    assert "ODbL" in text and "OpenStreetMap" in text
    assert "emergency=defibrillator" in text
    assert "telemetry" in text.lower()

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "nearby",
        "nearby categories",
        "nearby search",
        "nearby status",
    ]
    assert not any(name.startswith("nearby-essentials") for name in cli_names)


def test_status_and_categories_without_network(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("network used")),
    )
    services = _services(tmp_path)
    store = store_mod.NearbyStore(services)

    status = store.status()
    assert status["ok"] is True and status["keyless"] is True
    assert status["plugin"] == "nearby-essentials"
    assert status["version"] == "0.1.0"
    assert status["sources"]["primary"]["endpoint"] == "https://overpass-api.de/api/interpreter"
    assert status["sources"]["primary"]["method"] == "POST"
    assert status["sources"]["fallback"]["endpoint"] == "https://overpass.kumi.systems/api/interpreter"
    assert status["sources"]["fallback"]["enabled"] is True
    policy = status["policy"]
    assert policy["user_agent"] == USER_AGENT
    assert policy["query_timeout_seconds"] == 25
    assert policy["request_timeout_seconds"] == 25.0
    assert status["timeout_seconds"] == 25.0
    assert policy["response_bytes_max"] == 8 * 1024 * 1024
    assert policy["radius_m"] == {"min": 100, "max": 5000, "default": 700}
    assert policy["limit"] == {"min": 1, "max": 50, "default": 20}
    assert policy["server_candidate_cap"] == 50
    assert policy["max_http_requests_per_search"] == 2
    assert any("kumi" in note and "504" in note for note in status["notes"])
    assert len(status["categories"]) == 12
    assert status["attribution"]["licence"].startswith("ODbL")
    assert any("emergency" in caveat.lower() for caveat in status["caveats"])

    categories = store.categories()
    assert categories["ok"] is True and categories["count"] == 12
    by_id = {row["id"]: row for row in categories["categories"]}
    assert sorted(by_id) == sorted(
        [
            "hospital",
            "clinic",
            "pharmacy",
            "aed",
            "fire_station",
            "police",
            "toilets",
            "drinking_water",
            "playground",
            "charging_station",
            "shelter",
            "bicycle_repair",
        ]
    )
    assert by_id["aed"]["osm_tags"] == ["emergency=defibrillator"]
    assert "Taginfo" in by_id["aed"]["note"] and "emergency=aed" in by_id["aed"]["note"]
    assert by_id["hospital"]["osm_tags"] == ["amenity=hospital"]
    assert by_id["playground"]["osm_tags"] == ["leisure=playground"]
    assert by_id["bicycle_repair"]["osm_tags"] == ["amenity=bicycle_repair_station"]
    assert all(row["label"] and row["note"] for row in categories["categories"])

    # Status over the tool layer works offline too.
    host = _host(tmp_path)
    with host:
        assert host.call_tool("nearby_status", {})["keyless"] is True
        assert host.call_tool("nearby_categories", {})["count"] == 12


def test_build_query_is_safe_and_allowlisted():
    store_mod = submodule("store")
    query = store_mod.build_query("pharmacy", 43.6532, -79.3832, 500, 20)
    assert query == (
        '[out:json][timeout:25];'
        '(nwr["amenity"="pharmacy"](around:500,43.653200,-79.383200););'
        "out center 50;"
    )
    aed = store_mod.build_query("aed", 43.6532, -79.3832, 700, 5)
    assert 'nwr["emergency"="defibrillator"]' in aed
    assert "emergency=aed" not in aed
    writer = store_mod.build_query("drinking_water", -33.8688, 151.2093, 1000, 50)
    assert 'nwr["amenity"="drinking_water"](around:1000,-33.868800,151.209300)' in writer

    # Category text is an allowlist lookup, never interpolated into QL.
    for bad in ("pharmacy\"];out;", "PHARMACY", "", "restaurant"):
        with pytest.raises(ValueError):
            store_mod.build_query(bad, 43.6532, -79.3832, 500, 20)

    with pytest.raises(store_mod.NearbyError) as excinfo:
        store_mod.build_query("pharmacy", 91.0, -79.3832, 500, 20)
    assert excinfo.value.reason == "invalid_args"
    with pytest.raises(store_mod.NearbyError):
        store_mod.build_query("pharmacy", 43.6532, -181.0, 500, 20)
    for radius in (99, 5001, "wide"):
        with pytest.raises(store_mod.NearbyError):
            store_mod.build_query("pharmacy", 43.6532, -79.3832, radius, 20)
    for limit in (0, 51):
        with pytest.raises(store_mod.NearbyError):
            store_mod.build_query("pharmacy", 43.6532, -79.3832, 500, limit)


def test_haversine_and_normalization(tmp_path):
    store_mod = submodule("store")
    assert store_mod.haversine_m(43.6532, -79.3832, 43.6532, -79.3832) == 0.0
    one_degree = store_mod.haversine_m(0.0, 0.0, 1.0, 0.0)
    assert abs(one_degree - 111194.93) < 1.0

    result = store_mod.NearbyStore(_services(tmp_path, use_mirror_fallback=False))
    assert result._timeout() == 25.0

    payload = PHARMACY_PAYLOAD
    store_mod.NearbyStore._validate_payload("test", payload)
    rows = [
        row
        for row in (
            store_mod.normalize_element(element, "pharmacy", *ORIGIN)
            for element in payload["elements"]
        )
        if row is not None
    ]
    assert len(rows) == 4
    by_id = {row["osm_id"]: row for row in rows}

    unnamed = by_id[900001]
    assert unnamed == {
        "osm_type": "node",
        "osm_id": 900001,
        "name": None,
        "category": "pharmacy",
        "lat": 43.6532,
        "lon": -79.3832,
        "address_short": None,
        "phone": None,
        "opening_hours": None,
        "wheelchair": None,
        "website": None,
        "osm_url": "https://www.openstreetmap.org/node/900001",
        "distance_m": 0.0,
    }

    rexall = by_id[281669588]
    assert rexall["name"] == "Rexall"
    assert rexall["address_short"] == "159 Yonge Street, Toronto"
    assert rexall["phone"] == "+1 416-555-0100"
    assert rexall["opening_hours"] == "08:00-22:00"
    assert rexall["wheelchair"] == "yes"
    assert rexall["website"] == "https://www.rexall.ca/storelocator/store/8161"
    assert rexall["osm_url"] == "https://www.openstreetmap.org/node/281669588"
    expected = round(store_mod.haversine_m(*ORIGIN, 43.6518746, -79.378851), 1)
    assert rexall["distance_m"] == expected and expected > 0

    way = by_id[555002]
    assert way["osm_type"] == "way"
    assert way["name"] == "Shoppers Drug Mart"
    assert way["lat"] == 43.6568051 and way["lon"] == -79.3807008
    assert way["address_short"] == "1 Bloor Street East, Toronto"
    assert way["phone"] == "+1 416-555-0200"
    assert way["website"] == "https://www.shoppersdrugmart.ca/"
    assert way["osm_url"] == "https://www.openstreetmap.org/way/555002"

    relation = by_id[777003]
    assert relation["osm_type"] == "relation"
    assert relation["name"] == "Unnamed Chain Pharmacy"  # brand fallback
    assert relation["address_short"] == "Spadina Avenue, Toronto, M5V 2T6"
    assert relation["website"] is None  # non-http(s) scheme dropped
    assert relation["osm_url"] == "https://www.openstreetmap.org/relation/777003"


def test_search_via_fake_fetcher_and_sorting(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"overpass-api.de": PHARMACY_PAYLOAD})
    store = store_mod.NearbyStore(_services(tmp_path), fetcher=fetch)
    result = store.search(*ORIGIN, "pharmacy", radius_m=500, limit=2)

    assert result["ok"] is True
    assert result["query"] == {
        "lat": 43.6532,
        "lon": -79.3832,
        "category": "pharmacy",
        "radius_m": 500,
        "limit": 2,
    }
    assert result["count"] == 2
    assert result["candidates"] == len(PHARMACY_PAYLOAD["elements"])
    assert result["endpoint"] == "https://overpass-api.de/api/interpreter"
    assert result["fallback_used"] is False and result["http_attempts"] == 1
    assert [row["osm_id"] for row in result["results"]] == [900001, 281669588]
    distances = [row["distance_m"] for row in result["results"]]
    assert distances == sorted(distances)
    assert "ODbL" in result["attribution"]

    assert len(calls) == 1
    call = calls[0]
    assert call["url"] == "https://overpass-api.de/api/interpreter"
    assert call["headers"]["User-Agent"] == USER_AGENT
    assert call["headers"]["Accept"] == "application/json"
    assert call["headers"]["Content-Type"] == "application/x-www-form-urlencoded"
    body = urllib.parse.parse_qs(call["body"].decode("utf-8"))
    assert body == {
        "data": [
            '[out:json][timeout:25];'
            '(nwr["amenity"="pharmacy"](around:500,43.653200,-79.383200););'
            "out center 50;"
        ]
    }

    # Defaults come from settings and are applied when omitted.
    fetch2, calls2 = _fetcher({"overpass-api.de": PHARMACY_PAYLOAD})
    services = _services(tmp_path, default_radius_m=1200, default_limit=3)
    result2 = store_mod.NearbyStore(services, fetcher=fetch2).search(*ORIGIN, "  Pharmacy ")
    assert result2["query"]["category"] == "pharmacy"
    assert result2["query"]["radius_m"] == 1200
    assert result2["query"]["limit"] == 3
    assert len(result2["results"]) == 3
    assert "around:1200,43.653200,-79.383200" in urllib.parse.parse_qs(
        calls2[0]["body"].decode("utf-8")
    )["data"][0]


def test_search_invalid_arguments_before_fetch(tmp_path):
    store_mod = submodule("store")
    called = []

    def fetch(url, headers, body):
        called.append(url)
        return EMPTY_PAYLOAD

    store = store_mod.NearbyStore(_services(tmp_path), fetcher=fetch)
    bad_calls = [
        ((91, -79.3832, "pharmacy"), {}, "invalid_args"),
        ((43.6532, -181, "pharmacy"), {}, "invalid_args"),
        ((43.6532, -79.3832, "restaurant"), {}, "invalid_category"),
        ((43.6532, -79.3832, "   "), {}, "invalid_category"),
        ((43.6532, -79.3832, "pharmacy"), {"radius_m": 99}, "invalid_args"),
        ((43.6532, -79.3832, "pharmacy"), {"radius_m": 5001}, "invalid_args"),
        ((43.6532, -79.3832, "pharmacy"), {"limit": 0}, "invalid_args"),
        ((43.6532, -79.3832, "pharmacy"), {"limit": 51}, "invalid_args"),
        ((float("nan"), -79.3832, "pharmacy"), {}, "invalid_args"),
    ]
    for args, kwargs, reason in bad_calls:
        with pytest.raises(store_mod.NearbyError) as excinfo:
            store.search(*args, **kwargs)
        assert excinfo.value.reason == reason
    assert called == []


def test_fallback_mirror_on_primary_failure(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {
            "overpass-api.de": RuntimeError("primary down"),
            "overpass.kumi.systems": PHARMACY_PAYLOAD,
        }
    )
    result = store_mod.NearbyStore(_services(tmp_path), fetcher=fetch).search(
        *ORIGIN, "pharmacy"
    )
    assert result["fallback_used"] is True and result["http_attempts"] == 2
    assert result["endpoint"] == "https://overpass.kumi.systems/api/interpreter"
    assert [call["url"] for call in calls] == [
        "https://overpass-api.de/api/interpreter",
        "https://overpass.kumi.systems/api/interpreter",
    ]

    # Both endpoints failing reports both names and the last reason.
    fetch_fail, calls_fail = _fetcher(
        {
            "overpass-api.de": RuntimeError("down"),
            "overpass.kumi.systems": RuntimeError("also down"),
        }
    )
    with pytest.raises(store_mod.NearbyError) as excinfo:
        store_mod.NearbyStore(_services(tmp_path), fetcher=fetch_fail).search(
            *ORIGIN, "pharmacy"
        )
    assert excinfo.value.reason == "network"
    assert "overpass-api.de" in str(excinfo.value)
    assert "overpass.kumi.systems" in str(excinfo.value)
    assert len(calls_fail) == 2

    # Fallback disabled makes only one attempt.
    fetch_off, calls_off = _fetcher({"overpass-api.de": RuntimeError("down")})
    services = _services(tmp_path, use_mirror_fallback=False)
    with pytest.raises(store_mod.NearbyError) as excinfo:
        store_mod.NearbyStore(services, fetcher=fetch_off).search(*ORIGIN, "pharmacy")
    assert excinfo.value.reason == "network"
    assert len(calls_off) == 1


def test_payload_validation_and_remark(tmp_path):
    store_mod = submodule("store")
    for bad, reason in (
        ([], "bad_upstream_response"),
        ({}, "bad_upstream_response"),
        ({"elements": "nope"}, "bad_upstream_response"),
        ({"remark": "runtime error: Query timed out", "elements": []}, "upstream_error"),
        ({"remark": "runtime error: out of memory", "elements": []}, "upstream_error"),
    ):
        fetch, _ = _fetcher({"overpass-api.de": bad})
        services = _services(tmp_path, use_mirror_fallback=False)
        with pytest.raises(store_mod.NearbyError) as excinfo:
            store_mod.NearbyStore(services, fetcher=fetch).search(*ORIGIN, "pharmacy")
        assert excinfo.value.reason == reason
    # A harmless remark does not fail a valid payload.
    payload = {"remark": "note: data is experimental", "elements": []}
    store_mod.NearbyStore._validate_payload("test", payload)


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        captured["data"] = request.data
        return _FakeResponse(PHARMACY_PAYLOAD)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=7, use_mirror_fallback=False)
    result = store_mod.NearbyStore(services).search(*ORIGIN, "pharmacy", radius_m=500, limit=20)

    assert result["count"] == 4
    assert captured["url"] == "https://overpass-api.de/api/interpreter"
    assert captured["headers"]["user-agent"] == USER_AGENT
    assert captured["headers"]["accept"] == "application/json"
    assert captured["headers"]["content-type"] == "application/x-www-form-urlencoded"
    assert captured["timeout"] == 7.0
    assert captured["method"] == "POST"
    body = urllib.parse.parse_qs(captured["data"].decode("utf-8"))
    assert "around:500,43.653200,-79.383200" in body["data"][0]


def test_default_urllib_gzip_and_errors(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path, use_mirror_fallback=False)

    body = gzip.compress(json.dumps(PHARMACY_PAYLOAD).encode("utf-8"))
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=body),
    )
    assert store_mod.NearbyStore(services).search(*ORIGIN, "pharmacy")["count"] == 4

    def raise_exc(exc):
        def fake_urlopen(request, timeout=None):
            raise exc

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)

    def run():
        return tools_mod.search(
            services, tools_mod.NearbySearchParams(lat=43.6532, lon=-79.3832, category="pharmacy")
        )

    raise_exc(urllib.error.HTTPError("https://x", 429, "Too Many Requests", {}, None))
    result = run()
    assert isinstance(result, ToolError) and result.details["reason"] == "rate_limited"
    assert "429" in result.message

    raise_exc(urllib.error.HTTPError("https://x", 504, "Gateway Timeout", {}, None))
    result = run()
    assert isinstance(result, ToolError) and result.details["reason"] == "busy"
    assert "504" in result.message

    raise_exc(urllib.error.HTTPError("https://x", 400, "Bad Request", {}, None))
    result = run()
    assert isinstance(result, ToolError) and result.details["reason"] == "bad_request"

    raise_exc(urllib.error.HTTPError("https://x", 403, "Forbidden", {}, None))
    result = run()
    assert isinstance(result, ToolError) and result.details["reason"] == "http"

    raise_exc(urllib.error.URLError("offline"))
    result = run()
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    raise_exc(TimeoutError("slow"))
    result = run()
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"<html>not json</html>"),
    )
    result = run()
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 64)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"x" * 256),
    )
    result = run()
    assert isinstance(result, ToolError) and result.details["reason"] == "too_large"
    assert "too large" in result.message.lower()


def test_tool_layer_strictness_and_handler_boundary(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(PHARMACY_PAYLOAD),
    )
    host = _host(tmp_path, use_mirror_fallback=False)
    with host:
        result = host.call_tool("nearby_search", {"lat": 43.6532, "lon": -79.3832, "category": "pharmacy"})
        assert result["ok"] is True and result["query"]["radius_m"] == 700
        assert result["query"]["limit"] == 20
        assert set(result["results"][0]) == {
            "osm_type",
            "osm_id",
            "name",
            "category",
            "lat",
            "lon",
            "address_short",
            "phone",
            "opening_hours",
            "wheelchair",
            "website",
            "osm_url",
            "distance_m",
        }

        bad_category = host.call_tool(
            "nearby_search", {"lat": 43.6532, "lon": -79.3832, "category": "restaurant"}
        )
        assert isinstance(bad_category, ToolError)
        assert bad_category.details["reason"] == "invalid_category"
        assert "hospital" in bad_category.message

        with pytest.raises(ArgumentError):
            host.call_tool("nearby_search", {"lon": -79.3832, "category": "pharmacy"})
        with pytest.raises(ArgumentError):
            host.call_tool("nearby_search", {"lat": 91, "lon": -79.3832, "category": "pharmacy"})
        with pytest.raises(ArgumentError):
            host.call_tool("nearby_search", {"lat": 43.6, "lon": -181, "category": "pharmacy"})
        with pytest.raises(ArgumentError):
            host.call_tool("nearby_search", {"lat": 43.6, "lon": -79.3})
        with pytest.raises(ArgumentError):
            host.call_tool(
                "nearby_search", {"lat": 43.6, "lon": -79.3, "category": "pharmacy", "radius_m": 99}
            )
        with pytest.raises(ArgumentError):
            host.call_tool(
                "nearby_search", {"lat": 43.6, "lon": -79.3, "category": "pharmacy", "radius_m": 5001}
            )
        with pytest.raises(ArgumentError):
            host.call_tool(
                "nearby_search", {"lat": 43.6, "lon": -79.3, "category": "pharmacy", "limit": 0}
            )
        with pytest.raises(ArgumentError):
            host.call_tool(
                "nearby_search", {"lat": 43.6, "lon": -79.3, "category": "pharmacy", "limit": 51}
            )
        with pytest.raises(ArgumentError):
            host.call_tool(
                "nearby_search",
                {"lat": 43.6, "lon": -79.3, "category": "pharmacy", "extra": 1},
            )
        with pytest.raises(ArgumentError):
            host.call_tool("nearby_search", {"lat": 43.6, "lon": -79.3, "category": 42})

        # A non-urllib exception is caught at the handler boundary and returned as ToolError.
        monkeypatch.setattr(
            store_mod.urllib.request,
            "urlopen",
            lambda request, timeout=None: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        boundary = host.call_tool(
            "nearby_search", {"lat": 43.6, "lon": -79.3, "category": "pharmacy"}
        )
        assert isinstance(boundary, ToolError)
        assert boundary.details["reason"] == "error"
        assert "RuntimeError" in boundary.message


def test_cli_offline_surface(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        captured.append(request)
        url = request.full_url
        payload = EMPTY_PAYLOAD if "around:9999" in urllib.parse.parse_qs(
            request.data.decode("utf-8")
        ).get("data", [""])[0] else PHARMACY_PAYLOAD
        assert "overpass-api.de" in url
        return _FakeResponse(payload)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path, use_mirror_fallback=False)
    with host:
        root = host.run_command("nearby")
        assert root.status == 0 and "eva nearby search --lat LAT --lon LON" in root.text
        assert "emergency=defibrillator" not in root.text

        status_text = host.run_command("nearby status")
        assert status_text.status == 0
        assert "OpenStreetMap Overpass" in status_text.text
        assert "ODbL" in status_text.text
        assert "overpass-api.de" in status_text.text

        status_json = host.run_command("nearby status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["keyless"] is True and payload["timeout_seconds"] == 25.0
        assert len(payload["categories"]) == 12

        categories_text = host.run_command("nearby categories")
        assert categories_text.status == 0
        assert "emergency=defibrillator" in categories_text.text
        assert "bicycle_repair" in categories_text.text

        categories_json = host.run_command("nearby categories", ["--json"])
        assert categories_json.status == 0
        assert json.loads(categories_json.text)["count"] == 12

        search_json = host.run_command(
            "nearby search",
            [
                "--lat",
                "43.6532",
                "--lon",
                "-79.3832",
                "--category",
                "pharmacy",
                "--radius-m",
                "500",
                "--limit",
                "2",
                "--json",
            ],
        )
        assert search_json.status == 0
        result = json.loads(search_json.text)
        assert result["count"] == 2 and result["query"]["radius_m"] == 500
        assert result["results"][0]["osm_id"] == 900001
        body = urllib.parse.parse_qs(captured[-1].data.decode("utf-8"))
        assert "around:500,43.653200,-79.383200" in body["data"][0]

        search_text = host.run_command(
            "nearby search",
            ["--lat", "43.6532", "--lon", "-79.3832", "--category", "pharmacy"],
        )
        assert search_text.status == 0
        assert "Rexall" in search_text.text
        assert "within 700 m" in search_text.text
        assert "ODbL" in search_text.text

        # Missing/invalid CLI args exit 1 with a cross.
        missing = host.run_command("nearby search", ["--lon", "-79.3832", "--category", "pharmacy"])
        assert missing.status == 1 and missing.text.startswith("✗")
        assert "--lat" in missing.text

        missing_category = host.run_command("nearby search", ["--lat", "43.6", "--lon", "-79.3"])
        assert missing_category.status == 1 and missing_category.text.startswith("✗")

        bad_category = host.run_command(
            "nearby search",
            ["--lat", "43.6", "--lon", "-79.3", "--category", "restaurant"],
        )
        assert bad_category.status == 1
        assert bad_category.text.startswith("✗")
        assert "Unsupported category" in bad_category.text

        bad_radius = host.run_command(
            "nearby search",
            ["--lat", "43.6", "--lon", "-79.3", "--category", "pharmacy", "--radius-m", "99"],
        )
        assert bad_radius.status == 1 and bad_radius.text.startswith("✗")

        bad_limit = host.run_command(
            "nearby search",
            ["--lat", "43.6", "--lon", "-79.3", "--category", "pharmacy", "--limit", "51"],
        )
        assert bad_limit.status == 1 and bad_limit.text.startswith("✗")

        # Empty results are normal, not an error.
        empty = host.run_command(
            "nearby search",
            ["--lat", "43.6", "--lon", "-79.3", "--category", "pharmacy", "--radius-m", "9999"],
        )
        assert empty.status == 1 and "5000" in empty.text  # radius cap rejects before network

        def offline(request, timeout=None):
            raise urllib.error.URLError("no route")

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
        failed = host.run_command(
            "nearby search",
            ["--lat", "43.6", "--lon", "-79.3", "--category", "pharmacy"],
        )
        assert failed.status == 1 and failed.text.startswith("✗")
        assert "network" in failed.text.lower()


def test_cli_empty_results_within_cap(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(EMPTY_PAYLOAD),
    )
    host = _host(tmp_path, use_mirror_fallback=False)
    with host:
        empty = host.run_command(
            "nearby search",
            ["--lat", "43.6", "--lon", "-79.3", "--category", "pharmacy"],
        )
        assert empty.status == 0
        assert "No matching places" in empty.text
        assert "ODbL" in empty.text


def test_readme_licence_and_gitignore_files_present():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "Overpass" in readme and "overpass-api.de" in readme
    assert "ODbL" in readme and "OpenStreetMap" in readme
    assert "not an emergency service" in readme.lower()
    assert "nearby_status" in readme and "nearby_categories" in readme and "nearby_search" in readme
    assert "emergency=defibrillator" in readme
    assert "LICENSE" in {p.name for p in ROOT.iterdir()}
    licence = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in licence and "Akita Labs" in licence
    assert (ROOT / ".gitignore").is_file()
