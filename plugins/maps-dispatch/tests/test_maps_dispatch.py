"""Maps Dispatch tests: geocoding, routing, token handling and CLI (offline)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
import urllib.request

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from maps_dispatch_test_support import ROOT, load_package, submodule

GEOCODE_FEATURE = {
    "id": "place.152780",
    "type": "Feature",
    "place_type": ["place"],
    "relevance": 0.99,
    "text": "Toronto",
    "place_name": "Toronto, Ontario, Canada",
    "center": [-79.3832, 43.6532],
    "geometry": {"type": "Point", "coordinates": [-79.3832, 43.6532]},
    "properties": {"address": "City Hall"},
}


def _services(tmp_path, *, settings=None, secrets=None):
    base = {"mapbox_token": "pk.test-mapbox-token"}
    if settings is not None:
        base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base, secrets=secrets or {}).to_services()


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, method, url, *, headers=None, body=None, timeout=15, redact=()):
        self.calls.append(
            {"method": method, "url": url, "headers": dict(headers or {}),
             "body": body, "timeout": timeout, "redact": tuple(redact)}
        )
        for fragment, payload in self.routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url)
                return payload
        raise AssertionError(f"unexpected request: {method} {url}")


def _route_url_queries(url: str) -> tuple[str, dict[str, list[str]]]:
    parsed = urllib.parse.urlsplit(url)
    return parsed.path, urllib.parse.parse_qs(parsed.query)


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_declares_tools_and_manifest_version():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["maps_geocode", "maps_route", "maps_status"]
    for tool in module.plugin.tools:
        assert tool.toolset == "maps-dispatch"
        assert tool.summary and tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: maps-dispatch" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    block = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    declared = [line.strip()[2:].strip() for line in block.splitlines() if line.strip().startswith("- ")]
    assert sorted(declared) == names
    assert "mapbox_token:" in text and "MAPBOX_TOKEN" in text


def test_cli_commands_are_registered():
    module = load_package()
    cli_names = {
        ext.name for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {
        "maps-dispatch",
        "maps-dispatch status",
        "maps-dispatch geocode",
        "maps-dispatch route",
    } <= cli_names


# ── status / token ────────────────────────────────────────────────────────────


def test_status_and_token_sources(tmp_path, monkeypatch):
    store = submodule("store")
    empty = FakeServices(profile_home=tmp_path, settings={}).to_services()
    result = store.status(empty)
    assert result["ok"] is True and result["configured"] is False
    assert result["token_source"] is None

    monkeypatch.setenv("MAPBOX_TOKEN", "env-mapbox-secret")
    env_result = store.status(empty)
    assert env_result["token_source"] == "env:MAPBOX_TOKEN"
    assert "env-mapbox-secret" not in json.dumps(env_result)

    monkeypatch.delenv("MAPBOX_TOKEN")
    monkeypatch.setenv("MAPBOX_ACCESS_TOKEN", "alt-mapbox-secret")
    alt_result = store.status(empty)
    assert alt_result["token_source"] == "env:MAPBOX_ACCESS_TOKEN"

    monkeypatch.setenv("MAPBOX_TOKEN", "env-mapbox-secret")
    services = _services(tmp_path, settings={"mapbox_token": "setting-mapbox-secret"})
    setting_result = store.status(services)
    assert setting_result["token_source"] == "settings.mapbox_token"
    assert "setting-mapbox-secret" not in json.dumps(setting_result)

    monkeypatch.delenv("MAPBOX_TOKEN")
    monkeypatch.delenv("MAPBOX_ACCESS_TOKEN")
    secret_services = FakeServices(
        profile_home=tmp_path, settings={}, secrets={"MAPBOX_TOKEN": "secret-token-value"}
    ).to_services()
    secret_result = store.status(secret_services)
    assert secret_result["token_source"] == "secrets:MAPBOX_TOKEN"
    assert "secret-token-value" not in json.dumps(secret_result)


def test_missing_token_returns_tool_error(tmp_path, monkeypatch):
    tools = submodule("tools")
    for name in ("MAPBOX_TOKEN", "MAPBOX_ACCESS_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    services = FakeServices(profile_home=tmp_path, settings={}).to_services()
    result = tools.handle_geocode(services, tools.GeocodeParams(query="Toronto"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "missing_token"
    assert "mapbox_token" in result.message
    route_result = tools.handle_route(
        services, tools.RouteParams(origin="43.65,-79.38", destination="45.50,-73.56")
    )
    assert isinstance(route_result, ToolError)
    assert route_result.details["reason"] == "missing_token"


# ── geocode ───────────────────────────────────────────────────────────────────


def test_geocode_builds_mapbox_request_and_normalizes(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("geocoding/v5/mapbox.places", {
        "type": "FeatureCollection",
        "features": [GEOCODE_FEATURE],
        "attribution": "© Mapbox",
    })])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.geocode(_services(tmp_path), "Toronto, ON", 3)
    assert result["ok"] is True
    assert result["query"] == "Toronto, ON"
    assert result["count"] == 1
    place = result["places"][0]
    assert place == {
        "id": "place.152780",
        "name": "Toronto",
        "full_name": "Toronto, Ontario, Canada",
        "address": "City Hall",
        "lat": 43.6532,
        "lon": -79.3832,
        "place_type": ["place"],
        "relevance": 0.99,
    }
    assert result["provider"] == "Mapbox Geocoding"
    call = fake.calls[0]
    path, query = _route_url_queries(call["url"])
    assert call["method"] == "GET"
    assert path == "/geocoding/v5/mapbox.places/Toronto%2C%20ON.json"
    assert query == {"access_token": ["pk.test-mapbox-token"], "limit": ["3"]}
    assert call["redact"] == ("pk.test-mapbox-token",)
    assert call["timeout"] == 15


def test_geocode_empty_features_and_limit_validation(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(
        store, "fetch_json",
        FakeFetcher([("geocoding/v5/mapbox.places", {"features": []})]),
    )
    result = store.geocode(_services(tmp_path), "Nowhere", 5)
    assert result["count"] == 0 and result["places"] == []

    tools = submodule("tools")
    services = _services(tmp_path)
    for bad in (0, 11):
        error = tools.handle_geocode(services, tools.GeocodeParams(query="Toronto", limit=bad))
        assert isinstance(error, ToolError) and error.details["reason"] == "invalid_limit"
    with pytest.raises(store.MapsError) as info:
        store.geocode(services, "Toronto", True)
    assert info.value.reason == "invalid_limit"
    blank = tools.handle_geocode(services, tools.GeocodeParams(query="   "))
    assert isinstance(blank, ToolError) and blank.details["reason"] == "invalid_argument"


def test_geocode_skips_malformed_features(tmp_path, monkeypatch):
    store = submodule("store")
    fixture = {"features": [
        "not-a-dict",
        {"text": "No center", "place_name": "No center"},
        {"text": "Bad range", "center": [200, 10]},
        GEOCODE_FEATURE,
    ]}
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("geocoding/v5/mapbox.places", fixture)]))
    result = store.geocode(_services(tmp_path), "Toronto")
    assert result["count"] == 1
    assert result["places"][0]["name"] == "Toronto"


# ── route ─────────────────────────────────────────────────────────────────────


def test_route_with_coordinates(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("directions/v5/mapbox/driving", {
        "code": "Ok",
        "routes": [{"distance": 542000.4, "duration": 19800.0}],
        "waypoints": [],
    })])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.route(_services(tmp_path), "43.6532,-79.3832", "45.5017, -73.5673")
    assert result["ok"] is True
    assert result["profile"] == "driving"
    assert result["distance_km"] == 542.0
    assert result["duration_min"] == 330.0
    assert result["distance_m"] == 542000.4
    assert result["duration_s"] == 19800.0
    assert result["geometry"] is None
    assert result["origin"] == {
        "input": "43.6532,-79.3832",
        "name": "43.6532,-79.3832",
        "lat": 43.6532,
        "lon": -79.3832,
        "resolved": "coordinates",
    }
    assert result["destination"]["lat"] == 45.5017
    assert result["destination"]["lon"] == -73.5673
    assert result["destination"]["resolved"] == "coordinates"
    assert len(fake.calls) == 1
    path, query = _route_url_queries(fake.calls[0]["url"])
    assert path == "/directions/v5/mapbox/driving/-79.3832,43.6532;-73.5673,45.5017"
    assert query == {
        "access_token": ["pk.test-mapbox-token"],
        "geometries": ["geojson"],
        "overview": ["false"],
    }
    assert fake.calls[0]["redact"] == ("pk.test-mapbox-token",)


def test_route_geocodes_place_names(tmp_path, monkeypatch):
    store = submodule("store")
    geocode_reply = {"features": [GEOCODE_FEATURE]}
    direction_reply = {"code": "Ok", "routes": [{"distance": 5000, "duration": 600}]}
    calls = {"geocode": 0}

    def handler(url):
        if "directions" in url:
            return direction_reply
        calls["geocode"] += 1
        return geocode_reply

    monkeypatch.setattr(
        store, "fetch_json",
        FakeFetcher([("directions/v5/mapbox/driving", handler),
                     ("geocoding/v5/mapbox.places", handler)]),
    )
    result = store.route(_services(tmp_path), "Toronto City Hall", "Toronto")
    assert result["origin"]["resolved"] == "geocoded"
    assert result["origin"]["name"] == "Toronto, Ontario, Canada"
    assert result["origin"]["place_id"] == "place.152780"
    assert result["origin"]["place_type"] == ["place"]
    assert result["destination"]["resolved"] == "geocoded"
    assert result["distance_km"] == 5.0
    assert result["duration_min"] == 10.0
    assert calls["geocode"] == 2


def test_route_place_not_found_reports_which_endpoint(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    routes = [
        ("geocoding/v5/mapbox.places/Nowhere%2C%20XX.json", {"features": []}),
        ("geocoding/v5/mapbox.places/", {"features": [GEOCODE_FEATURE]}),
    ]
    monkeypatch.setattr(
        store, "fetch_json",
        FakeFetcher(routes),
    )
    services = _services(tmp_path)
    result = tools.handle_route(
        services,
        tools.RouteParams(origin="Toronto", destination="Nowhere, XX"),
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "place_not_found"
    assert "destination" in result.message


def test_route_coordinate_and_provider_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    bad_range = tools.handle_route(
        services, tools.RouteParams(origin="95,10", destination="45.5,-73.5")
    )
    assert isinstance(bad_range, ToolError)
    assert bad_range.details["reason"] == "invalid_coordinates"

    blank = tools.handle_route(
        services, tools.RouteParams(origin="", destination="45.5,-73.5")
    )
    assert isinstance(blank, ToolError) and blank.details["reason"] == "invalid_argument"

    monkeypatch.setattr(
        store, "fetch_json",
        FakeFetcher([("directions/v5/mapbox/driving", {
            "code": "NoRoute", "message": "No route found", "routes": []
        })]),
    )
    no_route = tools.handle_route(
        services, tools.RouteParams(origin="43.65,-79.38", destination="45.50,-73.56")
    )
    assert isinstance(no_route, ToolError)
    assert no_route.details["reason"] == "no_route"

    monkeypatch.setattr(
        store, "fetch_json",
        FakeFetcher([("directions/v5/mapbox/driving", {
            "code": "Ok", "routes": [{"distance": "x", "duration": 10}]
        })]),
    )
    bad_shape = tools.handle_route(
        services, tools.RouteParams(origin="43.65,-79.38", destination="45.50,-73.56")
    )
    assert isinstance(bad_shape, ToolError)
    assert bad_shape.details["reason"] == "invalid_response"

    monkeypatch.setattr(
        store, "fetch_json",
        FakeFetcher([("directions/v5/mapbox/driving", store.MapsError(
            "Mapbox request failed (HTTP 401): Not Authorized - Invalid Token",
            reason="auth", status=401))]),
    )
    auth = tools.handle_route(
        services, tools.RouteParams(origin="43.65,-79.38", destination="45.50,-73.56")
    )
    assert isinstance(auth, ToolError)
    assert auth.details == {"reason": "auth", "status": 401}


# ── fetch_json, tools and CLI ─────────────────────────────────────────────────


class _FakeUrlResponse:
    def __init__(self, body: bytes):
        self._buffer = io.BytesIO(body)

    def read(self, size=-1):
        return self._buffer.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_fetch_json_https_guard_and_redaction(monkeypatch):
    store = submodule("store")
    with pytest.raises(store.MapsError) as info:
        store.fetch_json("GET", "http://api.mapbox.com/geocoding/v5/mapbox.places/x.json")
    assert info.value.reason == "invalid_url"

    def fake_urlopen(request, timeout=0):
        body = json.dumps({"message": "bad token secret-token-123"}).encode()
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, io.BytesIO(body))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store.MapsError) as info:
        store.fetch_json(
            "GET", "https://api.mapbox.com/geocoding/v5/mapbox.places/x.json",
            redact=("secret-token-123",),
        )
    assert info.value.reason == "auth"
    assert info.value.status == 401
    assert "secret-token-123" not in str(info.value)
    assert "[REDACTED]" in str(info.value)


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fake = FakeFetcher([
        ("directions/v5/mapbox/driving", {"code": "Ok", "routes": [{"distance": 12000, "duration": 900}]}),
        ("geocoding/v5/mapbox.places", {"features": [GEOCODE_FEATURE]}),
    ])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = FakeServices(
        profile_home=tmp_path, settings={"mapbox_token": "pk.test-mapbox-token"}
    )
    with TestHost(module.plugin, services=services, plugin_id="maps-dispatch") as host:
        status = host.call_tool("maps_status", {})
        assert status["configured"] is True
        geocoded = host.call_tool("maps_geocode", {"query": "Toronto", "limit": 1})
        assert geocoded["places"][0]["lat"] == 43.6532
        routed = host.call_tool(
            "maps_route", {"origin": "Toronto", "destination": "43.65,-79.38"}
        )
        assert routed["distance_km"] == 12.0
        with pytest.raises(ArgumentError):
            host.call_tool("maps_geocode", {})
        with pytest.raises(ArgumentError):
            host.call_tool("maps_geocode", {"query": "Toronto", "limit": "three"})


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([
        ("directions/v5/mapbox/driving", {"code": "Ok", "routes": [{"distance": 12345.6, "duration": 890.1}]}),
        ("geocoding/v5/mapbox.places", {"features": [GEOCODE_FEATURE]}),
    ]))
    services = FakeServices(
        profile_home=tmp_path, settings={"mapbox_token": "pk.test-mapbox-token"}
    )
    with TestHost(module.plugin, services=services, plugin_id="maps-dispatch") as host:
        root = host.run_command("maps-dispatch", {})
        assert root.status == 0 and "Usage:" in root.text
        status_result = host.run_command("maps-dispatch status", {"json": True})
        assert status_result.status == 0
        assert json.loads(status_result.text)["configured"] is True
        geocoded = host.run_command("maps-dispatch geocode", {"query": "Toronto", "json": True})
        assert geocoded.status == 0
        assert json.loads(geocoded.text)["count"] == 1
        geocode_text = host.run_command("maps-dispatch geocode", {"query": "Toronto"})
        assert "Toronto, Ontario, Canada" in geocode_text.text
        routed = host.run_command(
            "maps-dispatch route",
            {"origin": "43.65,-79.38", "destination": "45.50,-73.56", "json": True},
        )
        assert routed.status == 0
        assert json.loads(routed.text)["distance_km"] == 12.35
        route_text = host.run_command(
            "maps-dispatch route",
            {"origin": "43.65,-79.38", "destination": "45.50,-73.56"},
        )
        assert "km" in route_text.text and "min" in route_text.text
        failed = host.run_command("maps-dispatch geocode", {"query": "   "})
        assert failed.status == 1 and failed.text.startswith("✗")
        bad_limit = host.run_command("maps-dispatch geocode", {"query": "Toronto", "limit": 99})
        assert bad_limit.status == 1
