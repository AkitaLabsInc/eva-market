"""Nature Desk: iNaturalist nearby, taxa, observation detail and CLI (offline)."""
from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from nature_desk_test_support import ROOT, load_package, submodule

FIXTURES = ROOT / "tests" / "fixtures"
USER_AGENT = "Eva Nature Desk/0.1 (contact@example.invalid)"

NEARBY_KEYS = {
    "id",
    "observed_on",
    "common_name",
    "scientific_name",
    "iconic_taxon",
    "place_guess",
    "lat",
    "lon",
    "user",
    "url",
    "photo_url",
    "quality_grade",
    "licence",
    "obscured",
}

TAXON_KEYS = {
    "id",
    "name",
    "common_name",
    "rank",
    "observations_count",
    "iconic_taxon",
    "url",
}

DETAIL_KEYS = {
    "id",
    "species_guess",
    "taxon",
    "observed_on",
    "place_guess",
    "description_short",
    "description_truncated",
    "photos",
    "url",
    "licence",
    "quality_grade",
    "lat",
    "lon",
    "user",
    "obscured",
    "source",
    "verified_on",
}


def _fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="nature-desk",
    )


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
    assert names == [
        "nature_nearby",
        "nature_observation",
        "nature_status",
        "nature_taxon",
    ]
    assert all(tool.toolset == "nature-desk" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: nature-desk" in text
    assert "label: Nature Desk" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "  default_nearby_limit:" in text
    assert "  default_taxon_limit:" in text
    assert "api.inaturalist.org" in text
    assert "no api key" in text.lower()
    assert "telemetry" in text.lower()
    assert "licence" in text.lower()

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "nature",
        "nature nearby",
        "nature observation",
        "nature status",
        "nature taxon",
    ]
    assert not any(name.startswith("nature-desk") for name in cli_names)


def test_status_reports_sources_limits_and_caveats_without_network(tmp_path):
    store_mod = submodule("store")
    called = []
    services = _services(
        tmp_path,
        request_timeout_seconds=7,
        default_nearby_limit=5,
        default_taxon_limit=4,
    )
    store = store_mod.NatureStore(services, fetcher=lambda url, headers: called.append(url))
    result = store.status()
    assert called == []

    assert result["ok"] is True
    assert result["plugin"] == "nature-desk"
    assert result["version"] == "0.1.0"
    assert result["keyless"] is True
    assert result["verified_on"] == "2027-01-02"
    assert result["timeout_seconds"] == 7.0
    assert result["settings"] == {
        "request_timeout_seconds": 7.0,
        "default_nearby_limit": 5,
        "default_taxon_limit": 4,
    }
    obs = result["sources"]["observations"]
    assert obs["endpoint"] == "https://api.inaturalist.org/v1/observations"
    assert obs["radius_unit"] == "km"
    assert "radius" in obs["params"] and "quality_grade" in obs["params"]
    assert result["sources"]["taxa"]["endpoint"] == "https://api.inaturalist.org/v1/taxa"
    assert (
        result["sources"]["observation_detail"]["endpoint"]
        == "https://api.inaturalist.org/v1/observations/{id}"
    )
    assert (
        result["sources"]["places_autocomplete"]["endpoint"]
        == "https://api.inaturalist.org/v1/places/autocomplete"
    )
    assert "404" in result["sources"]["places_autocomplete"]["note"]
    assert result["limits"]["radius_km_max"] == 50
    assert result["limits"]["nearby_limit_max"] == 25
    assert result["limits"]["default_nearby_limit"] == 5
    assert result["limits"]["taxon_limit_max"] == 20
    assert result["limits"]["default_taxon_limit"] == 4
    assert result["limits"]["response_bytes_max"] == 8 * 1024 * 1024

    licence = " ".join(str(v) for v in result["licence"].values()).lower()
    assert "vary" in licence or "mixed" in licence
    assert "all rights reserved" in licence
    assert "null" in licence
    assert "MIT" in result["licence"]["code"]
    caveats = " ".join(result["caveats"]).lower()
    assert "citizen science" in caveats
    assert "wrong" in caveats and "tentative" in caveats
    assert "obscured" in caveats
    assert "licence" in caveats
    notes = " ".join(result["notes"]).lower()
    assert "verified live 2027-01-02" in notes
    assert "places" in notes and "404" in notes
    assert "quality_grade=all" in notes or "quality_grade" in notes
    assert "no api key" in notes
    assert "api.inaturalist.org" in notes


def test_settings_clamp_to_documented_ranges(tmp_path):
    store_mod = submodule("store")
    services = _services(
        tmp_path,
        request_timeout_seconds=999,
        default_nearby_limit=99,
        default_taxon_limit=99,
    )
    status = store_mod.NatureStore(services).status()
    assert status["timeout_seconds"] == 120.0
    assert status["settings"]["default_nearby_limit"] == 25
    assert status["settings"]["default_taxon_limit"] == 20

    services = _services(
        tmp_path,
        request_timeout_seconds=0,
        default_nearby_limit=0,
        default_taxon_limit=0,
    )
    status = store_mod.NatureStore(services).status()
    assert status["timeout_seconds"] == 1.0
    assert status["settings"]["default_nearby_limit"] == 1
    assert status["settings"]["default_taxon_limit"] == 1


def test_nearby_normalizes_live_shape(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/observations?": _fixture("observations_nearby.json")})
    services = _services(tmp_path)
    result = store_mod.NatureStore(services, fetcher=fetch).nearby(43.6532, -79.3832)

    assert result["ok"] is True
    assert result["plugin"] == "nature-desk"
    assert result["lat"] == 43.6532 and result["lon"] == -79.3832
    assert result["radius_km"] == 5.0
    assert result["quality"] == "research"
    assert result["taxon_name"] is None
    assert result["limit"] == 15
    assert result["count"] == 3
    assert result["total_results"] == 106445
    assert result["source"] == "iNaturalist"
    assert "licence" in " ".join(result["caveats"]).lower()

    rows = result["results"]
    assert len(rows) == 3
    first = rows[0]
    assert set(first) == NEARBY_KEYS
    assert first["id"] == 423097529
    assert first["observed_on"] == "2027-01-01"
    assert first["common_name"] == "Mallard"
    assert first["scientific_name"] == "Anas platyrhynchos"
    assert first["iconic_taxon"] == "Aves"
    assert first["place_guess"] == "South Riverdale, Toronto, ON, Canada"
    assert first["lat"] == pytest.approx(43.6338623072)
    assert first["lon"] == pytest.approx(-79.3281924651)
    assert first["user"] == "stef_osteoglossidae"
    assert first["url"] == "https://www.inaturalist.org/observations/423097529"
    assert first["photo_url"] == "https://static.inaturalist.org/photos/780419964/medium.jpg"
    assert first["quality_grade"] == "research"
    assert first["licence"] is None
    assert first["obscured"] is False

    second = rows[1]
    assert second["common_name"] == "Christmas-rose"
    assert second["licence"] == "cc-by-nc"
    assert second["photo_url"].startswith("https://inaturalist-open-data.s3.amazonaws.com/")
    assert second["photo_url"].endswith("/medium.jpg")

    # Third record has no location string: coordinates come from GeoJSON.
    third = rows[2]
    assert third["lat"] == pytest.approx(43.6872774098)
    assert third["lon"] == pytest.approx(-79.3670268717)
    assert third["obscured"] is True
    assert third["licence"] == "cc0"

    assert len(calls) == 1
    url, headers = calls[0]
    parsed = urllib.parse.urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "api.inaturalist.org"
    assert parsed.path == "/v1/observations"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["lat"] == ["43.6532"]
    assert query["lng"] == ["-79.3832"]
    assert query["radius"] == ["5.0"]
    assert query["per_page"] == ["15"]
    assert query["order_by"] == ["observed_on"]
    assert query["quality_grade"] == ["research"]
    assert "taxon_name" not in query
    assert headers["User-Agent"] == USER_AGENT
    assert headers["Accept"] == "application/json"


def test_nearby_taxon_quality_radius_and_limit(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/observations?": _fixture("observations_nearby.json")})
    services = _services(tmp_path)
    store = store_mod.NatureStore(services, fetcher=fetch)

    result = store.nearby(
        43.6532,
        -79.3832,
        radius_km=50,
        taxon_name=" Northern Cardinal ",
        quality="casual",
        limit=2,
    )
    assert result["radius_km"] == 50.0
    assert result["taxon_name"] == "Northern Cardinal"
    assert result["quality"] == "casual"
    assert result["limit"] == 2
    assert result["count"] == 2
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)
    assert query["radius"] == ["50.0"]
    assert query["taxon_name"] == ["Northern Cardinal"]
    assert query["quality_grade"] == ["casual"]
    assert query["per_page"] == ["2"]

    # quality=all omits the upstream quality_grade filter entirely.
    store.nearby(43.6532, -79.3832, quality="all", limit=99)
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)
    assert "quality_grade" not in query
    assert query["per_page"] == ["25"]  # clamped

    store.nearby(43.6532, -79.3832, quality="needs_id", limit=0)
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)
    assert query["quality_grade"] == ["needs_id"]
    assert query["per_page"] == ["1"]  # clamped

    # Settings drive the default limit.
    services = _services(tmp_path, default_nearby_limit=5)
    fetch2, calls2 = _fetcher({"/observations?": _fixture("observations_nearby.json")})
    result = store_mod.NatureStore(services, fetcher=fetch2).nearby(43.6532, -79.3832)
    assert result["limit"] == 5
    assert urllib.parse.parse_qs(urllib.parse.urlparse(calls2[0][0]).query)["per_page"] == ["5"]


def test_nearby_validation_happens_before_fetch(tmp_path):
    store_mod = submodule("store")
    called = []
    store = store_mod.NatureStore(
        _services(tmp_path), fetcher=lambda url, headers: called.append(url)
    )
    cases = [
        ((91, 0), {}, "invalid_coordinate"),
        ((-91, 0), {}, "invalid_coordinate"),
        ((0, 181), {}, "invalid_coordinate"),
        ((0, -181), {}, "invalid_coordinate"),
        (("north", 0), {}, "invalid_coordinate"),
        ((43, -79), {"radius_km": 0.01}, "invalid_radius"),
        ((43, -79), {"radius_km": 50.1}, "invalid_radius"),
        ((43, -79), {"radius_km": "far"}, "invalid_radius"),
        ((43, -79), {"quality": "amazing"}, "invalid_quality"),
        ((43, -79), {"taxon_name": "   "}, "invalid_taxon"),
        ((43, -79), {"taxon_name": "x" * 257}, "invalid_taxon"),
        ((43, -79), {"limit": "many"}, "invalid_limit"),
    ]
    for coords, kwargs, reason in cases:
        with pytest.raises(store_mod.NatureError) as excinfo:
            store.nearby(*coords, **kwargs)
        assert excinfo.value.reason == reason
    assert called == []


def test_taxon_normalizes_live_shape(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/taxa?": _fixture("taxa_search.json")})
    services = _services(tmp_path)
    result = store_mod.NatureStore(services, fetcher=fetch).taxon("northern cardinal")

    assert result["ok"] is True
    assert result["plugin"] == "nature-desk"
    assert result["query"] == "northern cardinal"
    assert result["limit"] == 10
    assert result["count"] == 2
    assert result["total_results"] == 2
    assert result["source"] == "iNaturalist"
    assert "notes" in result and result["notes"]
    rows = result["results"]
    assert set(rows[0]) == TAXON_KEYS
    assert rows[0] == {
        "id": 9083,
        "name": "Cardinalis cardinalis",
        "common_name": "Northern Cardinal",
        "rank": "species",
        "observations_count": 406109,
        "iconic_taxon": "Aves",
        "url": "https://www.inaturalist.org/taxa/9083",
    }
    assert rows[1]["rank"] == "hybrid"
    assert rows[1]["url"] == "https://www.inaturalist.org/taxa/846961"

    url, headers = calls[0]
    parsed = urllib.parse.urlparse(url)
    assert parsed.scheme == "https" and parsed.netloc == "api.inaturalist.org"
    assert parsed.path == "/v1/taxa"
    query = urllib.parse.parse_qs(parsed.query)
    assert query == {"q": ["northern cardinal"], "per_page": ["10"]}
    assert headers["User-Agent"] == USER_AGENT


def test_taxon_validation_and_limit_clamp(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/taxa?": _fixture("taxa_search.json")})
    store = store_mod.NatureStore(_services(tmp_path), fetcher=fetch)

    assert store.taxon("cardinal", limit=2)["count"] == 2
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)
    assert query["per_page"] == ["2"]

    assert store.taxon("cardinal", limit=100)["limit"] == 20
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)
    assert query["per_page"] == ["20"]

    for bad in ("", "   ", None, "x" * 257):
        with pytest.raises(store_mod.NatureError) as excinfo:
            store.taxon(bad)
        assert excinfo.value.reason == "invalid_query"


def test_observation_normalizes_live_shape(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/observations/423202590": _fixture("observation_detail.json")})
    store = store_mod.NatureStore(_services(tmp_path), fetcher=fetch)
    result = store.observation(423202590)

    assert set(result) == DETAIL_KEYS
    assert result["id"] == 423202590
    assert result["species_guess"] == "Spotted at Bronte Creek"
    assert result["observed_on"] == "2026-12-31"
    assert result["taxon"] == {
        "id": 9083,
        "name": "Cardinalis cardinalis",
        "common_name": "Northern Cardinal",
        "rank": "species",
        "iconic_taxon": "Aves",
    }
    assert result["place_guess"] == "Bronte Creek, Ontario, Canada"
    assert result["description_short"] == "Spotted at Bronte Creek & trail."
    assert result["description_truncated"] is False
    assert result["url"] == "https://www.inaturalist.org/observations/423202590"
    assert result["licence"] == "cc-by-nc"
    assert result["quality_grade"] == "research"
    assert result["lat"] == pytest.approx(43.3959)
    assert result["lon"] == pytest.approx(-79.739)
    assert result["user"] == "birder42"
    assert result["obscured"] is False
    assert result["source"] == "iNaturalist"
    assert result["verified_on"] == "2027-01-02"
    assert len(result["photos"]) == 1
    assert result["photos"][0] == {
        "url": "https://inaturalist-open-data.s3.amazonaws.com/photos/780586696/medium.jpg",
        "licence": "cc-by-nc",
        "attribution": "(c) birder42, some rights reserved (CC BY-NC)",
    }
    assert calls[0][0] == "https://api.inaturalist.org/v1/observations/423202590"


def test_observation_description_is_html_stripped_and_capped(tmp_path):
    store_mod = submodule("store")
    long_payload = _fixture("observation_detail.json")
    long_payload["results"][0]["description"] = (
        "<p>" + ("word " * 400) + "</p><script>alert(1)</script>"
    )
    fetch, _ = _fetcher({"/observations/": long_payload})
    result = store_mod.NatureStore(_services(tmp_path), fetcher=fetch).observation("423202590")
    assert len(result["description_short"]) <= 1000
    assert result["description_truncated"] is True
    assert "<" not in result["description_short"]
    # Script body is text data for HTMLParser; tags are gone.
    assert "alert" not in result["description_short"] or len(result["description_short"]) == 1000


def test_observation_not_found_and_invalid_id(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)
    fetch, calls = _fetcher(
        {
            "/observations/423202590": _fixture("observation_detail.json"),
            "/observations/": _fixture("observations_empty.json"),
        }
    )
    store = store_mod.NatureStore(services, fetcher=fetch)

    with pytest.raises(store_mod.NatureError) as excinfo:
        store.observation(999999999999)
    assert excinfo.value.reason == "not_found"
    assert "999999999999" in str(excinfo.value)

    result = tools_mod.observation(
        services, tools_mod.NatureObservationParams(id=999999999999)
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "not_found"

    for bad in ("abc", "12x", "-3", 0, -1, True, 1.5):
        with pytest.raises(store_mod.NatureError) as excinfo:
            store.observation(bad)
        assert excinfo.value.reason == "invalid_id"
    assert store.observation("423202590")["id"] == 423202590


def test_error_mapping_via_tools(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def raise_exc(exc):
        def fake_urlopen(request, timeout=None):
            raise exc

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)

    raise_exc(urllib.error.HTTPError("https://x", 429, "Too Many Requests", {}, None))
    result = tools_mod.taxon(services, tools_mod.NatureTaxonParams(query="cardinal"))
    assert isinstance(result, ToolError) and result.details["reason"] == "rate_limit"
    assert "429" in result.message

    raise_exc(urllib.error.HTTPError("https://x", 500, "Server Error", {}, None))
    result = tools_mod.nearby(
        services, tools_mod.NatureNearbyParams(lat=43.65, lon=-79.38)
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "http"
    assert "500" in result.message

    raise_exc(urllib.error.HTTPError("https://x", 404, "Not Found", {}, None))
    result = tools_mod.observation(
        services, tools_mod.NatureObservationParams(id=423202590)
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "not_found"

    raise_exc(urllib.error.URLError("offline"))
    result = tools_mod.taxon(services, tools_mod.NatureTaxonParams(query="cardinal"))
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    raise_exc(TimeoutError("slow"))
    result = tools_mod.nearby(
        services, tools_mod.NatureNearbyParams(lat=43.65, lon=-79.38)
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"<html>not json</html>"),
    )
    result = tools_mod.taxon(services, tools_mod.NatureTaxonParams(query="cardinal"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 32)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"x" * 64),
    )
    result = tools_mod.taxon(services, tools_mod.NatureTaxonParams(query="cardinal"))
    assert isinstance(result, ToolError) and result.details["reason"] == "too_large"
    assert "too large" in result.message.lower()

    # Fetcher exceptions and malformed payloads.
    fetch, _ = _fetcher({"/taxa": RuntimeError("boom")})
    store = store_mod.NatureStore(services, fetcher=fetch)
    with pytest.raises(store_mod.NatureError) as excinfo:
        store.taxon("cardinal")
    assert excinfo.value.reason == "network"

    fetch, _ = _fetcher({"/observations": {"total_results": 1}})
    store = store_mod.NatureStore(services, fetcher=fetch)
    with pytest.raises(store_mod.NatureError) as excinfo:
        store.nearby(43.65, -79.38)
    assert excinfo.value.reason == "bad_upstream_response"


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {
            key.lower(): value for key, value in request.header_items()
        }
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        return _FakeResponse(_fixture("observations_nearby.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=7)
    result = store_mod.NatureStore(services).nearby(43.6532, -79.3832)

    assert result["count"] == 3
    assert captured["url"].startswith("https://api.inaturalist.org/v1/observations?")
    assert captured["headers"]["user-agent"] == USER_AGENT
    assert captured["headers"]["accept"] == "application/json"
    assert captured["timeout"] == 7.0
    assert captured["method"] == "GET"


def test_default_urllib_decodes_gzip_responses(tmp_path, monkeypatch):
    store_mod = submodule("store")
    body = gzip.compress(json.dumps(_fixture("taxa_search.json")).encode("utf-8"))
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=body),
    )
    result = store_mod.NatureStore(_services(tmp_path)).taxon("cardinal")
    assert result["count"] == 2


def test_tool_schema_strictness_and_toolerror_paths(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "/observations/423202590" in url:
            return _FakeResponse(_fixture("observation_detail.json"))
        if "/observations/" in url:
            return _FakeResponse(_fixture("observations_empty.json"))
        if "/observations?" in url:
            return _FakeResponse(_fixture("observations_nearby.json"))
        return _FakeResponse(_fixture("taxa_search.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        status = host.call_tool("nature_status", {})
        assert status["ok"] is True and status["keyless"] is True

        nearby = host.call_tool("nature_nearby", {"lat": 43.6532, "lon": -79.3832})
        assert nearby["count"] == 3
        assert set(nearby["results"][0]) == NEARBY_KEYS

        casual = host.call_tool(
            "nature_nearby",
            {"lat": 43.6532, "lon": -79.3832, "quality": "casual", "limit": 2},
        )
        assert casual["limit"] == 2 and casual["count"] == 2

        bad_quality = host.call_tool(
            "nature_nearby", {"lat": 43.6532, "lon": -79.3832, "quality": "nope"}
        )
        assert isinstance(bad_quality, ToolError)
        assert bad_quality.details["reason"] == "invalid_quality"

        blank_taxon = host.call_tool(
            "nature_nearby", {"lat": 43.6532, "lon": -79.3832, "taxon_name": "  "}
        )
        assert isinstance(blank_taxon, ToolError)
        assert blank_taxon.details["reason"] == "invalid_taxon"

        taxon = host.call_tool("nature_taxon", {"query": "northern cardinal"})
        assert taxon["count"] == 2
        assert set(taxon["results"][0]) == TAXON_KEYS

        empty_query = host.call_tool("nature_taxon", {"query": "   "})
        assert isinstance(empty_query, ToolError)
        assert empty_query.details["reason"] == "invalid_query"

        detail = host.call_tool("nature_observation", {"id": 423202590})
        assert detail["id"] == 423202590
        assert set(detail) == DETAIL_KEYS

        missing = host.call_tool("nature_observation", {"id": 999})
        assert isinstance(missing, ToolError)
        assert missing.details["reason"] == "not_found"

        with pytest.raises(ArgumentError):
            host.call_tool("nature_nearby", {"lat": 43.6532})
        with pytest.raises(ArgumentError):
            host.call_tool(
                "nature_nearby",
                {"lat": 43.6532, "lon": -79.3832, "extra": 1},
            )
        with pytest.raises(ArgumentError):
            host.call_tool("nature_nearby", {"lat": 91, "lon": -79.3832})
        with pytest.raises(ArgumentError):
            host.call_tool(
                "nature_nearby",
                {"lat": 43.6532, "lon": -79.3832, "radius_km": 51},
            )
        with pytest.raises(ArgumentError):
            host.call_tool(
                "nature_nearby",
                {"lat": 43.6532, "lon": -79.3832, "radius_km": 0},
            )
        with pytest.raises(ArgumentError):
            host.call_tool(
                "nature_nearby",
                {"lat": 43.6532, "lon": -79.3832, "limit": 26},
            )
        with pytest.raises(ArgumentError):
            host.call_tool(
                "nature_nearby",
                {"lat": 43.6532, "lon": -79.3832, "limit": 0},
            )
        with pytest.raises(ArgumentError):
            host.call_tool("nature_nearby", {"lat": "43", "lon": -79.3832})
        with pytest.raises(ArgumentError):
            host.call_tool("nature_taxon", {"query": "cardinal", "limit": 21})
        with pytest.raises(ArgumentError):
            host.call_tool("nature_taxon", {})
        with pytest.raises(ArgumentError):
            host.call_tool("nature_observation", {})
        with pytest.raises(ArgumentError):
            host.call_tool("nature_observation", {"id": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("nature_observation", {"id": "423202590"})


def test_cli_offline_surface(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        captured.append(request.full_url)
        url = request.full_url
        if "/observations/423202590" in url:
            return _FakeResponse(_fixture("observation_detail.json"))
        if "/observations/" in url:
            return _FakeResponse(_fixture("observations_empty.json"))
        if "/observations?" in url:
            return _FakeResponse(_fixture("observations_nearby.json"))
        if "no-match" in urllib.parse.unquote(url):
            return _FakeResponse({"total_results": 0, "page": 1, "per_page": 10, "results": []})
        return _FakeResponse(_fixture("taxa_search.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        root = host.run_command("nature")
        assert root.status == 0 and "eva nature nearby LAT LON" in root.text

        status_text = host.run_command("nature status")
        assert status_text.status == 0
        assert "iNaturalist" in status_text.text
        assert "mixed" in status_text.text.lower()
        assert "citizen science" in status_text.text.lower()

        status_json = host.run_command("nature status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["keyless"] is True
        assert payload["timeout_seconds"] == 15.0

        nearby_json = host.run_command(
            "nature nearby",
            ["43.6532", "-79.3832", "--radius-km", "5", "--taxon", "Mallard", "--json"],
        )
        assert nearby_json.status == 0
        nearby = json.loads(nearby_json.text)
        assert nearby["radius_km"] == 5.0
        assert nearby["taxon_name"] == "Mallard"
        assert nearby["count"] == 3
        last_query = urllib.parse.parse_qs(urllib.parse.urlparse(captured[-1]).query)
        assert last_query["taxon_name"] == ["Mallard"]
        assert last_query["radius"] == ["5.0"]

        nearby_text = host.run_command("nature nearby", ["43.6532", "-79.3832"])
        assert nearby_text.status == 0
        assert "Nearby observations" in nearby_text.text
        assert "Mallard" in nearby_text.text
        assert "https://www.inaturalist.org/observations/423097529" in nearby_text.text
        assert "Citizen science" in nearby_text.text

        # CLI clamps limit above the cap at the store boundary.
        clamped = host.run_command(
            "nature nearby", ["43.6532", "-79.3832", "--limit", "99", "--json"]
        )
        assert clamped.status == 0
        assert json.loads(clamped.text)["limit"] == 25

        taxon_json = host.run_command(
            "nature taxon", ["northern cardinal", "--limit", "1", "--json"]
        )
        assert taxon_json.status == 0
        taxon = json.loads(taxon_json.text)
        assert taxon["limit"] == 1 and taxon["count"] == 1

        taxon_text = host.run_command("nature taxon", ["northern cardinal"])
        assert taxon_text.status == 0
        assert "Cardinalis cardinalis" in taxon_text.text
        assert "https://www.inaturalist.org/taxa/9083" in taxon_text.text

        no_match = host.run_command("nature taxon", ["zzz-no-match"])
        assert no_match.status == 0
        assert "No taxa found" in no_match.text

        obs_json = host.run_command("nature observation", ["423202590", "--json"])
        assert obs_json.status == 0
        detail = json.loads(obs_json.text)
        assert detail["id"] == 423202590
        assert detail["description_short"] == "Spotted at Bronte Creek & trail."

        obs_text = host.run_command("nature observation", ["423202590"])
        assert obs_text.status == 0
        assert "Observation #423202590" in obs_text.text
        assert "Bronte Creek" in obs_text.text
        assert "https://www.inaturalist.org/observations/423202590" in obs_text.text

        missing = host.run_command("nature observation", ["999"])
        assert missing.status == 1
        assert missing.text.startswith("✗")
        assert "not found" in missing.text.lower()

        bad_id = host.run_command("nature observation", ["abc"])
        assert bad_id.status == 1
        assert bad_id.text.startswith("✗")

        bad_quality = host.run_command(
            "nature nearby", ["43.6532", "-79.3832", "--quality", "nope"]
        )
        assert bad_quality.status == 1
        assert bad_quality.text.startswith("✗")

        bad_radius = host.run_command(
            "nature nearby", ["43.6532", "-79.3832", "--radius-km", "99"]
        )
        assert bad_radius.status == 1
        assert bad_radius.text.startswith("✗")

        empty_query = host.run_command("nature taxon", ["   "])
        assert empty_query.status == 1
        assert empty_query.text.startswith("✗")

        def offline(request, timeout=None):
            raise urllib.error.URLError("no route")

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
        failed = host.run_command("nature taxon", ["cardinal"])
        assert failed.status == 1
        assert failed.text.startswith("✗")
        assert "network" in failed.text.lower()


def test_readme_and_licence_files_present():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for tool in (
        "nature_status",
        "nature_nearby",
        "nature_taxon",
        "nature_observation",
    ):
        assert tool in readme
    assert "api.inaturalist.org" in readme
    assert "kilometres" in readme
    assert "all rights reserved" in readme
    assert "vary" in readme
    assert "citizen science" in readme.lower()
    assert "places/autocomplete" in readme
    assert "LICENSE" in {p.name for p in ROOT.iterdir()}
    licence = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in licence and "Akita Labs" in licence
