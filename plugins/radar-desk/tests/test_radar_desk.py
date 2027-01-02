"""Radar Desk: RainViewer frames, tile URLs, transport and CLI (offline)."""
from __future__ import annotations

import gzip
import json
import math
import urllib.error

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from radar_desk_test_support import ROOT, load_package, submodule

USER_AGENT = "Eva Radar Desk/0.1 (contact@example.invalid)"
BASE = 1798903200


# -- helpers --------------------------------------------------------------------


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


def _as_result(value, store_mod):
    if isinstance(value, store_mod.HttpResult):
        return value
    if isinstance(value, tuple) and len(value) == 3:
        status, headers, payload = value
        return store_mod.HttpResult(status, headers, _bytes(payload))
    return store_mod.HttpResult(200, {}, _bytes(value))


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
                    return _as_result(value(method, url, headers, data), store_mod)
                return _as_result(value, store_mod)
        raise AssertionError(f"unexpected request: {method} {url}")

    return fetch, calls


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


def _patch_urlopen(monkeypatch, routes):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        captured.append(
            {
                "url": url,
                "method": request.get_method(),
                "headers": {k.lower(): v for k, v in request.header_items()},
                "timeout": timeout,
            }
        )
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                if callable(value):
                    return _FakeResponse(value(request))
                if isinstance(value, tuple) and len(value) == 3:
                    status, headers, payload = value
                    if status >= 400:
                        raise urllib.error.HTTPError(url, status, "error", headers, None)
                    return _FakeResponse(payload, headers=headers, status=status)
                return _FakeResponse(value)
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    return captured


def _past(n=13):
    return [{"time": BASE + index * 600, "path": f"/v2/radar/past{index}"} for index in range(n)]


def _maps(*, past=None, nowcast=None, host="https://tilecache.rainviewer.com",
          generated=1798910429, version="2.0", satellite=None):
    return {
        "version": version,
        "generated": generated,
        "host": host,
        "radar": {
            "past": _past() if past is None else past,
            "nowcast": [] if nowcast is None else nowcast,
        },
        "satellite": {"infrared": []} if satellite is None else satellite,
    }


# -- tests ----------------------------------------------------------------------


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["radar_frames", "radar_status", "radar_tile_url"]
    assert all(tool.toolset == "radar-desk" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: radar-desk" in text
    assert "label: Radar Desk" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "api.rainviewer.com/public/weather-maps.json" in text
    assert "tilecache.rainviewer.com" in text
    assert "2027-01-02" in text
    assert "third-party" in text.lower()
    assert "attribution" in text.lower()
    assert "not for aviation" in text.lower()
    assert "no telemetry" in text.lower()

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == ["radar", "radar frames", "radar status", "radar tile"]
    assert not any(name.startswith("radar-desk") for name in cli_names)


def test_status_is_offline_with_sources_and_caveats(tmp_path):
    store_mod = submodule("store")
    called = []

    def fetch(*args, **kwargs):
        called.append(args)
        raise AssertionError("status must not use the network")

    services = _services(tmp_path, request_timeout_seconds=8)
    result = store_mod.RadarStore(services, fetcher=fetch).status()
    assert called == []
    assert result["ok"] is True
    assert result["plugin"] == "radar-desk"
    assert result["version"] == "0.1.0"
    assert result["keyless"] is True
    assert result["timeout_seconds"] == 8.0
    rv = result["sources"]["rainviewer"]
    assert rv["metadata_url"] == "https://api.rainviewer.com/public/weather-maps.json"
    assert rv["host"] == "https://tilecache.rainviewer.com"
    assert rv["tile_url_format"] == "{host}{path}/{size}/{z}/{x}/{y}/{color}/{options}.png"
    assert "rainviewer.com" in rv["docs"]
    assert rv["auth"].startswith("none")
    assert "2027-01-02" in rv["verified"]
    assert result["limits"]["frames_limit_max"] == 30
    assert result["limits"]["frames_default_limit"] == 10
    assert result["limits"]["zoom_min"] == 1
    assert result["limits"]["zoom_max"] == 10
    assert result["limits"]["documented_max_zoom"] == 7
    assert result["limits"]["tile_sizes"] == [256, 512]
    assert result["limits"]["color_schemes"] == [1, 2, 3, 4, 5, 6, 7, 8]
    assert "Weather data by RainViewer" in result["attribution"]
    assert "rainviewer.com" in result["attribution"]
    assert any("third-party" in line.lower() for line in result["disclaimers"])
    assert any("aviation" in line.lower() for line in result["disclaimers"])
    assert any("official weather service warnings prevail" in line.lower() for line in result["disclaimers"])
    assert any("no sla" in caveat.lower() for caveat in result["caveats"])
    assert any("maximum zoom is 7" in caveat.lower() for caveat in result["caveats"])
    assert any("scheme 2" in caveat.lower() for caveat in result["caveats"])
    assert any("2027-01-02" in note for note in result["notes"])
    assert any("api.rainviewer.com" in note for note in result["notes"])
    assert "aviation" in result["safety"].lower()
    assert "official" in result["safety"].lower()


def test_frames_normalizes_past_limits_and_latest(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"weather-maps.json": _maps()})
    store = store_mod.RadarStore(_services(tmp_path), fetcher=fetch)

    result = store.frames()
    assert calls[0]["url"] == "https://api.rainviewer.com/public/weather-maps.json"
    assert calls[0]["method"] == "GET"
    assert result["ok"] is True
    assert result["kind"] == "all"
    assert result["limit"] == 10
    assert result["count"] == 10
    assert result["matched"] == 13
    assert result["available"] == {"past": 13, "nowcast": 0, "satellite_infrared": 0}
    assert result["version"] == "2.0"
    assert result["generated"] == 1798910429
    assert result["generated_iso"] == "2027-01-02T17:20:29Z"
    # Default limit keeps the 10 most recent frames, oldest to newest.
    times = [frame["time_unix"] for frame in result["frames"]]
    assert times == [BASE + index * 600 for index in range(3, 13)]
    assert times == sorted(times)
    last = result["frames"][-1]
    assert last == {
        "time_unix": 1798910400,
        "time_iso": "2027-01-02T17:20:00Z",
        "path": "/v2/radar/past12",
        "kind": "past",
        "tile_url_template": "https://tilecache.rainviewer.com/v2/radar/past12/256/{z}/{x}/{y}/2/1_1.png",
    }
    assert result["latest"] == last
    assert result["host"] == "https://tilecache.rainviewer.com"
    assert result["source"] == "RainViewer"
    assert result["url"] == "https://api.rainviewer.com/public/weather-maps.json"
    assert "Weather data by RainViewer" in result["attribution"]
    assert "most recent frames" in result["note"]

    # Explicit limit picks the newest N and accepts the maximum of 30.
    limited = store.frames("past", 3)
    assert limited["count"] == 3 and limited["matched"] == 13
    assert [f["time_unix"] for f in limited["frames"]] == [BASE + 10 * 600, BASE + 11 * 600, BASE + 12 * 600]

    wide = store.frames("all", 30)
    assert wide["count"] == 13 and wide["matched"] == 13
    assert wide["frames"][0]["time_unix"] == BASE

    # Nowcast is empty in the live-shaped payload: zero frames with a clear note.
    nowcast = store.frames("nowcast")
    assert nowcast["count"] == 0
    assert nowcast["matched"] == 0
    assert nowcast["frames"] == []
    assert nowcast["latest"] is None
    assert "no nowcast frames" in nowcast["note"]


def test_frames_kind_all_and_nowcast_with_populated_nowcast(tmp_path):
    store_mod = submodule("store")
    nowcast = [
        {"time": 1798911000, "path": "/v2/radar/n0"},
        {"time": 1798911600, "path": "/v2/radar/n1"},
    ]
    payload = _maps(past=_past(2), nowcast=nowcast)
    fetch, _ = _fetcher({"weather-maps.json": payload})
    store = store_mod.RadarStore(_services(tmp_path), fetcher=fetch)

    result = store.frames("all", 30)
    assert result["available"] == {"past": 2, "nowcast": 2, "satellite_infrared": 0}
    assert result["matched"] == 4
    assert [f["kind"] for f in result["frames"]] == ["past", "past", "nowcast", "nowcast"]
    assert result["latest"]["path"] == "/v2/radar/n1"
    assert result["latest"]["time_unix"] == 1798911600
    assert result["latest"]["time_iso"] == "2027-01-02T17:40:00Z"

    only_nowcast = store.frames("nowcast", 1)
    assert only_nowcast["count"] == 1 and only_nowcast["matched"] == 2
    assert only_nowcast["frames"][0]["path"] == "/v2/radar/n1"
    only_past = store.frames("past", 1)
    assert only_past["frames"][0]["path"] == "/v2/radar/past1"


def test_frames_validation_clamps_and_bad_payloads(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"weather-maps.json": _maps(past=_past(1))})
    store = store_mod.RadarStore(_services(tmp_path), fetcher=fetch)

    assert store.frames("all", 999)["limit"] == 30
    assert store.frames("all", 0)["limit"] == 1
    assert store.frames("all", -5)["limit"] == 1
    assert store.frames(None, None)["kind"] == "all"
    for bad_kind in ("latest", "", 5, ["past"]):
        with pytest.raises(store_mod.RadarError) as excinfo:
            store.frames(bad_kind)
        assert excinfo.value.reason == "invalid_kind"
    for bad_limit in ("abc", 2.5, True):
        with pytest.raises(store_mod.RadarError) as excinfo:
            store.frames("past", bad_limit)
        assert excinfo.value.reason == "invalid_limit"

    for payload in ({}, [], {"radar": []}, {"radar": "nope"}, "text"):
        fetch_bad, _ = _fetcher({"weather-maps.json": payload})
        with pytest.raises(store_mod.RadarError) as excinfo:
            store_mod.RadarStore(_services(tmp_path), fetcher=fetch_bad).frames()
        assert excinfo.value.reason == "bad_upstream_response"

    # Malformed frames are skipped; invalid hosts fall back; satellite is counted.
    odd = {
        "host": "http://evil.example",
        "generated": "1798910429",
        "radar": {
            "past": [
                {"time": BASE, "path": "/v2/radar/good"},
                {"time": True, "path": "/v2/radar/bool"},
                {"time": "abc", "path": "/v2/radar/str"},
                {"time": BASE, "path": "../../etc/passwd"},
                {"time": BASE, "path": "v2/radar/noslash"},
                {"time": BASE, "path": "/v2/radar/bad path"},
                "junk",
                None,
            ],
            "nowcast": "not-a-list",
        },
        "satellite": {"infrared": [{"time": BASE}, {"time": BASE}]},
    }
    fetch_odd, _ = _fetcher({"weather-maps.json": odd})
    result = store_mod.RadarStore(_services(tmp_path), fetcher=fetch_odd).frames()
    assert result["count"] == 1
    assert result["frames"][0]["path"] == "/v2/radar/good"
    assert result["frames"][0]["tile_url_template"].startswith("https://tilecache.rainviewer.com/")
    assert result["host"] == "https://tilecache.rainviewer.com"
    assert result["generated"] == 1798910429
    assert result["available"] == {"past": 1, "nowcast": 0, "satellite_infrared": 2}


def test_tile_url_slippy_calculation_options_and_warnings(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"weather-maps.json": _maps()})
    store = store_mod.RadarStore(_services(tmp_path), fetcher=fetch)

    result = store.tile_url(40.7128, -74.006)
    assert calls[0]["url"].endswith("weather-maps.json")
    assert result["ok"] is True
    assert result["requested"] == {
        "latitude": 40.7128,
        "longitude": -74.006,
        "zoom": 7,
        "size": 256,
        "color": 2,
        "smooth": True,
        "snow": True,
        "kind": "all",
    }
    assert result["tile"] == {"x": 37, "y": 48, "z": 7}
    assert result["frame"] == {
        "time_unix": 1798910400,
        "time_iso": "2027-01-02T17:20:00Z",
        "path": "/v2/radar/past12",
        "kind": "past",
    }
    assert result["timestamp"] == 1798910400
    assert result["options"] == "1_1"
    assert result["url"] == "https://tilecache.rainviewer.com/v2/radar/past12/256/7/37/48/2/1_1.png"
    assert result["tile_url_template"] == "https://tilecache.rainviewer.com/v2/radar/past12/256/{z}/{x}/{y}/2/1_1.png"
    assert "warning" not in result and "color_note" not in result
    assert "Weather data by RainViewer" in result["attribution"]
    assert "does not download" in result["note"]

    # Options: size 512, color 6, smooth/snow off, zoom 10 (warning + color note).
    custom = store.tile_url(40.7128, -74.006, 10, 512, 6, False, False, "past")
    assert custom["tile"]["z"] == 10
    assert custom["options"] == "0_0"
    assert custom["url"] == "https://tilecache.rainviewer.com/v2/radar/past12/512/10/301/385/6/0_0.png"
    assert "maximum zoom is 7" in custom["warning"]
    assert "scheme 2" in custom["color_note"]

    # Edge coordinates and clamps (poles/lon edges never crash or overflow).
    assert store.tile_url(0, 0, 1)["tile"] == {"x": 1, "y": 1, "z": 1}
    top_right = store.tile_url(90, 180, 1)
    assert top_right["tile"] == {"x": 1, "y": 0, "z": 1}
    assert "warning" not in top_right
    bottom_left = store.tile_url(-90, -180, 1)
    assert bottom_left["tile"] == {"x": 0, "y": 1, "z": 1}
    assert math.isfinite(bottom_left["requested"]["latitude"])

    # Newest frame across past + nowcast is picked; kind=nowcast picks nowcast.
    payload = _maps(past=_past(2), nowcast=[{"time": 1798911600, "path": "/v2/radar/n1"}])
    fetch2, _ = _fetcher({"weather-maps.json": payload})
    store2 = store_mod.RadarStore(_services(tmp_path), fetcher=fetch2)
    assert store2.tile_url(0, 0, 1, kind="all")["frame"]["path"] == "/v2/radar/n1"
    assert store2.tile_url(0, 0, 1, kind="nowcast")["frame"]["kind"] == "nowcast"
    assert store2.tile_url(0, 0, 1, kind="past")["frame"]["path"] == "/v2/radar/past1"


def test_tile_url_validation_errors_do_not_fetch(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({})
    store = store_mod.RadarStore(_services(tmp_path), fetcher=fetch)

    for lat, lon in ((91, 0), (-91, 0), (0, 181), (0, -181), ("abc", 0), (0, None),
                     (True, 0), (float("nan"), 0), (0, float("inf"))):
        with pytest.raises(store_mod.RadarError) as excinfo:
            store.tile_url(lat, lon)
        assert excinfo.value.reason == "invalid_coordinates"
    for zoom in (0, 11, -1, "x", 1.5, True):
        with pytest.raises(store_mod.RadarError) as excinfo:
            store.tile_url(0, 0, zoom=zoom)
        assert excinfo.value.reason == "invalid_zoom"
    for size in (128, 1024, "big", 256.5, True, 0):
        with pytest.raises(store_mod.RadarError) as excinfo:
            store.tile_url(0, 0, size=size)
        assert excinfo.value.reason == "invalid_size"
    for color in (0, 9, -1, "red", 2.5, True):
        with pytest.raises(store_mod.RadarError) as excinfo:
            store.tile_url(0, 0, color=color)
        assert excinfo.value.reason == "invalid_color"
    for bad in ("yes", 2, [], 1.0):
        with pytest.raises(store_mod.RadarError) as excinfo:
            store.tile_url(0, 0, smooth=bad)
        assert excinfo.value.reason == "invalid_option"
    with pytest.raises(store_mod.RadarError) as excinfo:
        store.tile_url(0, 0, kind="nope")
    assert excinfo.value.reason == "invalid_kind"
    assert calls == []

    # Nowcast requested while the array is empty -> not_found.
    fetch_empty, _ = _fetcher({"weather-maps.json": _maps()})
    with pytest.raises(store_mod.RadarError) as excinfo:
        store_mod.RadarStore(_services(tmp_path), fetcher=fetch_empty).tile_url(
            0, 0, kind="nowcast"
        )
    assert excinfo.value.reason == "not_found"
    assert "no nowcast radar frames" in str(excinfo.value)


def test_tool_handlers_return_toolerror_instead_of_raising(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    services = _services(tmp_path)

    _patch_urlopen(monkeypatch, {"weather-maps.json": _maps()})
    ok_status = tools_mod.status(services)
    assert isinstance(ok_status, dict) and ok_status["plugin"] == "radar-desk"
    ok_frames = tools_mod.frames(services, tools_mod.RadarFramesParams(kind="past", limit=2))
    assert isinstance(ok_frames, dict) and ok_frames["count"] == 2
    ok_tile = tools_mod.tile_url(services, tools_mod.RadarTileParams(lat=40.7128, lon=-74.006))
    assert isinstance(ok_tile, dict) and ok_tile["tile"] == {"x": 37, "y": 48, "z": 7}

    # No nowcast -> ToolError not_found.
    no_nowcast = tools_mod.frames(services, tools_mod.RadarFramesParams(kind="nowcast"))
    assert isinstance(no_nowcast, dict)
    missing_tile = tools_mod.tile_url(
        services, tools_mod.RadarTileParams(lat=0, lon=0, kind="nowcast")
    )
    assert isinstance(missing_tile, ToolError)
    assert missing_tile.details["reason"] == "not_found"

    # Constructed params bypassing pydantic still land on ToolError.
    bypass = tools_mod.RadarTileParams.model_construct(lat=999.0, lon=0.0)
    bad_coords = tools_mod.tile_url(services, bypass)
    assert isinstance(bad_coords, ToolError)
    assert bad_coords.details["reason"] == "invalid_coordinates"
    bad_zoom = tools_mod.tile_url(
        services, tools_mod.RadarTileParams.model_construct(lat=0.0, lon=0.0, zoom=42)
    )
    assert isinstance(bad_zoom, ToolError)
    assert bad_zoom.details["reason"] == "invalid_zoom"
    bad_kind = tools_mod.frames(
        services, tools_mod.RadarFramesParams.model_construct(kind="bogus")
    )
    assert isinstance(bad_kind, ToolError) and bad_kind.details["reason"] == "invalid_kind"

    # Network failure and malformed JSON through the default transport path.
    _patch_urlopen(monkeypatch, {"weather-maps.json": urllib.error.URLError("offline")})
    down = tools_mod.frames(services, tools_mod.RadarFramesParams(kind="past"))
    assert isinstance(down, ToolError)
    assert down.details["reason"] == "network"
    _patch_urlopen(monkeypatch, {"weather-maps.json": "<html>not json</html>"})
    malformed = tools_mod.tile_url(services, tools_mod.RadarTileParams(lat=0, lon=0))
    assert isinstance(malformed, ToolError)
    assert malformed.details["reason"] == "bad_upstream_response"

    # TestHost argument validation and tool call path.
    _patch_urlopen(monkeypatch, {"weather-maps.json": _maps()})
    host = _host(tmp_path)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("radar_tile_url", {"lat": 91, "lon": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("radar_tile_url", {"lat": 0, "lon": 0, "zoom": "seven"})
        with pytest.raises(ArgumentError):
            host.call_tool("radar_frames", {"kind": "past", "extra": 1})
        out = host.call_tool("radar_frames", {"kind": "past", "limit": 3})
        assert isinstance(out, dict) and out["count"] == 3
        out_tile = host.call_tool("radar_tile_url", {"lat": 40.7128, "lon": -74.006})
        assert isinstance(out_tile, dict) and out_tile["tile"]["x"] == 37

    # An unexpected exception is converted to a ToolError at the handler boundary.
    def boom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.RadarStore, "status", boom)
    monkeypatch.setattr(store_mod.RadarStore, "frames", boom)
    monkeypatch.setattr(store_mod.RadarStore, "tile_url", boom)
    err = tools_mod.status(services)
    assert isinstance(err, ToolError) and err.details["reason"] == "error"
    assert "RuntimeError" in err.message
    err2 = tools_mod.frames(services, tools_mod.RadarFramesParams())
    assert isinstance(err2, ToolError) and err2.message.startswith("Radar Desk frame lookup failed")
    err3 = tools_mod.tile_url(services, tools_mod.RadarTileParams(lat=0, lon=0))
    assert isinstance(err3, ToolError) and err3.message.startswith("Radar Desk tile lookup failed")


def test_cli_offline_surface(tmp_path, monkeypatch):
    store_mod = submodule("store")
    _patch_urlopen(monkeypatch, {"weather-maps.json": _maps()})
    host = _host(tmp_path)
    with host:
        root = host.run_command("radar")
        assert root.status == 0
        assert "eva radar tile LAT LON" in root.text
        assert "third-party" in root.text.lower()

        status_text = host.run_command("radar status")
        assert status_text.status == 0
        assert "Radar Desk 0.1.0" in status_text.text
        assert "api.rainviewer.com/public/weather-maps.json" in status_text.text
        assert "Weather data by RainViewer" in status_text.text
        assert "aviation" in status_text.text.lower()

        status_json = host.run_command("radar status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["plugin"] == "radar-desk"
        assert payload["keyless"] is True
        assert payload["timeout_seconds"] == 15.0

        frames_json = host.run_command("radar frames", ["--kind", "past", "--limit", "3", "--json"])
        assert frames_json.status == 0
        frames = json.loads(frames_json.text)
        assert frames["count"] == 3 and frames["matched"] == 13
        assert frames["frames"][-1]["path"] == "/v2/radar/past12"

        frames_text = host.run_command("radar frames", ["--kind", "nowcast"])
        assert frames_text.status == 0
        assert "0 radar frame(s)" in frames_text.text
        assert "no nowcast frames" in frames_text.text

        tile_json = host.run_command("radar tile", ["40.7128", "-74.006", "--json"])
        assert tile_json.status == 0
        tile = json.loads(tile_json.text)
        assert tile["tile"] == {"x": 37, "y": 48, "z": 7}
        assert tile["url"].endswith("/v2/radar/past12/256/7/37/48/2/1_1.png")

        tile_text = host.run_command(
            "radar tile",
            ["40.7128", "-74.006", "--zoom", "10", "--size", "512", "--color", "6",
             "--no-smooth", "--no-snow"],
        )
        assert tile_text.status == 0
        assert "/512/10/301/385/6/0_0.png" in tile_text.text
        assert "warning:" in tile_text.text
        assert "color:" in tile_text.text

        bad_zoom = host.run_command("radar tile", ["0", "0", "--zoom", "11"])
        assert bad_zoom.status == 1
        assert bad_zoom.text.startswith("✗")
        assert "zoom must be" in bad_zoom.text

        missing_frame = host.run_command("radar tile", ["0", "0", "--kind", "nowcast"])
        assert missing_frame.status == 1 and missing_frame.text.startswith("✗")
        assert "no nowcast radar frames" in missing_frame.text

        # Parser-level failures (missing positional) are rejected by argparse.
        with pytest.raises((SystemExit, Exception)):
            host.run_command("radar tile", [])


def test_transport_uses_https_timeout_user_agent_and_caps(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = _patch_urlopen(monkeypatch, {"weather-maps.json": _maps()})
    services = _services(tmp_path, request_timeout_seconds=11)
    store = store_mod.RadarStore(services)
    store.frames()

    call = captured[0]
    assert call["url"] == "https://api.rainviewer.com/public/weather-maps.json"
    assert call["url"].startswith("https://")
    assert call["method"] == "GET"
    assert call["timeout"] == 11.0
    assert call["headers"]["user-agent"] == USER_AGENT
    assert call["headers"]["accept"] == "application/json"

    # gzip-compressed JSON bodies are accepted.
    raw = gzip.compress(json.dumps(_maps()).encode("utf-8"))
    _patch_urlopen(monkeypatch, {"weather-maps.json": (200, {}, raw)})
    assert store.frames("past", 1)["count"] == 1

    # Size cap.
    _patch_urlopen(monkeypatch, {"oversize": (200, {}, b"x" * 64)})
    with pytest.raises(store_mod.RadarError) as excinfo:
        store._fetch("GET", "https://example.invalid/oversize", max_bytes=16, source="test")
    assert excinfo.value.reason == "too_large"

    for status, reason in ((404, "not_found"), (403, "auth_failed"), (429, "rate_limited"),
                           (400, "bad_request"), (500, "http")):
        _patch_urlopen(monkeypatch, {"err": (status, {}, {})})
        with pytest.raises(store_mod.RadarError) as excinfo:
            store._fetch("GET", "https://example.invalid/err", source="test")
        assert excinfo.value.reason == reason
        assert excinfo.value.status == status

    _patch_urlopen(monkeypatch, {"down": urllib.error.URLError("offline")})
    with pytest.raises(store_mod.RadarError) as excinfo:
        store._fetch("GET", "https://example.invalid/down", source="test")
    assert excinfo.value.reason == "network"

    _patch_urlopen(monkeypatch, {"badjson": "<html>nope</html>"})
    with pytest.raises(store_mod.RadarError) as excinfo:
        store._get_json("test", "https://example.invalid/badjson")
    assert excinfo.value.reason == "bad_upstream_response"
