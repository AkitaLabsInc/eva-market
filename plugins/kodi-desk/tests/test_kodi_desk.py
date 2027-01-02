"""Kodi Desk: manifest, guard, registry, JSON-RPC, tools and CLI (offline)."""
from __future__ import annotations

import ast
import base64
import json
import urllib.error

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from kodi_desk_test_support import ROOT, load_package, submodule

KODI = {"id": "living-room", "name": "Living Room Kodi", "host": "192.168.1.70", "port": 8080}
BEDROOM = {"id": "bedroom", "name": "Bedroom Kodi", "host": "192.168.1.71"}
AUTH = {
    "id": "den",
    "name": "Den Kodi",
    "host": "192.168.1.72",
    "username": "mediauser",
    "password": "s3cr3t-pass",
}

_UNSET = object()


class FakeResponse:
    def __init__(self, payload=_UNSET, *, status: int = 200, raw=None) -> None:
        if raw is not None:
            self._body = raw if isinstance(raw, (bytes, bytearray)) else str(raw).encode("utf-8")
        elif payload is _UNSET:
            self._body = b""
        else:
            self._body = json.dumps(payload).encode("utf-8")
        self.status = status
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            return self._body
        return self._body[:size]

    def close(self) -> None:
        self.closed = True


class FakeFetcher:
    """Offline stand-in for urllib: routes by (method, URL substring)."""

    def __init__(self) -> None:
        self.routes: list[tuple[str, str, object]] = []
        self.calls: list[dict] = []

    def on(self, method: str, needle: str, value: object) -> "FakeFetcher":
        self.routes.append((method.upper(), needle, value))
        return self

    def __call__(self, request, timeout: float):
        method = request.get_method()
        url = request.full_url
        body = request.data.decode("utf-8") if request.data else ""
        self.calls.append({
            "method": method,
            "url": url,
            "data": request.data,
            "body": body,
            "json": json.loads(body) if body else None,
            "timeout": timeout,
            "headers": {key.lower(): value for key, value in request.header_items()},
        })
        for route_method, needle, value in self.routes:
            if route_method == method and needle in url:
                if isinstance(value, BaseException):
                    raise value
                if isinstance(value, FakeResponse):
                    return value
                if callable(value):
                    result = value(request)
                    if isinstance(result, FakeResponse) or hasattr(result, "read"):
                        return result
                    return FakeResponse(result)
                return FakeResponse(value)
        raise AssertionError(f"unexpected request: {method} {url}")


class _SimRpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def sample_library() -> dict[str, list[dict]]:
    return {
        "movies": [
            {"movieid": 1, "label": "Dune", "title": "Dune", "year": 2021, "rating": 8.0},
            {"movieid": 2, "label": "Dune: Part Two", "title": "Dune: Part Two", "year": 2024,
             "rating": 8.5},
            {"movieid": 3, "label": "Arrival", "title": "Arrival", "year": 2016, "rating": 7.9},
        ],
        "episodes": [
            {"episodeid": 10, "tvshowid": 100, "title": "Pilot", "showtitle": "Severance",
             "season": 1, "episode": 1, "rating": 8.4},
            {"episodeid": 11, "tvshowid": 100, "title": "Half Loop", "showtitle": "Severance",
             "season": 1, "episode": 2, "rating": 8.7},
            {"episodeid": 12, "tvshowid": 101, "title": "The Beginning", "showtitle": "Lost",
             "season": 1, "episode": 1, "rating": 8.9},
        ],
        "songs": [
            {"songid": 20, "title": "Time", "artist": ["Pink Floyd"],
             "album": "The Dark Side of the Moon", "year": 1973, "rating": 9.5},
            {"songid": 21, "title": "Wish You Were Here", "artist": ["Pink Floyd"],
             "album": "Wish You Were Here", "year": 1975},
            {"songid": 22, "title": "Blue in Green", "artist": ["Miles Davis"],
             "album": "Kind of Blue", "year": 1959, "rating": 9.0},
        ],
        "albums": [
            {"albumid": 30, "title": "Kind of Blue", "artist": ["Miles Davis"], "year": 1959,
             "rating": 9.0},
            {"albumid": 31, "title": "The Dark Side of the Moon", "artist": ["Pink Floyd"],
             "year": 1973, "rating": 9.2},
            {"albumid": 32, "title": "Wish You Were Here", "artist": ["Pink Floyd"],
             "year": 1975},
        ],
    }


def interleave_library() -> dict[str, list[dict]]:
    def movie(i: int) -> dict:
        return {"movieid": i, "title": f"X movie {i}"}

    def episode(i: int) -> dict:
        return {"episodeid": 100 + i, "title": f"X episode {i}", "showtitle": "X show",
                "season": 1, "episode": i}

    def song(i: int) -> dict:
        return {"songid": 200 + i, "title": f"X song {i}", "artist": ["X artist"],
                "album": "X album"}

    def album(i: int) -> dict:
        return {"albumid": 300 + i, "title": f"X album {i}", "artist": ["X artist"]}

    return {
        "movies": [movie(1), movie(2)],
        "episodes": [episode(1), episode(2)],
        "songs": [song(1), song(2)],
        "albums": [album(1), album(2)],
    }


def player_entry(playerid: int = 1, player_type: str = "video", speed: int = 1, **item) -> dict:
    base_item = {
        "title": "Dune",
        "label": "Dune",
        "showtitle": None,
        "artist": [],
        "album": None,
        "duration": 9300,
        "thumbnail": "image://https%3a//example.invalid/dune.jpg/",
        "file": "/storage/movies/Dune.mkv",
    }
    base_item.update(item)
    return {"playerid": playerid, "type": player_type, "speed": speed, "item": base_item}


class KodiSim:
    """Stateful fake Kodi JSON-RPC HTTP server."""

    def __init__(
        self,
        *,
        volume: int = 55,
        muted: bool = False,
        players: list[dict] | None = None,
        library: dict[str, list[dict]] | None = None,
    ) -> None:
        self.volume = volume
        self.muted = muted
        self.players = list(players or [])
        self.library = library if library is not None else sample_library()
        self.calls: list[dict] = []
        self.raw_overrides: dict[str, object] = {}
        self.error_overrides: dict[str, dict] = {}
        self.break_after_action = False
        self.broken = False

    def mutating(self) -> bool:
        return self.break_after_action

    def _after_action(self) -> None:
        if self.break_after_action:
            self.broken = True

    def __call__(self, request):
        payload = json.loads(request.data.decode("utf-8"))
        method = payload.get("method")
        params = payload.get("params") or {}
        request_id = payload.get("id")
        self.calls.append({"method": method, "params": params, "id": request_id, "payload": payload})
        if self.broken:
            raise urllib.error.URLError("simulated outage")
        if method in self.error_overrides:
            return {"jsonrpc": "2.0", "id": request_id, "error": self.error_overrides[method]}
        if method in self.raw_overrides:
            return {"jsonrpc": "2.0", "id": request_id, "result": self.raw_overrides[method]}
        try:
            result = self._handle(method, params)
        except _SimRpcError as exc:
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": exc.code, "message": exc.message},
            }
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _handle(self, method: str, params: dict):
        if method == "JSONRPC.Ping":
            return "pong"
        if method == "Application.GetProperties":
            wanted = params.get("properties") or []
            out: dict = {}
            if "volume" in wanted:
                out["volume"] = self.volume
            if "muted" in wanted:
                out["muted"] = self.muted
            if "name" in wanted:
                out["name"] = "Kodi"
            if "version" in wanted:
                out["version"] = {"major": 21, "minor": 2, "revision": "abc123", "tag": "stable"}
            return out
        if method == "Application.SetVolume":
            value = params.get("volume")
            if not isinstance(value, int) or isinstance(value, bool):
                raise _SimRpcError(-32602, "Invalid params.")
            self.volume = value
            self._after_action()
            return self.volume
        if method == "Application.SetMute":
            mute = params.get("mute")
            if mute == "toggle":
                self.muted = not self.muted
            elif isinstance(mute, bool):
                self.muted = mute
            else:
                raise _SimRpcError(-32602, "Invalid params.")
            self._after_action()
            return self.muted
        if method == "Player.GetActivePlayers":
            return [
                {"playerid": p["playerid"], "type": p["type"], "playertype": "internal"}
                for p in self.players
            ]
        if method == "Player.GetItem":
            pid = params.get("playerid")
            for p in self.players:
                if p["playerid"] == pid:
                    return {"item": p["item"]}
            raise _SimRpcError(-32602, "Invalid params.")
        if method == "Player.PlayPause":
            p = self._player(params.get("playerid"))
            play = params.get("play", "toggle")
            if play == "toggle":
                p["speed"] = 0 if p["speed"] > 0 else 1
            elif play is True:
                p["speed"] = 1
            elif play is False:
                p["speed"] = 0
            else:
                raise _SimRpcError(-32602, "Invalid params.")
            self._after_action()
            return p["speed"]
        if method == "Player.Stop":
            self._player(params.get("playerid"))
            self.players = []
            self._after_action()
            return "OK"
        if method == "Player.GoTo":
            self._player(params.get("playerid"))
            if params.get("to") not in ("next", "previous"):
                raise _SimRpcError(-32602, "Invalid params.")
            self._after_action()
            return "OK"
        if method == "Player.Open":
            self._open(params.get("item") or {})
            self._after_action()
            return "OK"
        if method in ("VideoLibrary.GetMovies", "VideoLibrary.GetTVShows",
                      "VideoLibrary.GetEpisodes", "AudioLibrary.GetSongs",
                      "AudioLibrary.GetAlbums"):
            return self._library(method, params)
        raise _SimRpcError(-32601, "Method not found.")

    def _player(self, playerid) -> dict:
        for p in self.players:
            if p["playerid"] == playerid:
                return p
        raise _SimRpcError(-32602, "Invalid params.")

    def _open(self, item: dict) -> None:
        if not isinstance(item, dict) or len(item) != 1:
            raise _SimRpcError(-32602, "Invalid params.")
        key, target = next(iter(item.items()))
        if key == "movieid":
            found = next((m for m in self.library["movies"] if m["movieid"] == target), None)
            if found is None:
                raise _SimRpcError(-32602, "Invalid params.")
            self.players = [player_entry(1, "video", 1, title=found["title"],
                                         label=found["title"])]
        elif key == "episodeid":
            found = next((e for e in self.library["episodes"] if e["episodeid"] == target), None)
            if found is None:
                raise _SimRpcError(-32602, "Invalid params.")
            self.players = [player_entry(1, "video", 1, title=found["title"],
                                         label=found["title"],
                                         showtitle=found.get("showtitle"))]
        elif key == "songid":
            found = next((s for s in self.library["songs"] if s["songid"] == target), None)
            if found is None:
                raise _SimRpcError(-32602, "Invalid params.")
            self.players = [player_entry(0, "audio", 1, title=found["title"],
                                         label=found["title"], artist=found.get("artist", []),
                                         album=found.get("album"))]
        elif key == "albumid":
            found = next((a for a in self.library["albums"] if a["albumid"] == target), None)
            if found is None:
                raise _SimRpcError(-32602, "Invalid params.")
            self.players = [player_entry(0, "audio", 1, title=found["title"],
                                         label=found["title"], artist=found.get("artist", []),
                                         album=found["title"])]
        else:
            raise _SimRpcError(-32602, "Invalid params.")

    _FIELD_MAP = {
        "VideoLibrary.GetMovies": ({"title": "title"}, "movies"),
        "VideoLibrary.GetTVShows": ({"title": "title"}, "tvshows"),
        "VideoLibrary.GetEpisodes": ({"tvshow": "showtitle", "title": "title"}, "episodes"),
        "AudioLibrary.GetSongs": ({"title": "title", "artist": "artist", "album": "album"},
                                  "songs"),
        "AudioLibrary.GetAlbums": ({"album": "title", "artist": "artist", "title": "title"},
                                   "albums"),
    }

    def _library(self, method: str, params: dict) -> dict:
        field_map, key = self._FIELD_MAP[method]
        items = self.library.get(key, [])
        rule = params.get("filter")
        if rule is not None:
            items = [item for item in items if self._match(rule, item, field_map)]
        limits = params.get("limits") or {}
        start = int(limits.get("start", 0) or 0)
        raw_end = limits.get("end", -1)
        end = -1 if raw_end is None else int(raw_end)
        total = len(items)
        if end <= 0 or end > total:
            end = total
        start = min(max(0, start), end)
        page = items[start:end]
        out: dict = {"limits": {"start": start, "end": end, "total": total}}
        if page:
            out[key] = page
        return out

    def _match(self, rule: dict, item: dict, field_map: dict[str, str]) -> bool:
        if "or" in rule:
            return any(self._match(child, item, field_map) for child in rule["or"])
        if "and" in rule:
            return all(self._match(child, item, field_map) for child in rule["and"])
        field = rule.get("field")
        operator = rule.get("operator")
        value = rule.get("value")
        if operator != "contains":
            raise AssertionError(f"unexpected filter operator: {operator}")
        raw = item.get(field_map.get(field, field))
        values = raw if isinstance(raw, list) else [raw]
        needle = str(value).casefold()
        return any(needle in str(entry).casefold() for entry in values if entry is not None)


def _http_error(code: int, url: str = "http://192.168.1.70:8080/jsonrpc"):
    return urllib.error.HTTPError(url, code, "error", {}, None)


def _services(tmp_path, devices=None, **settings):
    base = {"devices": json.dumps(devices if devices is not None else [KODI, BEDROOM])}
    base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base).to_services()


def _fake_services(tmp_path, devices=None, **settings):
    base = {"devices": json.dumps(devices if devices is not None else [KODI, BEDROOM])}
    base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base)


def _store(tmp_path, fetcher, devices=None, **settings):
    store_mod = submodule("store")
    return store_mod.KodiStore(
        _services(tmp_path, devices=devices, **settings), fetcher=fetcher
    )


def _sim_store(tmp_path, sim, devices=None, **settings):
    fetcher = FakeFetcher().on("POST", "/jsonrpc", sim)
    return _store(tmp_path, fetcher, devices=devices, **settings), fetcher


def _patch_transport(monkeypatch, fetcher):
    store_mod = submodule("store")

    def fake_default_fetch(request, timeout):
        return fetcher(request, timeout)

    monkeypatch.setattr(store_mod, "_default_fetch", fake_default_fetch)
    return fetcher


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


def _ctx(services):
    return CliContext(plugin_id="kodi-desk", services=services)


# ── manifest and declarations ────────────────────────────────────────────────


def test_manifest_tools_and_cli_registration():
    module = load_package()
    tools = {tool.name: tool for tool in module.plugin.tools}
    assert sorted(tools) == sorted([
        "kodi_status", "kodi_devices", "kodi_now_playing", "kodi_control",
        "kodi_search", "kodi_play",
    ])
    assert module.TOOLSET == "kodi-desk"
    for tool in tools.values():
        assert tool.toolset == "kodi-desk"
        assert tool.description.strip()
        assert tool.summary
        assert tool.emoji

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in tools:
        assert f"  - {name}" in text
    for expected in (
        "name: kodi-desk",
        "label: Kodi Desk",
        "kind: standalone",
        "version: 0.1.0",
        "author: Akita Labs",
        "license: MIT",
        "manifest_version: 2",
        'requires_hermes: ">=1.1.0"',
        "provides_hooks: []",
        "provides_middleware: []",
        "  devices:",
        "  request_timeout_seconds:",
        "tags:",
    ):
        assert expected in text

    cli_names = {
        extension.name
        for extension in module.plugin.extensions
        if type(extension).__name__ == "CliCommand"
    }
    assert {
        "kodi", "kodi status", "kodi devices", "kodi now-playing", "kodi control",
        "kodi search", "kodi play",
    } <= cli_names


def test_tool_arguments_never_include_host_url_or_path():
    tools_mod = submodule("tools")
    assert set(tools_mod.DevicesParams.model_fields) == {"probe"}
    assert set(tools_mod.DeviceParams.model_fields) == {"device_id"}
    assert set(tools_mod.ControlParams.model_fields) == {"device_id", "action", "volume"}
    assert set(tools_mod.SearchParams.model_fields) == {"device_id", "query", "library", "limit"}
    assert set(tools_mod.PlayParams.model_fields) == {
        "device_id", "media_type", "item_id", "query",
    }


def test_production_modules_import_stdlib_only():
    allowed = {
        "__future__", "base64", "dataclasses", "errno", "ipaddress", "json", "math", "re",
        "socket", "typing", "urllib", "hermes_sdk", "pydantic",
    }
    for name in ("__init__.py", "store.py", "tools.py", "cli.py"):
        tree = ast.parse((ROOT / name).read_text(encoding="utf-8"))
        roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                roots.add(node.module.split(".")[0])
        assert roots <= allowed, f"{name}: {sorted(roots - allowed)}"


# ── host guard ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("10.0.0.1", "10.0.0.1"),
        ("10.255.255.255", "10.255.255.255"),
        ("172.16.0.1", "172.16.0.1"),
        ("172.31.255.255", "172.31.255.255"),
        ("192.168.0.1", "192.168.0.1"),
        ("192.168.1.70", "192.168.1.70"),
        ("127.0.0.1", "127.0.0.1"),
        ("127.255.255.254", "127.255.255.254"),
        ("169.254.1.1", "169.254.1.1"),
        ("localhost", "localhost"),
        ("foo.localhost", "foo.localhost"),
        ("kodi.local", "kodi.local"),
        ("Living-Room.LOCAL.", "living-room.local"),
        ("  192.168.1.70  ", "192.168.1.70"),
    ],
)
def test_validate_host_accepts_private_and_local(raw, expected):
    store_mod = submodule("store")
    assert store_mod.validate_host(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "8.8.8.8",
        "1.1.1.1",
        "172.15.0.1",
        "172.32.0.1",
        "192.169.0.1",
        "11.0.0.1",
        "100.64.0.1",
        "169.253.0.1",
        "169.255.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "255.255.255.255",
        "::1",
        "fe80::1",
        "2001:db8::1",
        "192.168.1.70:8080",
        "http://192.168.1.70",
        "https://192.168.1.70:8080",
        "192.168.1.70/jsonrpc",
        "192.168.1.70?x=1",
        "user@192.168.1.70",
        "192.168.1.70#frag",
        "kodi.local.evil.com",
        "evil.com",
        "3232235836",
        "0xC0A80146",
        "192.168.01.70",
        ".local",
        "local",
        "a..local",
        "-kodi.local",
        "kodi-.local",
        "kodi_local.local",
        "kodi local",
        "",
        "   ",
        None,
        8080,
        "a" * 254 + ".local",
    ],
)
def test_validate_host_rejects_public_ipv6_and_url_shapes(raw):
    store_mod = submodule("store")
    with pytest.raises(store_mod.KodiError) as excinfo:
        store_mod.validate_host(raw)
    assert excinfo.value.reason == "unsafe_host"


# ── registry and settings ────────────────────────────────────────────────────


def test_registry_parsing_defaults_errors_and_duplicates():
    store_mod = submodule("store")
    registry = store_mod.parse_registry(json.dumps([
        KODI,
        BEDROOM,
        {"id": "den", "host": "192.168.1.72"},
        {"id": "bad-host", "host": "8.8.8.8"},
        {"id": "living-room", "host": "192.168.1.70"},
        {"id": "bad-port", "host": "192.168.1.73", "port": 70000},
        {"id": "bad-name", "host": "192.168.1.74", "name": 7},
        {"id": "bad-user", "host": "192.168.1.75", "username": 5},
        {"id": "bad-pass", "host": "192.168.1.76", "password": 5},
        "not-an-object",
    ]))
    assert registry.config_error is None
    assert [device.id for device in registry.devices] == ["living-room", "bedroom", "den"]
    assert registry.devices[0].port == 8080
    assert registry.devices[1].port is None and registry.devices[1].name == "Bedroom Kodi"
    assert registry.devices[2].name == "den"
    assert registry.devices[0].has_credentials is False
    assert len(registry.errors) == 7


def test_registry_credentials_defaults_and_repr():
    store_mod = submodule("store")
    registry = store_mod.parse_registry(json.dumps([AUTH]))
    device = registry.devices[0]
    assert device.username == "mediauser"
    assert device.password == "s3cr3t-pass"
    assert device.has_credentials is True
    assert "s3cr3t-pass" not in repr(device)
    assert "mediauser" not in repr(device)

    no_creds = store_mod.parse_registry(json.dumps([
        {"id": "x", "host": "192.168.1.70", "username": "", "password": ""}
    ])).devices[0]
    assert no_creds.has_credentials is False


def test_registry_config_error_states():
    store_mod = submodule("store")
    assert "not valid JSON" in (store_mod.parse_registry("{bad").config_error or "")
    assert "JSON array" in (store_mod.parse_registry('{"id":"x"}').config_error or "")
    too_many = [{"id": f"k{i}", "host": "192.168.1.70"} for i in range(store_mod.MAX_DEVICES + 1)]
    assert "at most" in (store_mod.parse_registry(json.dumps(too_many)).config_error or "")
    assert store_mod.parse_registry("").devices == []
    assert store_mod.parse_registry(None).devices == []
    assert store_mod.parse_registry("[]").errors == []

    registry = store_mod.parse_registry([
        {"id": "a", "host": "192.168.1.70", "port": "8081", "name": "  Living   Room  "},
        {"id": "b", "host": "192.168.1.71", "name": "x" * 200},
    ])
    assert registry.devices[0].port == 8081 and registry.devices[0].name == "Living Room"
    assert len(registry.devices[1].name) == 80


def test_config_error_surfaces_in_status_but_blocks_device_ops(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    services.settings.set("devices", "{bad")
    store = store_mod.KodiStore(services)
    status = store.status()
    assert status["ok"] is True
    assert "not valid JSON" in status["config_error"]
    assert status["device_count"] == 0

    with pytest.raises(store_mod.KodiError) as excinfo:
        store.devices()
    assert excinfo.value.reason == "config"
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.now_playing("living-room")
    assert excinfo.value.reason == "config"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({}, 10),
        ({"request_timeout_seconds": 1}, 1),
        ({"request_timeout_seconds": 30}, 30),
        ({"request_timeout_seconds": 0}, 1),
        ({"request_timeout_seconds": -4}, 1),
        ({"request_timeout_seconds": 99}, 30),
        ({"request_timeout_seconds": "7"}, 7),
        ({"request_timeout_seconds": "abc"}, 10),
        ({"request_timeout_seconds": None}, 10),
        ({"request_timeout_seconds": True}, 10),
        ({"request_timeout_seconds": 7.6}, 8),
    ],
)
def test_timeout_setting_is_clamped(tmp_path, raw, expected):
    store = _store(tmp_path, FakeFetcher(), **raw)
    assert store.status()["settings"]["request_timeout_seconds"] == expected


def test_status_contains_policy_and_no_hosts(tmp_path):
    store = _store(tmp_path, FakeFetcher())
    status = store.status()
    assert status["plugin"] == "kodi-desk"
    assert status["device_count"] == 2
    assert status["device_ids"] == ["living-room", "bedroom"]
    assert status["devices"] == [
        {"device_id": "living-room", "name": "Living Room Kodi"},
        {"device_id": "bedroom", "name": "Bedroom Kodi"},
    ]
    policy = status["policy"]
    assert policy["registry_only"] is True
    assert policy["hosts_from_tools"] is False
    assert policy["redirects"] == "refused"
    assert policy["response_cap_bytes"] == 512 * 1024
    assert "10.0.0.0/8" in policy["allowed_networks"]
    assert ".local" in policy["allowed_hostnames"]
    kodi = status["kodi"]
    assert kodi["default_port"] == 8080
    assert kodi["jsonrpc_path"] == "/jsonrpc"
    assert "Allow remote control via HTTP" in kodi["http_control"]
    assert "Player.GoTo" in kodi["playback_note"]
    assert "set_volume" in kodi["control_actions"]
    assert "tvshows" in kodi["search_libraries"]
    assert "192.168.1.70" not in json.dumps(status)


# ── devices and probe ────────────────────────────────────────────────────────


def test_devices_listing_shape_and_credentials(tmp_path):
    store = _store(tmp_path, FakeFetcher(), devices=[KODI, AUTH])
    result = store.devices()
    assert result["ok"] is True and result["count"] == 2
    first, second = result["devices"]
    assert first == {
        "device_id": "living-room",
        "name": "Living Room Kodi",
        "host": "192.168.1.70",
        "port": 8080,
        "url": "http://192.168.1.70:8080/jsonrpc",
        "has_credentials": False,
    }
    assert second["has_credentials"] is True
    assert "s3cr3t-pass" not in json.dumps(result)
    assert "mediauser" not in json.dumps(result)


def test_devices_probe_pings_each_and_isolates_errors(tmp_path):
    sim = KodiSim()
    fetcher = FakeFetcher()
    fetcher.on("POST", "192.168.1.70:8080/jsonrpc", sim)
    fetcher.on("POST", "192.168.1.71:8080/jsonrpc", _http_error(500))
    store = _store(tmp_path, fetcher)
    result = store.devices(probe=True)
    assert result["count"] == 2
    assert result["devices"][0]["probe"] == {
        "device_id": "living-room",
        "name": "Living Room Kodi",
        "reachable": True,
        "pong": "pong",
    }
    assert result["devices"][1]["probe"]["reachable"] is False
    assert "HTTP 500" in result["devices"][1]["probe"]["error"]
    assert sim.calls[0]["method"] == "JSONRPC.Ping"
    assert "params" not in sim.calls[0]["payload"]


def test_basic_auth_header_is_sent_but_never_echoed(tmp_path):
    sim = KodiSim()
    store, fetcher = _sim_store(tmp_path, sim, devices=[AUTH])
    result = store.now_playing("den")
    assert result["ok"] is True
    expected = base64.b64encode(b"mediauser:s3cr3t-pass").decode("ascii")
    assert fetcher.calls[0]["headers"]["authorization"] == f"Basic {expected}"
    assert "authorization" not in json.dumps(result)

    # A rejected request must not leak the credential either.
    bad = FakeFetcher().on("POST", "/jsonrpc", _http_error(401))
    failing = _store(tmp_path, bad, devices=[AUTH])
    store_mod = submodule("store")
    with pytest.raises(store_mod.KodiError) as excinfo:
        failing.now_playing("den")
    message = str(excinfo.value)
    assert excinfo.value.reason == "auth"
    assert "s3cr3t-pass" not in message and "mediauser" not in message
    assert expected not in message


# ── JSON-RPC transport and request shape ─────────────────────────────────────


def test_jsonrpc_request_shape_and_headers(tmp_path):
    sim = KodiSim()
    store, fetcher = _sim_store(tmp_path, sim)
    result = store.now_playing("living-room")
    assert result["active"] is False
    assert len(fetcher.calls) == 2  # GetApplicationProperties + GetActivePlayers

    first = fetcher.calls[0]
    assert first["method"] == "POST"
    assert first["url"] == "http://192.168.1.70:8080/jsonrpc"
    assert first["timeout"] == 10.0
    assert first["json"] == {
        "jsonrpc": "2.0",
        "method": "Application.GetProperties",
        "id": 1,
        "params": {"properties": ["volume", "muted", "name", "version"]},
    }
    assert first["headers"]["content-type"] == "application/json"
    assert first["headers"]["accept"] == "application/json"
    assert first["headers"]["user-agent"].startswith("EvaKodiDesk/")
    assert "authorization" not in first["headers"]

    second = fetcher.calls[1]
    assert second["json"] == {
        "jsonrpc": "2.0", "method": "Player.GetActivePlayers", "id": 2,
    }


def test_custom_port_is_used_in_endpoint(tmp_path):
    device = {"id": "study", "host": "192.168.1.80", "port": 18080}
    sim = KodiSim()
    fetcher = FakeFetcher().on("POST", "192.168.1.80:18080/jsonrpc", sim)
    store = _store(tmp_path, fetcher, devices=[device])
    store.devices(probe=True)
    assert fetcher.calls[0]["url"] == "http://192.168.1.80:18080/jsonrpc"


def test_ping_probe_isolates_unexpected_pong(tmp_path):
    sim = KodiSim()
    sim.raw_overrides["JSONRPC.Ping"] = "nope"
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.devices(probe=True)
    probe = result["devices"][0]["probe"]
    assert probe["reachable"] is False
    assert "unexpected" in probe["error"]


def test_ping_unexpected_result_is_protocol_error(tmp_path):
    sim = KodiSim()
    sim.raw_overrides["JSONRPC.Ping"] = "nope"
    store, _fetcher = _sim_store(tmp_path, sim)
    store_mod = submodule("store")
    with pytest.raises(store_mod.KodiError) as excinfo:
        store._ping(store._device("living-room"))
    assert excinfo.value.reason == "protocol"


# ── now playing ──────────────────────────────────────────────────────────────


def test_now_playing_normalization(tmp_path):
    sim = KodiSim(
        volume=55,
        muted=True,
        players=[player_entry(1, "video", 1, title="Dune", showtitle=None, duration=9300)],
    )
    store, fetcher = _sim_store(tmp_path, sim)
    result = store.now_playing("living-room")
    assert result == {
        "ok": True,
        "device_id": "living-room",
        "name": "Living Room Kodi",
        "volume": 55,
        "muted": True,
        "kodi_name": "Kodi",
        "kodi_version": "21.2",
        "active": True,
        "player_count": 1,
        "players": [
            {
                "playerid": 1,
                "type": "video",
                "item": {
                    "title": "Dune",
                    "showtitle": None,
                    "artist": [],
                    "album": None,
                    "duration": 9300,
                    "thumbnail": "image://https%3a//example.invalid/dune.jpg/",
                    "file": "/storage/movies/Dune.mkv",
                },
            }
        ],
        "skipped": 0,
    }
    methods = [call["method"] for call in sim.calls]
    assert methods == ["Application.GetProperties", "Player.GetActivePlayers", "Player.GetItem"]
    assert sim.calls[2]["params"]["properties"] == [
        "title", "showtitle", "artist", "album", "duration", "thumbnail", "file",
    ]


def test_now_playing_idle(tmp_path):
    sim = KodiSim(volume=30, muted=False)
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.now_playing("living-room")
    assert result["active"] is False
    assert result["player_count"] == 0
    assert result["players"] == []
    assert result["volume"] == 30 and result["muted"] is False


def test_now_playing_multiple_players_and_skips_malformed(tmp_path):
    sim = KodiSim(
        players=[
            player_entry(1, "video", 1, title="Dune"),
            player_entry(0, "audio", 1, title="Time", artist=["Pink Floyd"],
                         album="The Dark Side of the Moon"),
        ]
    )
    sim.raw_overrides["Player.GetActivePlayers"] = [
        {"playerid": 1, "type": "video"},
        {"playerid": 0, "type": "audio"},
        {"playerid": "x", "type": "audio"},
        "junk",
    ]
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.now_playing("living-room")
    assert result["player_count"] == 2
    assert result["skipped"] == 2
    assert result["players"][1]["item"]["artist"] == ["Pink Floyd"]


def test_now_playing_artist_string_and_list_shapes(tmp_path):
    sim = KodiSim(players=[player_entry(0, "audio", 1, title="Time", artist="Pink Floyd")])
    store, _fetcher = _sim_store(tmp_path, sim)
    assert store.now_playing("living-room")["players"][0]["item"]["artist"] == ["Pink Floyd"]

    sim2 = KodiSim(players=[player_entry(0, "audio", 1, title="Time",
                                         artist=["Pink Floyd", "Roger Waters"])])
    store2, _fetcher2 = _sim_store(tmp_path, sim2)
    assert store2.now_playing("living-room")["players"][0]["item"]["artist"] == [
        "Pink Floyd", "Roger Waters",
    ]


# ── control ──────────────────────────────────────────────────────────────────


def test_control_play_pause_toggle(tmp_path):
    sim = KodiSim(players=[player_entry(1, "video", 1)])
    store, _fetcher = _sim_store(tmp_path, sim)

    paused = store.control("living-room", "pause")
    assert paused["ok"] is True
    assert paused["action"] == "pause"
    assert paused["requested"] == {"playerid": 1, "play": False}
    assert paused["result"] == 0 and paused["playing"] is False
    assert paused["state"]["active"] is True
    assert paused["state"]["players"][0]["item"]["title"] == "Dune"

    played = store.control("living-room", "play")
    assert played["requested"] == {"playerid": 1, "play": True}
    assert played["result"] == 1 and played["playing"] is True

    toggled = store.control("living-room", "toggle")
    assert toggled["requested"] == {"playerid": 1, "play": "toggle"}
    assert toggled["result"] == 0 and toggled["playing"] is False

    play_pause_calls = [c for c in sim.calls if c["method"] == "Player.PlayPause"]
    assert [c["params"] for c in play_pause_calls] == [
        {"playerid": 1, "play": False},
        {"playerid": 1, "play": True},
        {"playerid": 1, "play": "toggle"},
    ]


def test_control_stop_next_previous(tmp_path):
    sim = KodiSim(players=[player_entry(1, "video", 1)])
    store, _fetcher = _sim_store(tmp_path, sim)

    stopped = store.control("living-room", "stop")
    assert stopped["requested"] == {"playerid": 1}
    assert stopped["result"] == "OK"
    assert stopped["state"]["active"] is False
    assert stop_call(store, sim, "Player.Stop")["params"] == {"playerid": 1}

    sim2 = KodiSim(players=[player_entry(2, "audio", 1)])
    store2, _fetcher2 = _sim_store(tmp_path, sim2)
    nxt = store2.control("living-room", "next")
    prev = store2.control("living-room", "previous")
    assert nxt["requested"] == {"playerid": 2, "to": "next"}
    assert prev["requested"] == {"playerid": 2, "to": "previous"}
    assert [c["params"] for c in sim2.calls if c["method"] == "Player.GoTo"] == [
        {"playerid": 2, "to": "next"},
        {"playerid": 2, "to": "previous"},
    ]
    assert nxt["result"] == "OK" and prev["result"] == "OK"


def stop_call(_store, sim, method):
    return [call for call in sim.calls if call["method"] == method][-1]


def test_control_volume_step_clamp_mute_and_set(tmp_path):
    sim = KodiSim(volume=55, muted=False)
    store, _fetcher = _sim_store(tmp_path, sim)

    up = store.control("living-room", "volume_up")
    assert up["requested"] == {"volume": 60}
    assert up["result"] == 60
    assert up["state"]["volume"] == 60

    down = store.control("living-room", "volume_down")
    assert down["requested"] == {"volume": 55}
    assert down["result"] == 55

    exact = store.control("living-room", "set_volume", 30)
    assert exact["requested"] == {"volume": 30}
    assert exact["result"] == 30 and exact["state"]["volume"] == 30

    muted = store.control("living-room", "mute")
    assert muted["requested"] == {"mute": "toggle"}
    assert muted["result"] is True and muted["state"]["muted"] is True
    unmuted = store.control("living-room", "mute")
    assert unmuted["result"] is False and unmuted["state"]["muted"] is False

    set_calls = [c["params"] for c in sim.calls if c["method"] == "Application.SetVolume"]
    assert set_calls == [{"volume": 60}, {"volume": 55}, {"volume": 30}]


@pytest.mark.parametrize(
    ("start", "action", "expected"),
    [(98, "volume_up", 100), (100, "volume_up", 100), (2, "volume_down", 0),
     (0, "volume_down", 0), (50, "volume_down", 45)],
)
def test_control_volume_boundaries(tmp_path, start, action, expected):
    sim = KodiSim(volume=start)
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.control("living-room", action)
    assert result["requested"] == {"volume": expected}
    assert result["result"] == expected
    assert sim.volume == expected


def test_control_prefers_video_then_audio_then_picture(tmp_path):
    sim = KodiSim(players=[
        player_entry(2, "picture", 1, title="Slideshow"),
        player_entry(0, "audio", 1, title="Time"),
        player_entry(1, "video", 1, title="Dune"),
    ])
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.control("living-room", "pause")
    assert result["requested"]["playerid"] == 1

    sim2 = KodiSim(players=[
        player_entry(2, "picture", 1, title="Slideshow"),
        player_entry(0, "audio", 1, title="Time"),
    ])
    store2, _fetcher2 = _sim_store(tmp_path, sim2)
    assert store2.control("living-room", "pause")["requested"]["playerid"] == 0

    sim3 = KodiSim(players=[player_entry(7, "custom", 1)])
    store3, _fetcher3 = _sim_store(tmp_path, sim3)
    assert store3.control("living-room", "pause")["requested"]["playerid"] == 7


@pytest.mark.parametrize("action", ["play", "pause", "toggle", "stop", "next", "previous"])
def test_control_requires_active_player_for_playback_actions(tmp_path, action):
    sim = KodiSim()
    store, fetcher = _sim_store(tmp_path, sim)
    store_mod = submodule("store")
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.control("living-room", action)
    assert excinfo.value.reason == "no_player"
    assert [c["json"]["method"] for c in fetcher.calls] == ["Player.GetActivePlayers"]


def test_control_volume_actions_work_without_active_player(tmp_path):
    sim = KodiSim(volume=50)
    store, _fetcher = _sim_store(tmp_path, sim)
    assert store.control("living-room", "set_volume", 10)["result"] == 10
    assert store.control("living-room", "mute")["result"] is True


def test_control_set_volume_validation(tmp_path):
    store, fetcher = _sim_store(tmp_path, KodiSim())
    store_mod = submodule("store")
    for bad in (None, -1, 101, True, "50", 50.0):
        with pytest.raises(store_mod.KodiError) as excinfo:
            store.control("living-room", "set_volume", bad)
        assert excinfo.value.reason == "invalid_args"
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.control("living-room", "play", 50)
    assert excinfo.value.reason == "invalid_args"
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.control("living-room", "rewind")
    assert excinfo.value.reason == "invalid_action"
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.control("living-room", "   ")
    assert excinfo.value.reason == "invalid_args"
    assert fetcher.calls == []


def test_control_reread_failure_returns_warning(tmp_path):
    sim = KodiSim(volume=50, players=[player_entry(1, "video", 1)])
    sim.break_after_action = True
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.control("living-room", "set_volume", 35)
    assert result["ok"] is True
    assert result["result"] == 35
    assert result["state"] is None
    assert "could not reach Kodi" in result["warning"]


@pytest.mark.parametrize(
    ("method", "raw", "reason"),
    [
        ("Player.PlayPause", "fast", "protocol"),
        ("Player.Stop", "NO", "protocol"),
        ("Player.GoTo", "NO", "protocol"),
        ("Application.SetVolume", "loud", "protocol"),
        ("Application.SetMute", 1, "protocol"),
    ],
)
def test_control_unexpected_results_are_protocol_errors(tmp_path, method, raw, reason):
    action = {
        "Player.PlayPause": "play",
        "Player.Stop": "stop",
        "Player.GoTo": "next",
        "Application.SetVolume": "set_volume",
        "Application.SetMute": "mute",
    }[method]
    sim = KodiSim(players=[player_entry(1, "video", 1)])
    sim.raw_overrides[method] = raw
    store, _fetcher = _sim_store(tmp_path, sim)
    store_mod = submodule("store")
    kwargs = {"volume": 20} if action == "set_volume" else {}
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.control("living-room", action, kwargs.get("volume"))
    assert excinfo.value.reason == reason


def test_control_action_normalization(tmp_path):
    sim = KodiSim(players=[player_entry(1, "video", 1)])
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.control("living-room", " VOLUME-UP ")
    assert result["action"] == "volume_up"


# ── search ───────────────────────────────────────────────────────────────────


def test_search_movies_filter_and_normalization(tmp_path):
    sim = KodiSim()
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.search("living-room", "dune", library="movies", limit=5)
    assert result["ok"] is True
    assert result["query"] == "dune" and result["library"] == "movies"
    assert result["limit"] == 5
    assert result["count"] == 2 and result["total"] == 2 and result["skipped"] == 0
    assert result["results"] == [
        {"media": "movie", "title": "Dune", "year": 2021, "rating": 8.0, "kodi_id": 1},
        {"media": "movie", "title": "Dune: Part Two", "year": 2024, "rating": 8.5, "kodi_id": 2},
    ]
    assert len(sim.calls) == 1
    call = sim.calls[0]
    assert call["method"] == "VideoLibrary.GetMovies"
    assert call["params"] == {
        "properties": ["title", "year", "rating"],
        "limits": {"start": 0, "end": 5},
        "filter": {"field": "title", "operator": "contains", "value": "dune"},
    }


def test_search_tvshows_returns_episodes(tmp_path):
    sim = KodiSim()
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.search("living-room", "severance", library="tvshows", limit=10)
    assert result["count"] == 2 and result["total"] == 2
    assert result["results"] == [
        {"media": "episode", "title": "Pilot", "showtitle": "Severance", "season": 1,
         "episode": 1, "rating": 8.4, "kodi_id": 10},
        {"media": "episode", "title": "Half Loop", "showtitle": "Severance", "season": 1,
         "episode": 2, "rating": 8.7, "kodi_id": 11},
    ]
    call = sim.calls[0]
    assert call["method"] == "VideoLibrary.GetEpisodes"
    assert call["params"]["filter"] == {
        "or": [
            {"field": "tvshow", "operator": "contains", "value": "severance"},
            {"field": "title", "operator": "contains", "value": "severance"},
        ]
    }
    assert call["params"]["properties"] == [
        "title", "showtitle", "season", "episode", "rating",
    ]
    assert call["params"]["limits"] == {"start": 0, "end": 10}

    # Episode title search also matches via the same OR filter.
    by_title = store.search("living-room", "pilot", library="tvshows")
    assert by_title["results"] == [
        {"media": "episode", "title": "Pilot", "showtitle": "Severance", "season": 1,
         "episode": 1, "rating": 8.4, "kodi_id": 10},
    ]


def test_search_music_merges_songs_and_albums(tmp_path):
    sim = KodiSim()
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.search("living-room", "kind of blue", library="music", limit=10)
    assert [c["method"] for c in sim.calls] == ["AudioLibrary.GetSongs", "AudioLibrary.GetAlbums"]
    assert sim.calls[0]["params"]["filter"] == {
        "or": [
            {"field": "title", "operator": "contains", "value": "kind of blue"},
            {"field": "artist", "operator": "contains", "value": "kind of blue"},
            {"field": "album", "operator": "contains", "value": "kind of blue"},
        ]
    }
    assert sim.calls[1]["params"]["filter"] == {
        "or": [
            {"field": "album", "operator": "contains", "value": "kind of blue"},
            {"field": "artist", "operator": "contains", "value": "kind of blue"},
        ]
    }
    assert result["count"] == 2 and result["total"] == 2
    assert result["results"] == [
        {"media": "song", "title": "Blue in Green", "artist": "Miles Davis",
         "album": "Kind of Blue", "year": 1959, "rating": 9.0, "kodi_id": 22},
        {"media": "album", "title": "Kind of Blue", "artist": "Miles Davis",
         "year": 1959, "rating": 9.0, "kodi_id": 30},
    ]


def test_search_all_interleaves_and_honours_limit(tmp_path):
    sim = KodiSim(library=interleave_library())
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.search("living-room", "x", library="all", limit=5)
    assert [c["method"] for c in sim.calls] == [
        "VideoLibrary.GetMovies", "VideoLibrary.GetEpisodes",
        "AudioLibrary.GetSongs", "AudioLibrary.GetAlbums",
    ]
    assert result["count"] == 5 and result["total"] == 8
    assert [row["kodi_id"] for row in result["results"]] == [1, 101, 201, 301, 2]
    assert [row["media"] for row in result["results"]] == [
        "movie", "episode", "song", "album", "movie",
    ]


def test_search_all_is_default_library(tmp_path):
    sim = KodiSim(library=interleave_library())
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.search("living-room", "x")
    assert result["library"] == "all"
    assert result["count"] == 8
    assert [c["method"] for c in sim.calls] == [
        "VideoLibrary.GetMovies", "VideoLibrary.GetEpisodes",
        "AudioLibrary.GetSongs", "AudioLibrary.GetAlbums",
    ]


def test_search_limit_clamped_and_query_validation(tmp_path):
    sim = KodiSim(library=interleave_library())
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.search("living-room", "x", library="movies", limit=99)
    assert result["limit"] == 25
    assert sim.calls[0]["params"]["limits"] == {"start": 0, "end": 25}
    assert result["count"] == 2

    store_mod = submodule("store")
    for bad in (0, -3, True, "5", 2.5):
        with pytest.raises(store_mod.KodiError) as excinfo:
            store.search("living-room", "x", limit=bad)
        assert excinfo.value.reason == "invalid_args"

    for bad in ("", "   ", 5, "q" * 201):
        with pytest.raises(store_mod.KodiError) as excinfo:
            store.search("living-room", bad)
        assert excinfo.value.reason == "invalid_args"

    with pytest.raises(store_mod.KodiError) as excinfo:
        store.search("living-room", "x", library="films")
    assert excinfo.value.reason == "invalid_args"


def test_search_library_and_case_normalization(tmp_path):
    sim = KodiSim(library=interleave_library())
    store, _fetcher = _sim_store(tmp_path, sim)
    assert store.search("living-room", "x", library=" Movies ")["library"] == "movies"
    assert store.search("living-room", "x", library="")["library"] == "all"
    store_mod = submodule("store")
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.search("living-room", "x", library=7)
    assert excinfo.value.reason == "invalid_args"


def test_search_missing_result_array_is_empty(tmp_path):
    sim = KodiSim()
    sim.raw_overrides["VideoLibrary.GetMovies"] = {"limits": {"start": 0, "end": 0, "total": 0}}
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.search("living-room", "zzz", library="movies")
    assert result["count"] == 0 and result["total"] == 0
    assert result["results"] == []


def test_search_malformed_entries_are_skipped(tmp_path):
    sim = KodiSim()
    sim.raw_overrides["VideoLibrary.GetMovies"] = {
        "movies": [
            {"movieid": 1, "title": "Good", "year": "2021", "rating": "8.126"},
            {"movieid": "bad", "title": "Bad id"},
            {"movieid": 2, "title": ""},
            {"movieid": 3, "label": "Label only", "year": True, "rating": 12},
            "junk",
        ],
        "limits": {"start": 0, "end": 5, "total": 5},
    }
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.search("living-room", "good", library="movies")
    assert result["skipped"] == 3
    assert result["total"] == 5
    assert result["results"] == [
        {"media": "movie", "title": "Good", "year": 2021, "rating": 8.13, "kodi_id": 1},
        {"media": "movie", "title": "Label only", "kodi_id": 3},
    ]


def test_search_jsonrpc_error_reasons(tmp_path):
    store_mod = submodule("store")
    for code, reason in [(-32601, "unsupported"), (-32602, "invalid_params"), (-32000, "kodi_error")]:
        sim = KodiSim()
        sim.error_overrides["VideoLibrary.GetMovies"] = {"code": code, "message": "boom"}
        store, _fetcher = _sim_store(tmp_path, sim)
        with pytest.raises(store_mod.KodiError) as excinfo:
            store.search("living-room", "dune", library="movies")
        assert excinfo.value.reason == reason
        assert "boom" in str(excinfo.value)


# ── play ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("media_type", "key", "item_id"),
    [
        ("movie", "movieid", 1),
        ("episode", "episodeid", 10),
        ("song", "songid", 20),
        ("album", "albumid", 30),
    ],
)
def test_play_by_item_id_all_media_types(tmp_path, media_type, key, item_id):
    sim = KodiSim()
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.play("living-room", media_type, item_id=item_id)
    assert result == {
        "ok": True,
        "device_id": "living-room",
        "name": "Living Room Kodi",
        "media_type": media_type,
        "item_id": item_id,
        "sent": True,
        "state_changing": True,
        "result": "OK",
    }
    open_call = [c for c in sim.calls if c["method"] == "Player.Open"][-1]
    assert open_call["params"] == {"item": {key: item_id}}
    assert len(sim.players) == 1
    assert sim.players[0]["type"] == ("audio" if media_type in ("song", "album") else "video")


def test_play_by_query_exact_title_wins(tmp_path):
    sim = KodiSim()
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.play("living-room", "movie", query="dune")
    assert result["item_id"] == 1
    assert result["title"] == "Dune"
    assert result["query"] == "dune"
    assert [c["method"] for c in sim.calls] == ["VideoLibrary.GetMovies", "Player.Open"]
    assert sim.calls[1]["params"] == {"item": {"movieid": 1}}

    case_result = store.play("living-room", "MOVIE", query="  DUNE  ")
    assert case_result["item_id"] == 1 and case_result["title"] == "Dune"


def test_play_by_query_episode_song_album(tmp_path):
    sim = KodiSim()
    store, _fetcher = _sim_store(tmp_path, sim)

    ep = store.play("living-room", "episode", query="pilot")
    assert ep["item_id"] == 10 and ep["title"] == "Pilot"
    assert sim.calls[-1]["params"] == {"item": {"episodeid": 10}}

    song = store.play("living-room", "song", query="time")
    assert song["item_id"] == 20 and song["title"] == "Time"
    assert sim.calls[-1]["params"] == {"item": {"songid": 20}}

    album = store.play("living-room", "album", query="kind of blue")
    assert album["item_id"] == 30 and album["title"] == "Kind of Blue"
    assert sim.calls[-1]["params"] == {"item": {"albumid": 30}}


def test_play_query_ambiguous_lists_candidates(tmp_path):
    sim = KodiSim()
    store, _fetcher = _sim_store(tmp_path, sim)
    store_mod = submodule("store")
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.play("living-room", "movie", query="e")
    assert excinfo.value.reason == "ambiguous"
    message = str(excinfo.value)
    assert "multiple movie titles match 'e'" in message
    assert "Dune (id 1)" in message
    assert sim.calls[-1]["method"] == "VideoLibrary.GetMovies"


def test_play_query_not_found_and_media_mismatch(tmp_path):
    sim = KodiSim()
    store, _fetcher = _sim_store(tmp_path, sim)
    store_mod = submodule("store")
    for media_type, query in [("movie", "zzzz"), ("episode", "dune"), ("album", "severance")]:
        with pytest.raises(store_mod.KodiError) as excinfo:
            store.play("living-room", media_type, query=query)
        assert excinfo.value.reason == "not_found"
        assert "kodi_search" in str(excinfo.value)


def test_play_argument_validation(tmp_path):
    sim = KodiSim()
    store, _fetcher = _sim_store(tmp_path, sim)
    store_mod = submodule("store")
    for kwargs in (
        {},
        {"item_id": 1, "query": "dune"},
        {"item_id": 0},
        {"item_id": True},
        {"item_id": "1"},
        {"query": ""},
        {"query": 5},
        {"query": "q" * 201},
    ):
        with pytest.raises(store_mod.KodiError) as excinfo:
            store.play("living-room", "movie", **kwargs)
        assert excinfo.value.reason == "invalid_args"
    for media_type in ("", "tvshow", "film", 5, None):
        with pytest.raises(store_mod.KodiError) as excinfo:
            store.play("living-room", media_type, item_id=1)
        assert excinfo.value.reason == "invalid_args"
    assert sim.calls == []


def test_play_open_errors(tmp_path):
    sim = KodiSim(library={"movies": [], "episodes": [], "songs": [], "albums": []})
    store, _fetcher = _sim_store(tmp_path, sim)
    store_mod = submodule("store")
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.play("living-room", "movie", item_id=99)
    assert excinfo.value.reason == "invalid_params"

    sim2 = KodiSim()
    sim2.raw_overrides["Player.Open"] = "FAILED"
    store2, _fetcher2 = _sim_store(tmp_path, sim2)
    with pytest.raises(store_mod.KodiError) as excinfo:
        store2.play("living-room", "movie", item_id=1)
    assert excinfo.value.reason == "protocol"


def test_unknown_device_errors(tmp_path):
    store, _fetcher = _sim_store(tmp_path, KodiSim())
    store_mod = submodule("store")
    for call in (
        lambda: store.now_playing("nope"),
        lambda: store.control("nope", "play"),
        lambda: store.search("nope", "dune"),
        lambda: store.play("nope", "movie", item_id=1),
    ):
        with pytest.raises(store_mod.KodiError) as excinfo:
            call()
        assert excinfo.value.reason == "unknown_device"


# ── tools through TestHost ────────────────────────────────────────────────────


def test_tools_end_to_end_with_testhost(tmp_path, monkeypatch):
    module = load_package()
    sim = KodiSim(
        volume=40,
        players=[player_entry(1, "video", 1, title="Dune")],
    )
    fetcher = FakeFetcher().on("POST", "/jsonrpc", sim)
    _patch_transport(monkeypatch, fetcher)

    fake = _fake_services(tmp_path)
    with TestHost(module.plugin, services=fake, plugin_id="kodi-desk") as host:
        status = host.call_tool("kodi_status", {})
        assert status["ok"] is True and status["device_count"] == 2
        assert status["settings"]["request_timeout_seconds"] == 10

        devices = host.call_tool("kodi_devices", {})
        assert devices["count"] == 2

        probed = host.call_tool("kodi_devices", {"probe": True})
        assert all(row["probe"]["reachable"] for row in probed["devices"])

        playing = host.call_tool("kodi_now_playing", {"device_id": "living-room"})
        assert playing["active"] is True and playing["volume"] == 40
        assert playing["players"][0]["item"]["title"] == "Dune"

        paused = host.call_tool("kodi_control", {"device_id": "living-room", "action": "pause"})
        assert paused["ok"] is True and paused["playing"] is False

        found = host.call_tool(
            "kodi_search", {"device_id": "living-room", "query": "dune", "library": "movies"}
        )
        assert found["count"] == 2 and found["results"][0]["kodi_id"] == 1

        started = host.call_tool(
            "kodi_play", {"device_id": "living-room", "media_type": "movie", "item_id": 1}
        )
        assert started["ok"] is True and started["item_id"] == 1

        error = host.call_tool("kodi_now_playing", {"device_id": "nope"})
        assert isinstance(error, ToolError) and error.details["reason"] == "unknown_device"

        error = host.call_tool(
            "kodi_control", {"device_id": "living-room", "action": "rewind"}
        )
        assert isinstance(error, ToolError) and error.details["reason"] == "invalid_action"

        error = host.call_tool(
            "kodi_play", {"device_id": "living-room", "media_type": "movie"}
        )
        assert isinstance(error, ToolError) and error.details["reason"] == "invalid_args"

        error = host.call_tool(
            "kodi_search",
            {"device_id": "living-room", "query": "x", "library": "films"},
        )
        assert isinstance(error, ToolError) and error.details["reason"] == "invalid_args"

        error = host.call_tool(
            "kodi_play",
            {"device_id": "living-room", "media_type": "movie", "query": "zzzz"},
        )
        assert isinstance(error, ToolError) and error.details["reason"] == "not_found"


def test_tool_boundary_reports_unreachable(tmp_path, monkeypatch):
    module = load_package()
    fetcher = FakeFetcher().on("POST", "/jsonrpc", urllib.error.URLError("down"))
    _patch_transport(monkeypatch, fetcher)
    fake = _fake_services(tmp_path)
    with TestHost(module.plugin, services=fake, plugin_id="kodi-desk") as host:
        error = host.call_tool("kodi_now_playing", {"device_id": "living-room"})
        assert isinstance(error, ToolError)
        assert error.details["reason"] == "unreachable"
        assert "192.168.1.70" not in error.message

        searched = host.call_tool(
            "kodi_search", {"device_id": "living-room", "query": "dune"}
        )
        assert isinstance(searched, ToolError) and searched.details["reason"] == "unreachable"

        control = host.call_tool(
            "kodi_control", {"device_id": "living-room", "action": "play"}
        )
        assert isinstance(control, ToolError) and control.details["reason"] == "unreachable"

        play = host.call_tool(
            "kodi_play", {"device_id": "living-room", "media_type": "movie", "item_id": 1}
        )
        assert isinstance(play, ToolError) and play.details["reason"] == "unreachable"


def test_tools_reject_bad_argument_types_and_extra_fields(tmp_path, monkeypatch):
    module = load_package()
    fetcher = FakeFetcher()
    _patch_transport(monkeypatch, fetcher)
    fake = _fake_services(tmp_path)
    with TestHost(module.plugin, services=fake, plugin_id="kodi-desk") as host:
        with pytest.raises(ArgumentError):
            host.call_tool("kodi_status", {"host": "192.168.1.70"})
        with pytest.raises(ArgumentError):
            host.call_tool("kodi_devices", {"probe": "yes"})
        with pytest.raises(ArgumentError):
            host.call_tool("kodi_now_playing", {})
        with pytest.raises(ArgumentError):
            host.call_tool("kodi_now_playing", {"device_id": "living-room", "url": "http://x"})
        with pytest.raises(ArgumentError):
            host.call_tool("kodi_control", {"device_id": "living-room"})
        with pytest.raises(ArgumentError):
            host.call_tool("kodi_control", {"device_id": "living-room", "action": 5})
        with pytest.raises(ArgumentError):
            host.call_tool("kodi_search", {"device_id": "living-room", "query": "x", "limit": "5"})
        with pytest.raises(ArgumentError):
            host.call_tool(
                "kodi_play", {"device_id": "living-room", "media_type": "movie", "item_id": "1"}
            )
    assert fetcher.calls == []


def test_tool_boundary_catches_unexpected_exceptions(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    services = _services(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("internal-secret-detail")

    for name in ("status", "devices", "now_playing", "control", "search", "play"):
        monkeypatch.setattr(store_mod.KodiStore, name, boom)

    results = [
        tools_mod.status(services),
        tools_mod.devices(services, tools_mod.DevicesParams(probe=False)),
        tools_mod.now_playing(services, tools_mod.DeviceParams(device_id="living-room")),
        tools_mod.control(
            services, tools_mod.ControlParams(device_id="living-room", action="play")
        ),
        tools_mod.search(
            services, tools_mod.SearchParams(device_id="living-room", query="dune")
        ),
        tools_mod.play(
            services,
            tools_mod.PlayParams(device_id="living-room", media_type="movie", item_id=1),
        ),
    ]
    for result in results:
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "error"
        assert "internal-secret-detail" not in result.message
        assert "RuntimeError" in result.message


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_root_help_status_and_devices(tmp_path, monkeypatch):
    module = load_package()
    sim = KodiSim()
    fetcher = FakeFetcher().on("POST", "192.168.1.70:8080/jsonrpc", sim)
    fetcher.on("POST", "192.168.1.71:8080/jsonrpc", _http_error(500))
    _patch_transport(monkeypatch, fetcher)
    ctx = _ctx(_services(tmp_path))
    root = _cli_handler(module, "kodi")
    status_cmd = _cli_handler(module, "kodi status")
    devices_cmd = _cli_handler(module, "kodi devices")

    help_result = root(ctx, {})
    assert help_result.status == 0
    assert "Usage: eva kodi status [--json]" in help_result.text
    assert "eva kodi play DEVICE_ID movie|episode|song|album" in help_result.text

    text = status_cmd(ctx, {}).text
    assert "Kodi Desk: 2 device(s) [living-room, bedroom]" in text
    assert "timeout 10s" in text
    assert "port 8080" in text
    assert "living-room — Living Room Kodi" in text
    assert "Policy: registry-only ids" in text
    assert "Allow remote control via HTTP" in text
    assert "192.168.1.70" not in text
    payload = json.loads(status_cmd(ctx, {"json": True}).text)
    assert payload["device_count"] == 2

    text = devices_cmd(ctx, {}).text
    assert "Kodi devices: 2" in text
    assert "living-room Living Room Kodi — http://192.168.1.70:8080/jsonrpc" in text
    assert "bedroom Bedroom Kodi — http://192.168.1.71:8080/jsonrpc" in text
    payload = json.loads(devices_cmd(ctx, {"json": True}).text)
    assert payload["count"] == 2

    text = devices_cmd(ctx, {"probe": True}).text
    assert "living-room Living Room Kodi — http://192.168.1.70:8080/jsonrpc · pong" in text
    assert "bedroom Bedroom Kodi — http://192.168.1.71:8080/jsonrpc · unreachable: " in text
    assert "HTTP 500" in text


def test_cli_now_playing_control_search_play(tmp_path, monkeypatch):
    module = load_package()
    sim = KodiSim(volume=55, players=[player_entry(1, "video", 1, title="Dune")])
    fetcher = FakeFetcher().on("POST", "/jsonrpc", sim)
    _patch_transport(monkeypatch, fetcher)
    ctx = _ctx(_services(tmp_path))
    now_cmd = _cli_handler(module, "kodi now-playing")
    control_cmd = _cli_handler(module, "kodi control")
    search_cmd = _cli_handler(module, "kodi search")
    play_cmd = _cli_handler(module, "kodi play")

    result = now_cmd(ctx, {"device_id": "living-room"})
    assert result.status == 0
    assert result.text.startswith("✓ living-room — Living Room Kodi · Kodi 21.2 · volume 55% · video player 1: Dune")
    payload = json.loads(now_cmd(ctx, {"device_id": "living-room", "json": True}).text)
    assert payload["active"] is True and payload["volume"] == 55

    result = control_cmd(ctx, {"device_id": "living-room", "action": "pause"})
    assert result.status == 0
    assert result.text.startswith("✓ living-room pause (paused)")
    assert "volume 55%" in result.text

    result = control_cmd(
        ctx, {"device_id": "living-room", "action": "set_volume", "volume": 30}
    )
    assert result.status == 0
    assert result.text.startswith("✓ living-room set_volume → 30%")
    payload = json.loads(
        control_cmd(
            ctx,
            {"device_id": "living-room", "action": "set_volume", "volume": 30, "json": True},
        ).text
    )
    assert payload["result"] == 30

    result = control_cmd(ctx, {"device_id": "living-room", "action": "mute"})
    assert result.status == 0
    assert result.text.startswith("✓ living-room mute → muted")

    result = search_cmd(ctx, {"device_id": "living-room", "query": "dune", "library": "movies"})
    assert result.status == 0
    assert "Search 'dune' in movies: 2 shown of 2 match(es)" in result.text
    assert "[movie] Dune — 2021 · rating 8.0 · id 1" in result.text
    payload = json.loads(
        search_cmd(
            ctx,
            {"device_id": "living-room", "query": "dune", "library": "movies", "json": True},
        ).text
    )
    assert payload["count"] == 2

    result = play_cmd(
        ctx, {"device_id": "living-room", "media_type": "movie", "item_id": 1}
    )
    assert result.status == 0
    assert result.text == "✓ living-room play movie id 1 — sent"
    payload = json.loads(
        play_cmd(
            ctx,
            {"device_id": "living-room", "media_type": "movie", "query": "dune", "json": True},
        ).text
    )
    assert payload["item_id"] == 1 and payload["title"] == "Dune"
    result = play_cmd(
        ctx, {"device_id": "living-room", "media_type": "movie", "query": "dune"}
    )
    assert result.status == 0
    assert result.text == "✓ living-room play movie: Dune (id 1)"


def test_cli_search_all_and_episode_formatting(tmp_path, monkeypatch):
    module = load_package()
    sim = KodiSim()
    fetcher = FakeFetcher().on("POST", "/jsonrpc", sim)
    _patch_transport(monkeypatch, fetcher)
    ctx = _ctx(_services(tmp_path))
    search_cmd = _cli_handler(module, "kodi search")

    text = search_cmd(ctx, {"device_id": "living-room", "query": "severance", "library": "tvshows"}).text
    assert "Search 'severance' in tvshows: 2 shown of 2 match(es)" in text
    assert "[episode] Severance — Pilot — S01E01 · rating 8.4 · id 10" in text

    text = search_cmd(ctx, {"device_id": "living-room", "query": "zzzz"}).text
    assert "0 shown of 0 match(es)" in text
    assert "No matches." in text


def test_cli_errors_and_exit_codes(tmp_path, monkeypatch):
    module = load_package()
    sim = KodiSim()
    fetcher = FakeFetcher().on("POST", "/jsonrpc", sim)
    _patch_transport(monkeypatch, fetcher)
    ctx = _ctx(_services(tmp_path))
    now_cmd = _cli_handler(module, "kodi now-playing")
    control_cmd = _cli_handler(module, "kodi control")
    search_cmd = _cli_handler(module, "kodi search")
    play_cmd = _cli_handler(module, "kodi play")

    for result in (
        now_cmd(ctx, {"device_id": "nope"}),
        control_cmd(ctx, {"device_id": "living-room", "action": "rewind"}),
        search_cmd(ctx, {"device_id": "living-room", "query": "x", "library": "films"}),
        play_cmd(ctx, {"device_id": "living-room", "media_type": "movie"}),
        play_cmd(ctx, {"device_id": "living-room", "media_type": "movie", "query": "zzzz"}),
    ):
        assert result.status == 1 and result.text.startswith("✗ ")

    bad_services = _services(tmp_path)
    bad_services.settings.set("devices", "{bad")
    bad_ctx = _ctx(bad_services)
    status_cmd = _cli_handler(module, "kodi status")
    devices_cmd = _cli_handler(module, "kodi devices")
    status_result = status_cmd(bad_ctx, {})
    assert status_result.status == 0 and "Config error" in status_result.text
    devices_result = devices_cmd(bad_ctx, {})
    assert devices_result.status == 1
    assert devices_result.text.startswith("✗ devices setting is not valid JSON")


def test_cli_unexpected_error_hides_details(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    ctx = _ctx(_services(tmp_path))
    status_cmd = _cli_handler(module, "kodi status")
    devices_cmd = _cli_handler(module, "kodi devices")
    now_cmd = _cli_handler(module, "kodi now-playing")
    control_cmd = _cli_handler(module, "kodi control")
    search_cmd = _cli_handler(module, "kodi search")
    play_cmd = _cli_handler(module, "kodi play")

    def boom(*args, **kwargs):
        raise RuntimeError("internal-secret-detail")

    for name in ("status", "devices", "now_playing", "control", "search", "play"):
        monkeypatch.setattr(store_mod.KodiStore, name, boom)

    for result, label in (
        (status_cmd(ctx, {}), "status"),
        (devices_cmd(ctx, {}), "device listing"),
        (now_cmd(ctx, {"device_id": "living-room"}), "now-playing lookup"),
        (control_cmd(ctx, {"device_id": "living-room", "action": "play"}), "control action"),
        (search_cmd(ctx, {"device_id": "living-room", "query": "dune"}), "library search"),
        (
            play_cmd(ctx, {"device_id": "living-room", "media_type": "movie", "item_id": 1}),
            "playback request",
        ),
    ):
        assert result.status == 1
        assert "internal-secret-detail" not in result.text
        assert "RuntimeError" in result.text
        assert label in result.text
