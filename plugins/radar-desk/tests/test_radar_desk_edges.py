"""Radar Desk edge cases: normalizers, hosts/paths, clamps, empty frames, CLI errors."""
from __future__ import annotations

import json
import urllib.error

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from radar_desk_test_support import load_package, submodule

BASE = 1798903200


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="radar-desk",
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


def _maps(**extra):
    payload = {
        "version": "2.0",
        "generated": 1798910429,
        "host": "https://tilecache.rainviewer.com",
        "radar": {
            "past": [{"time": BASE, "path": "/v2/radar/p0"}],
            "nowcast": [],
        },
        "satellite": {"infrared": []},
    }
    payload.update(extra)
    return payload


def test_normalize_frame_tolerates_odd_inputs():
    store_mod = submodule("store")
    assert store_mod.normalize_frame(None, "past", store_mod.DEFAULT_HOST) is None
    assert store_mod.normalize_frame("x", "past", store_mod.DEFAULT_HOST) is None
    assert store_mod.normalize_frame({}, "past", store_mod.DEFAULT_HOST) is None
    assert store_mod.normalize_frame({"time": True, "path": "/v2/radar/a"}, "past", store_mod.DEFAULT_HOST) is None
    assert store_mod.normalize_frame({"time": -600, "path": "/v2/radar/a"}, "past", store_mod.DEFAULT_HOST) is None
    assert store_mod.normalize_frame({"time": BASE, "path": "no-slash"}, "past", store_mod.DEFAULT_HOST) is None
    assert store_mod.normalize_frame({"time": BASE, "path": "/v2/radar/a b"}, "past", store_mod.DEFAULT_HOST) is None
    assert store_mod.normalize_frame({"time": BASE, "path": "/v2/../a"}, "past", store_mod.DEFAULT_HOST) is None

    frame = store_mod.normalize_frame(
        {"time": str(BASE), "path": " /v2/radar/a "}, "nowcast", "https://tilecache.rainviewer.com"
    )
    assert frame == {
        "time_unix": BASE,
        "time_iso": "2027-01-02T15:20:00Z",
        "path": "/v2/radar/a",
        "kind": "nowcast",
        "tile_url_template": "https://tilecache.rainviewer.com/v2/radar/a/256/{z}/{x}/{y}/2/1_1.png",
    }
    # Integer-valued floats and numeric strings are accepted for time.
    assert store_mod.normalize_frame({"time": float(BASE), "path": "/v2/radar/a"}, "past", "https://tilecache.rainviewer.com")["time_unix"] == BASE


def test_safe_host_and_path_rules():
    store_mod = submodule("store")
    assert store_mod._safe_host("https://tilecache.rainviewer.com") == "https://tilecache.rainviewer.com"
    assert store_mod._safe_host("https://tilecache.rainviewer.com/") == "https://tilecache.rainviewer.com"
    assert store_mod._safe_host("https://rainviewer.com") == "https://rainviewer.com"
    assert store_mod._safe_host("https://TILECACHE.RainViewer.com") == "https://tilecache.rainviewer.com"
    assert store_mod._safe_host("http://tilecache.rainviewer.com") == store_mod.DEFAULT_HOST
    assert store_mod._safe_host("https://evil.example") == store_mod.DEFAULT_HOST
    assert store_mod._safe_host("https://evilrainviewer.com") == store_mod.DEFAULT_HOST
    assert store_mod._safe_host("https://tilecache.rainviewer.com.evil.example") == store_mod.DEFAULT_HOST
    assert store_mod._safe_host("https://tilecache.rainviewer.com/some/path") == store_mod.DEFAULT_HOST
    assert store_mod._safe_host("https://tilecache.rainviewer.com?x=1") == store_mod.DEFAULT_HOST
    assert store_mod._safe_host(None) == store_mod.DEFAULT_HOST
    assert store_mod._safe_host("not a url") == store_mod.DEFAULT_HOST

    assert store_mod._valid_path("/v2/radar/abc123") == "/v2/radar/abc123"
    for bad in (None, "", "v2/radar/a", "/v2/radar/a?x=1", "/v2/radar/a#frag", "/v2//radar", "/v2/../x", "/a b"):
        assert store_mod._valid_path(bad) is None


def test_slippy_tile_known_values_and_bounds():
    store_mod = submodule("store")
    assert store_mod.slippy_tile(40.7128, -74.006, 7) == (37, 48)
    assert store_mod.slippy_tile(0.0, 0.0, 1) == (1, 1)
    assert store_mod.slippy_tile(0.0, 0.0, 2) == (2, 2)
    assert store_mod.slippy_tile(51.5074, -0.1278, 7) == (63, 42)
    # lon=180 would be x=n; clamped to n-1. Poles clamp instead of raising.
    assert store_mod.slippy_tile(0.0, 180.0, 1) == (1, 1)
    assert store_mod.slippy_tile(0.0, -180.0, 1) == (0, 1)
    assert store_mod.slippy_tile(90.0, 0.0, 1) == (1, 0)
    assert store_mod.slippy_tile(-90.0, 0.0, 1) == (1, 1)
    for zoom in range(1, 11):
        x, y = store_mod.slippy_tile(40.0, -100.0, zoom)
        assert 0 <= x < (1 << zoom) and 0 <= y < (1 << zoom)


def test_frames_empty_and_sparse_payloads(tmp_path):
    store_mod = submodule("store")
    empty = {"radar": {"past": [], "nowcast": []}}
    fetch, _ = _fetcher({"weather-maps.json": empty})
    store = store_mod.RadarStore(_services(tmp_path), fetcher=fetch)
    result = store.frames()
    assert result["count"] == 0 and result["matched"] == 0
    assert result["latest"] is None
    assert result["generated"] is None and result["generated_iso"] is None
    assert result["version"] is None
    assert "no all radar frames" in result["note"]
    with pytest.raises(store_mod.RadarError) as excinfo:
        store.tile_url(0, 0)
    assert excinfo.value.reason == "not_found"

    # Past empty, nowcast populated: all/nowcast work, past-only fails.
    payload = _maps(radar={"past": [], "nowcast": [{"time": BASE, "path": "/v2/radar/n0"}]})
    fetch2, _ = _fetcher({"weather-maps.json": payload})
    store2 = store_mod.RadarStore(_services(tmp_path), fetcher=fetch2)
    assert store2.frames("all")["latest"]["path"] == "/v2/radar/n0"
    assert store2.tile_url(0, 0, kind="all")["frame"]["kind"] == "nowcast"
    with pytest.raises(store_mod.RadarError) as excinfo:
        store2.tile_url(0, 0, kind="past")
    assert excinfo.value.reason == "not_found"

    # Bad generated values are nulled; odd satellite shapes are tolerated.
    odd = {"generated": "soon", "satellite": "nope", "radar": {"past": [{"time": BASE, "path": "/v2/radar/p"}]}}
    fetch3, _ = _fetcher({"weather-maps.json": odd})
    result3 = store_mod.RadarStore(_services(tmp_path), fetcher=fetch3).frames()
    assert result3["generated"] is None
    assert result3["available"] == {"past": 1, "nowcast": 0, "satellite_infrared": 0}


def test_tile_url_accepts_numeric_strings_and_float_integers(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({"weather-maps.json": _maps()})
    store = store_mod.RadarStore(_services(tmp_path), fetcher=fetch)
    result = store.tile_url("40.7128", "-74.006", "7", "512", "2", 1, 0, "past")
    assert result["tile"] == {"x": 37, "y": 48, "z": 7}
    assert result["size"] == 512
    assert result["options"] == "1_0"
    assert "/512/7/37/48/2/1_0.png" in result["url"]
    assert store.tile_url(0, 0, zoom=7.0, size=256.0, color=2.0)["size"] == 256
    with pytest.raises(store_mod.RadarError) as excinfo:
        store.tile_url(0, 0, size=256.5)
    assert excinfo.value.reason == "invalid_size"


def test_status_clamps_timeout_and_handles_bad_settings(tmp_path):
    store_mod = submodule("store")
    low = store_mod.RadarStore(_services(tmp_path, request_timeout_seconds=0)).status()
    assert low["timeout_seconds"] == 1.0
    high = store_mod.RadarStore(_services(tmp_path, request_timeout_seconds=999)).status()
    assert high["timeout_seconds"] == 120.0
    bad = store_mod.RadarStore(_services(tmp_path, request_timeout_seconds="abc")).status()
    assert bad["timeout_seconds"] == 15.0
    default = store_mod.RadarStore(_services(tmp_path)).status()
    assert default["timeout_seconds"] == 15.0


def test_transport_fetcher_failures_and_http_error_mapping(tmp_path):
    store_mod = submodule("store")

    def broken(method, url, headers, data):
        raise RuntimeError("transport exploded")

    store = store_mod.RadarStore(_services(tmp_path), fetcher=broken)
    with pytest.raises(store_mod.RadarError) as excinfo:
        store.frames()
    assert excinfo.value.reason == "network"
    assert "RuntimeError" in str(excinfo.value)

    # A fetcher returning an explicit error status maps to the same reasons as urlopen.
    bad_status = store_mod.RadarStore(
        _services(tmp_path), fetcher=lambda *a: store_mod.HttpResult(429, {}, b"")
    )
    with pytest.raises(store_mod.RadarError) as excinfo:
        bad_status.frames()
    assert excinfo.value.reason == "rate_limited"

    assert store_mod._http_error("x", 500).reason == "http"
    assert store_mod._http_error("x", 400).reason == "bad_request"
    assert store_mod._http_error("x", 404).reason == "not_found"
    assert store_mod._http_error("x", 429).reason == "rate_limited"
    assert store_mod._http_error("x", 401).reason == "auth_failed"
    assert store_mod._http_error("x", 403).reason == "auth_failed"

    # Corrupt gzip payload -> bad_upstream_response.
    with pytest.raises(store_mod.RadarError) as excinfo:
        store_mod._decode_json("test", b"\x1f\x8bnot gzip")
    assert excinfo.value.reason == "bad_upstream_response"


def test_tool_handler_status_failure(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    services = _services(tmp_path)

    def boom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.RadarStore, "status", boom)
    err = tools_mod.status(services)
    assert isinstance(err, ToolError)
    assert err.details["reason"] == "error"
    assert "Radar Desk status failed" in err.message


class _FakeResponse:
    def __init__(self, payload=None, *, raw=None, headers=None, status=200):
        self._body = raw if raw is not None else _bytes(payload)
        self.status = status
        self.headers = headers or {}

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_cli_errors_and_empty_frames(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "weather-maps.json" in url:
            return _FakeResponse({"radar": {"past": [], "nowcast": []}})
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        frames = host.run_command("radar frames")
        assert frames.status == 0
        assert "0 radar frame(s)" in frames.text
        assert "no all radar frames" in frames.text

        tile = host.run_command("radar tile", ["0", "0"])
        assert tile.status == 1
        assert tile.text.startswith("✗")
        assert "no all radar frames" in tile.text

        # Out-of-range positional coordinates reach the store and fail cleanly.
        bad = host.run_command("radar tile", ["91", "0"])
        assert bad.status == 1 and bad.text.startswith("✗")
        assert "lat must be between" in bad.text

    # malformed JSON surfaces as a CLI error, not a traceback.
    monkeypatch.setattr(
        store_mod.urllib.request, "urlopen",
        lambda request, timeout=None: _FakeResponse("<html>nope</html>"),
    )
    host2 = _host(tmp_path)
    with host2:
        broken = host2.run_command("radar frames", ["--json"])
        assert broken.status == 1
        assert broken.text.startswith("✗")
        assert "not valid JSON" in broken.text
