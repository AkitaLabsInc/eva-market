"""Avalanche Watch edge cases: sparse payloads, region resolution quirks, weather nulls, CLI errors."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from avalanche_watch_test_support import load_package, submodule

ID = "afe9ffd14c0637d10e2530857f8e7a8cba0277f33351d3b31c8f37f4111c6ecf"
SLUG = "b69d275f-e1d9-46f4-a260-b6178711ed8d_" + ID
URL = "https://avalanche.ca/forecasts/" + SLUG


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="avalanche-watch",
    )


def _bytes(value):
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    return json.dumps(value).encode("utf-8")


def _fetcher(routes):
    calls = []
    store_mod = submodule("store")

    def fetch(method, url, headers, data):
        calls.append({"method": method, "url": url, "headers": dict(headers), "data": data})
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                if callable(value):
                    result = value(method, url, headers, data)
                    if isinstance(result, store_mod.HttpResult):
                        return result
                    return store_mod.HttpResult(200, {}, _bytes(result))
                if isinstance(value, store_mod.HttpResult):
                    return value
                if isinstance(value, tuple) and len(value) == 3:
                    return store_mod.HttpResult(value[0], value[1], _bytes(value[2]))
                return store_mod.HttpResult(200, {}, _bytes(value))
        raise AssertionError(f"unexpected request: {method} {url}")

    return fetch, calls


def _meta(name, *, slug=None, area_id=None, agency="Avalanche Canada", owner="avalanche-canada", **extra):
    if slug is None:
        slug = f"{name[:6].lower()}-slug"
    if area_id is None:
        area_id = f"{name[:6].lower()}-id"
    item = {
        "product": {"slug": slug, "type": "avalancheforecast", "title": name, "id": slug},
        "area": {"id": area_id, "name": name, "bbox": [-116.0, 50.0, -114.0, 51.5]},
        "icons": [{"type": "ratings", "ratings": {"alp": "moderate", "tln": "low", "btl": "low"}}],
        "centroid": {"longitude": -115.2, "latitude": 50.8},
        "url": f"https://avalanche.ca/en/forecasts/{slug}",
        "owner": {"value": owner, "display": agency},
        "highestDanger": {"value": "moderate", "display": "2 - Moderate"},
    }
    item.update(extra)
    return item


def test_normalize_region_tolerates_missing_fields_and_odd_types():
    store_mod = submodule("store")
    empty = store_mod.normalize_region({})
    assert empty["id"] is None and empty["slug"] is None and empty["name"] is None
    assert empty["province"] is None and empty["agency"] is None
    assert empty["ratings"] is None and empty["centroid"] is None and empty["bbox"] is None
    assert empty["highest_danger"] is None
    assert empty["source"] == "Avalanche Canada"

    odd = store_mod.normalize_region(
        {
            "product": {"slug": "s", "title": "Title Fallback"},
            "area": {"id": "a", "name": "", "bbox": [1, 2]},  # wrong bbox length
            "icons": [{"type": "ratings"}, {"type": "ratings", "ratings": {"alp": "high"}}],
            "centroid": {"longitude": "-115.5", "latitude": "51.2"},
            "owner": {"value": "agency-x"},
            "highestDanger": {},
        }
    )
    assert odd["name"] == "Title Fallback"  # falls back to product title
    assert odd["bbox"] is None
    assert odd["ratings"] == {"alpine": "high", "treeline": None, "below_treeline": None}
    assert odd["centroid"] == {"latitude": 51.2, "longitude": -115.5}
    assert odd["agency"] is None  # display missing, value not substituted
    assert odd["owner"] == "agency-x"


def test_normalize_problem_handles_odd_factors_and_html():
    store_mod = submodule("store")
    problem = {
        "type": {"value": "windslab"},
        "comment": "<p>Wind&nbsp;slab <b>warning</b>.</p>",
        "factors": [
            "junk",
            {"type": None},
            {"type": {"value": "elevation"}, "graphic": None},
            {"type": {"value": "aspect"}, "graphic": {"alt": " North, North, , West "}},
            {"type": {"value": "likelihood"}, "graphic": {"alt": " Likely"}},
        ],
    }
    result = store_mod.normalize_problem(problem)
    assert result["type"] == "windslab"  # display missing -> value
    assert result["type_value"] == "windslab"
    assert result["likelihood"] == "Likely"
    assert result["size"] is None
    assert result["elevation"] == []
    assert result["aspects"] == ["North", "West"]  # deduped, blanks dropped
    assert result["description"] == "Wind slab warning."

    bare = store_mod.normalize_problem({"factors": "not a list"})
    assert bare == {
        "type": None,
        "type_value": None,
        "likelihood": None,
        "size": None,
        "aspects": [],
        "elevation": [],
        "description": None,
    }


def test_normalize_forecast_uuid_name_fallback_and_summary_variants():
    store_mod = submodule("store")
    product = {
        "slug": "slug-x",
        "area": {"id": ID, "name": ID},
        "owner": {"display": "Parks Canada"},
        "report": {
            "title": "Fallback Title",
            "highlights": None,
            "confidence": {"statements": ["  ", None, "Keep me"]},
            "dangerRatings": [
                "junk",
                {"date": {"value": "2027-01-02T23:00:00Z"}, "ratings": {"alp": None}},
            ],
            "problems": ["junk", {"type": {"display": "Wind Slab"}}],
            "summaries": [
                "junk",
                {"type": {"value": "x"}, "content": ["<p>Part one.</p>", "<p>Part two.</p>"]},
                {"type": {"value": "empty"}, "content": "<p> </p>"},
            ],
            "terrainAndTravelAdvice": "<p>Stay conservative.</p>",
        },
    }
    result = store_mod.normalize_forecast(product)
    # area.name is a UUID, so the human title is used instead.
    assert result["region"]["name"] == "Fallback Title"
    assert result["region"]["agency"] == "Parks Canada"
    assert result["region"]["slug"] == "slug-x"
    assert result["danger"] == {"alpine": None, "treeline": None, "below_treeline": None}
    assert result["danger_days"] == [
        {"date": "2027-01-02T23:00:00Z", "day": None, "alpine": None, "treeline": None, "below_treeline": None}
    ]
    assert [p["type"] for p in result["problems"]] == ["Wind Slab"]
    assert result["confidence"]["statements"] == ["Keep me"]
    assert result["summaries"] == [
        {"type": "x", "title": None, "content": "Part one. Part two."}
    ]
    assert result["terrain_advice"] == ["Stay conservative."]
    assert result["highlights"] is None
    assert result["url"] is None
    assert result["issued"] is None

    # A real area name (not UUID-like) is preserved when no metadata region is passed.
    product2 = {
        "area": {"id": ID, "name": "Real Area Name"},
        "report": {"title": "Ignored Title", "problems": []},
        "owner": {"display": "Agency"},
    }
    result2 = store_mod.normalize_forecast(product2)
    assert result2["region"]["name"] == "Real Area Name"
    assert result2["terrain_advice"] == []
    assert result2["summaries"] == []


def test_regions_rejects_bad_metadata_payloads(tmp_path):
    store_mod = submodule("store")
    for payload in ({}, "nope", 42):
        fetch, _ = _fetcher({"metadata": payload})
        with pytest.raises(store_mod.AvalancheError) as excinfo:
            store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch).regions()
        assert excinfo.value.reason == "bad_upstream_response"

    fetch2, _ = _fetcher({"metadata": [{"product": {}, "area": {}}, {}]})
    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch2).regions()
    assert excinfo.value.reason == "bad_upstream_response"

    # Whitespace query lists everything (no filter).
    fetch3, _ = _fetcher({"metadata": [_meta("Chic-Chocs")]})
    result = store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch3).regions("   ")
    assert result["count"] == 1 and result["query"] is None


def test_forecast_slug_is_url_encoded_and_missing_slug_is_an_error(tmp_path):
    store_mod = submodule("store")
    odd_slug = "weird/slug?x=1&y=2"
    meta = [_meta("Odd Region", slug=odd_slug, area_id="odd-id")]
    fetch, calls = _fetcher(
        {
            "metadata": meta,
            "/products/weird%2Fslug%3Fx%3D1%26y%3D2": {"slug": odd_slug, "report": {}},
        }
    )
    result = store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch).forecast("odd region")
    assert result["region"]["slug"] == odd_slug
    assert calls[1]["url"] == (
        "https://api.avalanche.ca/forecasts/en/products/weird%2Fslug%3Fx%3D1%26y%3D2"
    )

    no_slug = [_meta("No Slug", slug="", area_id="no-slug-id")]
    fetch2, calls2 = _fetcher({"metadata": no_slug})
    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch2).forecast("no slug")
    assert excinfo.value.reason == "bad_upstream_response"
    assert len(calls2) == 1


def test_forecast_resolution_case_agency_unique_and_exact(tmp_path):
    store_mod = submodule("store")
    meta = [
        _meta("Chic-Chocs", slug="chic-slug", agency="Avalanche Québec", owner="avalanche-quebec"),
        _meta("Banff", slug="banff-slug", agency="Parks Canada", owner="parks-byk"),
        _meta("Waterton", slug="waterton-slug", agency="Parks Canada", owner="parks-waterton"),
        _meta("Fortress", slug="fortress-slug", agency="Kananaskis", owner="kananaskis"),
    ]
    product = lambda slug: {"slug": slug, "report": {"title": slug}, "owner": {"display": "Agency"}}
    fetch, calls = _fetcher(
        {
            "metadata": meta,
            "banff-slug": product("banff-slug"),
            "chic-slug": product("chic-slug"),
            "fortress-slug": product("fortress-slug"),
        }
    )
    store = store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch)

    # Exact name, different case.
    assert store.forecast("CHIC-CHOCS")["region"]["slug"] == "chic-slug"
    # Unique agency match.
    assert store.forecast("kananaskis")["region"]["slug"] == "fortress-slug"
    # Agency substring with multiple matches -> choices.
    amb = store.forecast("PARKS CANADA")
    assert amb["ambiguous"] is True and amb["count"] == 2
    assert {c["slug"] for c in amb["choices"]} == {"banff-slug", "waterton-slug"}
    # A metadata region with no product slug truthy but product 404 -> not_found.
    fetch2, _ = _fetcher({"metadata": meta, "banff-slug": (404, {}, b"404 page not found")})
    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch2).forecast("banff")
    assert excinfo.value.reason == "not_found"


def test_forecast_product_payload_errors(tmp_path):
    store_mod = submodule("store")
    meta = [_meta("Banff", slug="banff-slug")]
    for payload in (["not", "dict"], "text"):
        fetch, _ = _fetcher({"metadata": meta, "banff-slug": payload})
        with pytest.raises(store_mod.AvalancheError) as excinfo:
            store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch).forecast("banff")
        assert excinfo.value.reason == "bad_upstream_response"


def test_weather_handles_missing_hourly_and_short_series(tmp_path):
    store_mod = submodule("store")
    payload = {
        "latitude": 51.0,
        "longitude": -115.0,
        "elevation": 1400,
        "timezone": "America/Edmonton",
        "daily": {
            "time": ["2027-01-02", "2027-01-03", "2027-01-04"],
            "temperature_2m_max": ["-3.4", "-4.3"],  # shorter than dates
            "temperature_2m_min": [-13, -11, -15.5],
            "snowfall_sum": [None, 0, 0],
            "wind_speed_10m_max": [14, 10, 12],
        },
    }
    fetch, _ = _fetcher({"api.open-meteo.com": payload})
    result = store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch).weather(51.0, -115.0)
    assert result["daily"][0]["tmax_c"] == -3.4
    assert result["daily"][2]["tmax_c"] is None  # missing index -> null
    assert result["daily"][0]["snowfall_cm"] is None
    assert result["daily"][0]["freezing_level_max_m"] is None
    assert result["freezing_level_max_m"] is None
    assert result["freezing_level_by_day"] is None
    assert result["elevation_m"] == 1400

    # Hourly values all null -> no freezing-level maximum.
    payload2 = {
        "daily": {"time": ["2027-01-02"], "temperature_2m_max": [1], "temperature_2m_min": [0], "snowfall_sum": [0], "wind_speed_10m_max": [5]},
        "hourly": {"time": ["2027-01-02T00:00", "2027-01-02T01:00"], "freezing_level_height": [None, None]},
    }
    fetch2, _ = _fetcher({"api.open-meteo.com": payload2})
    result2 = store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch2).weather(51.0, -115.0)
    assert result2["freezing_level_max_m"] is None
    assert result2["daily"][0]["freezing_level_max_m"] is None


def test_weather_mismatched_hourly_lists_zip_safely(tmp_path):
    store_mod = submodule("store")
    payload = {
        "daily": {"time": ["2027-01-02"], "temperature_2m_max": [0], "temperature_2m_min": [0], "snowfall_sum": [0], "wind_speed_10m_max": [0]},
        "hourly": {"time": ["2027-01-02T00:00", "2027-01-02T01:00"], "freezing_level_height": [1200]},
    }
    fetch, _ = _fetcher({"api.open-meteo.com": payload})
    result = store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch).weather(51.0, -115.0)
    assert result["freezing_level_max_m"] == 1200
    assert result["daily"][0]["freezing_level_max_m"] == 1200

    payload2 = dict(payload)
    payload2["hourly"] = {"time": "not a list", "freezing_level_height": [1200]}
    fetch2, _ = _fetcher({"api.open-meteo.com": payload2})
    result2 = store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch2).weather(51.0, -115.0)
    assert result2["freezing_level_max_m"] is None

    payload3 = dict(payload)
    payload3["hourly"] = "not a dict"
    fetch3, _ = _fetcher({"api.open-meteo.com": payload3})
    result3 = store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch3).weather(51.0, -115.0)
    assert result3["freezing_level_max_m"] is None


def test_weather_rejects_bool_nan_and_incorrect_types(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({})
    store = store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch)
    for lat, lon in ((True, 0), (0, False), (float("nan"), 0), (0, float("inf")), (None, 0), ([], 0)):
        with pytest.raises(store_mod.AvalancheError) as excinfo:
            store.weather(lat, lon)
        assert excinfo.value.reason == "invalid_coordinates"


def test_status_clamps_timeout_setting(tmp_path):
    store_mod = submodule("store")
    low = store_mod.AvalancheStore(_services(tmp_path, request_timeout_seconds=0)).status()
    assert low["timeout_seconds"] == 1.0
    high = store_mod.AvalancheStore(_services(tmp_path, request_timeout_seconds=999)).status()
    assert high["timeout_seconds"] == 120.0
    bad = store_mod.AvalancheStore(_services(tmp_path, request_timeout_seconds="abc")).status()
    assert bad["timeout_seconds"] == 15.0


def test_tool_handlers_convert_unexpected_exceptions(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    services = _services(tmp_path)

    def boom(self):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.AvalancheStore, "status", boom)
    err = tools_mod.status(services)
    assert isinstance(err, ToolError)
    assert err.details["reason"] == "error"
    assert "RuntimeError" in err.message

    monkeypatch.setattr(store_mod.AvalancheStore, "regions", boom)
    err2 = tools_mod.regions(services, tools_mod.AvalancheRegionsParams())
    assert isinstance(err2, ToolError)
    assert err2.message.startswith("Avalanche Watch region lookup failed")

    monkeypatch.setattr(store_mod.AvalancheStore, "forecast", boom)
    err3 = tools_mod.forecast(services, tools_mod.AvalancheForecastParams(region="banff"))
    assert isinstance(err3, ToolError)
    assert err3.message.startswith("Avalanche Watch forecast lookup failed")

    monkeypatch.setattr(store_mod.AvalancheStore, "weather", boom)
    err4 = tools_mod.weather(services, tools_mod.AvalancheWeatherParams(lat=51.0, lon=-115.0))
    assert isinstance(err4, ToolError)
    assert err4.message.startswith("Avalanche Watch weather lookup failed")


class _FakeResponse:
    def __init__(self, payload=None, *, raw: bytes | None = None, headers=None, status=200):
        self._body = raw if raw is not None else _bytes(payload)
        self.status = status
        self.headers = headers or {}

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_cli_error_paths_and_weather_json_error(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "/forecasts/en/metadata" in url:
            return _FakeResponse([_meta("Banff", slug="banff-slug")])
        if "api.open-meteo.com" in url:
            return _FakeResponse({"daily": {"time": []}})
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        weather_err = host.run_command("avalanche weather", ["51.0", "-115.0", "--json"])
        assert weather_err.status == 1
        assert weather_err.text.startswith("✗")
        assert "Open-Meteo" in weather_err.text

        # Missing region argument is rejected by the CLI argument parser.
        with pytest.raises((SystemExit, Exception)):
            host.run_command("avalanche forecast", [])

        unknown_forecast = host.run_command("avalanche forecast", ["zzz"])
        assert unknown_forecast.status == 1
        assert "No forecast region" in unknown_forecast.text

        regions_text = host.run_command("avalanche regions")
        assert regions_text.status == 0
        assert "1 Avalanche Canada forecast region(s)" in regions_text.text
        assert "Banff" in regions_text.text
        assert "danger moderate (2 - Moderate)" in regions_text.text


def test_transport_gzip_failure_and_fetcher_exception(tmp_path):
    store_mod = submodule("store")
    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store_mod._decode_json("test", b"\x1f\x8bnot gzip")
    assert excinfo.value.reason == "bad_upstream_response"

    def broken(method, url, headers, data):
        raise RuntimeError("transport exploded")

    store = store_mod.AvalancheStore(_services(tmp_path), fetcher=broken)
    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store.regions()
    assert excinfo.value.reason == "network"
    assert "RuntimeError" in str(excinfo.value)

    _http_error = store_mod._http_error
    assert _http_error("x", 500).reason == "http"
    assert _http_error("x", 400).reason == "bad_request"
    assert _http_error("x", 404).reason == "not_found"
    assert _http_error("x", 429).reason == "rate_limited"
    assert _http_error("x", 401).reason == "auth_failed"
