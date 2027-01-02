"""Kodi Desk hardening: guard edges, registry, transport, errors, CLI edges (offline)."""
from __future__ import annotations

import base64
import errno
import json
import socket
import types
import urllib.error
import urllib.request

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import TestHost

from kodi_desk_test_support import load_package, submodule
from test_kodi_desk import (
    AUTH,
    BEDROOM,
    KODI,
    FakeFetcher,
    FakeResponse,
    KodiSim,
    _cli_handler,
    _ctx,
    _fake_services,
    _http_error,
    _patch_transport,
    _services,
    _sim_store,
    _store,
    interleave_library,
    player_entry,
    sample_library,
)


# ── host guard boundaries ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("10.0.0.0", "10.0.0.0"),
        ("172.16.0.0", "172.16.0.0"),
        ("172.31.255.255", "172.31.255.255"),
        ("192.168.0.0", "192.168.0.0"),
        ("192.168.255.255", "192.168.255.255"),
        ("127.0.0.0", "127.0.0.0"),
        ("169.254.0.0", "169.254.0.0"),
        ("169.254.255.255", "169.254.255.255"),
        ("kodi.local..", "kodi.local"),
        ("a" * 63 + ".local", "a" * 63 + ".local"),
    ],
)
def test_host_boundaries_accepted(raw, expected):
    assert submodule("store").validate_host(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "10.0.0.256",
        "192.168.1",
        "192.168.1.1.1",
        "0177.0.0.1",
        "kodi..local",
        "kodi.local-",
        "kodi.-local",
        "a" * 64 + ".local",
        "a" * 300,
        "kodi.local/path",
        "kodi.local:8080",
        "Kodi.Local?",
        "\u00e9.local",
    ],
)
def test_host_shapes_rejected(raw):
    store_mod = submodule("store")
    with pytest.raises(store_mod.KodiError) as excinfo:
        store_mod.validate_host(raw)
    assert excinfo.value.reason == "unsafe_host"


# ── registry and settings edges ──────────────────────────────────────────────


def test_registry_accepts_raw_list_and_id_boundaries():
    store_mod = submodule("store")
    ok_id = "a" + "b" * 62 + "1"  # 64 chars
    registry = store_mod.parse_registry([
        {"id": ok_id, "host": "192.168.1.70", "port": " 8080 "},
        {"id": "bad/id", "host": "192.168.1.70"},
        {"id": "-leading", "host": "192.168.1.70"},
        {"id": "has space", "host": "192.168.1.70"},
        {"id": "x" * 65, "host": "192.168.1.70"},
        {"id": "empty-name", "host": "192.168.1.70", "name": "   "},
        {"id": "float-port", "host": "192.168.1.70", "port": 8080.0},
        {"id": "bool-port", "host": "192.168.1.70", "port": True},
        {"id": "neg-port", "host": "192.168.1.70", "port": "-1"},
        {"id": "blank-port", "host": "192.168.1.70", "port": ""},
        {"id": "none-port", "host": "192.168.1.70", "port": None},
        {"id": "space-port", "host": "192.168.1.70", "port": "not-a-port"},
    ])
    assert [d.id for d in registry.devices] == [
        ok_id, "empty-name", "blank-port", "none-port",
    ]
    devices = {d.id: d for d in registry.devices}
    assert devices[ok_id].port == 8080
    assert devices["empty-name"].name == "empty-name"
    assert devices["blank-port"].port is None and devices["none-port"].port is None
    assert len(registry.errors) == 8


def test_registry_credentials_parsing_edges():
    store_mod = submodule("store")
    registry = store_mod.parse_registry([
        {"id": "a", "host": "192.168.1.70", "username": "  kodi  ", "password": "  pass  "},
        {"id": "b", "host": "192.168.1.70", "username": "u" * 257},
        {"id": "c", "host": "192.168.1.70", "password": "p" * 257},
        {"id": "d", "host": "192.168.1.70", "username": None, "password": None},
        {"id": "e", "host": "192.168.1.70", "username": "u" * 256, "password": "p" * 256},
    ])
    devices = {d.id: d for d in registry.devices}
    assert devices["a"].username == "kodi"
    assert devices["a"].password == "  pass  "
    assert devices["d"].has_credentials is False
    assert devices["e"].has_credentials is True
    assert len(registry.errors) == 2


def test_registry_max_devices_boundary():
    store_mod = submodule("store")
    at_limit = [
        {"id": f"k{i}", "host": "192.168.1.70"} for i in range(store_mod.MAX_DEVICES)
    ]
    registry = store_mod.parse_registry(json.dumps(at_limit))
    assert registry.config_error is None and len(registry.devices) == store_mod.MAX_DEVICES
    over = at_limit + [{"id": "one-too-many", "host": "192.168.1.70"}]
    assert "at most" in (store_mod.parse_registry(json.dumps(over)).config_error or "")


def test_registry_error_entries_keep_bounded_ids():
    store_mod = submodule("store")
    registry = store_mod.parse_registry([
        {"id": "x" * 100, "host": "8.8.8.8"},
        {"host": "192.168.1.70"},
    ])
    assert registry.errors[0]["id"] == "x" * 64
    assert "id" not in registry.errors[1]


def test_settings_without_services_settings_uses_defaults():
    store_mod = submodule("store")
    store = store_mod.KodiStore(types.SimpleNamespace())
    status = store.status()
    assert status["device_count"] == 0
    assert status["settings"] == {
        "request_timeout_seconds": 10,
        "default_port": 8080,
        "jsonrpc_path": "/jsonrpc",
    }


def test_settings_get_errors_and_non_finite_values_fall_back():
    store_mod = submodule("store")

    class BadSettings:
        def get(self, key, default=None):
            raise RuntimeError("nope")

    store = store_mod.KodiStore(types.SimpleNamespace(settings=BadSettings()))
    assert store.status()["settings"]["request_timeout_seconds"] == 10

    for bad in (float("inf"), float("nan"), "inf", object()):
        services = types.SimpleNamespace(
            settings={"request_timeout_seconds": bad, "devices": "[]"}
        )
        store = store_mod.KodiStore(services)
        assert store.status()["settings"]["request_timeout_seconds"] == 10


def test_unknown_device_message_and_empty_device_id(tmp_path):
    store, _fetcher = _sim_store(tmp_path, KodiSim())
    store_mod = submodule("store")
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.now_playing("nope")
    assert "Unknown device 'nope'" in str(excinfo.value)
    assert "living-room, bedroom" in str(excinfo.value)
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.now_playing("   ")
    assert excinfo.value.reason == "invalid_args"
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.now_playing(None)
    assert excinfo.value.reason == "invalid_args"


# ── transport: opener, redirects, caps, errors ───────────────────────────────


def test_no_redirect_handler_refuses_redirects():
    store_mod = submodule("store")
    handler = store_mod._NoRedirectHandler()
    request = urllib.request.Request("http://192.168.1.70:8080/jsonrpc")
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        handler.redirect_request(
            request, None, 302, "Found", {}, "http://evil.example/"
        )
    assert excinfo.value.code == 302


def test_build_opener_disables_proxies_and_redirects():
    store_mod = submodule("store")
    opener = store_mod._build_opener()
    handler_types = {type(handler) for handler in opener.handlers}
    assert store_mod._NoRedirectHandler in handler_types
    # The empty ProxyHandler suppresses urllib's environment proxy handler.
    assert urllib.request.ProxyHandler not in handler_types


def test_default_fetch_uses_opener_with_request_and_timeout(monkeypatch):
    store_mod = submodule("store")
    captured: dict = {}

    class FakeOpener:
        def open(self, request, timeout=None):
            captured["request"] = request
            captured["timeout"] = timeout
            return FakeResponse({"jsonrpc": "2.0", "id": 1, "result": "pong"})

    monkeypatch.setattr(store_mod, "_build_opener", lambda: FakeOpener())
    request = urllib.request.Request("http://192.168.1.70:8080/jsonrpc")
    result = store_mod._default_fetch(request, 7.5)
    assert isinstance(result, FakeResponse)
    assert captured["request"] is request and captured["timeout"] == 7.5


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        (301, "redirect"),
        (302, "redirect"),
        (307, "redirect"),
        (401, "auth"),
        (403, "auth"),
        (404, "not_found"),
        (500, "http"),
        (503, "http"),
    ],
)
def test_http_error_exceptions_map_to_reasons(tmp_path, code, reason):
    store_mod = submodule("store")
    fetched = FakeFetcher().on("POST", "/jsonrpc", _http_error(code))
    store = _store(tmp_path, fetched)
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.now_playing("living-room")
    assert excinfo.value.reason == reason
    assert "http://" not in str(excinfo.value)
    if code == 404:
        assert "Allow remote control via HTTP" in str(excinfo.value)


@pytest.mark.parametrize(
    ("status", "reason"),
    [(302, "redirect"), (401, "auth"), (403, "auth"), (404, "not_found"), (500, "http")],
)
def test_http_error_response_status_maps_to_reason(tmp_path, status, reason):
    store_mod = submodule("store")
    fetched = FakeFetcher().on("POST", "/jsonrpc", FakeResponse(status=status))
    store = _store(tmp_path, fetched)
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.now_playing("living-room")
    assert excinfo.value.reason == reason


def test_weird_status_defaults_to_200_and_close_errors_swallowed(tmp_path):
    class OddResponse(FakeResponse):
        def __init__(self):
            super().__init__({"jsonrpc": "2.0", "id": 1, "result": "pong"})
            self.status = "not-a-number"

        def close(self):
            raise RuntimeError("close failed")

    fetched = FakeFetcher().on("POST", "/jsonrpc", lambda request: OddResponse())
    store = _store(tmp_path, fetched)
    result = store.devices(probe=True)
    assert result["devices"][0]["probe"]["reachable"] is True


def test_response_body_cap_and_types(tmp_path):
    store_mod = submodule("store")
    cap = store_mod.MAX_BODY_BYTES
    base_body = '{"jsonrpc":"2.0","id":1,"result":"pong"}'

    def stuffed(raw: str):
        padding = " " * (cap - len(base_body))
        body = base_body + padding
        return body if raw == "str" else body.encode("utf-8")

    for mode in ("bytes", "str"):
        fetched = FakeFetcher().on(
            "POST", "/jsonrpc", FakeResponse(raw=stuffed(mode))
        )
        store = _store(tmp_path, fetched)
        assert store._ping(store._device("living-room")) == "pong"

    too_big = b"x" * (cap + 1)
    fetched = FakeFetcher().on("POST", "/jsonrpc", FakeResponse(raw=too_big))
    store = _store(tmp_path, fetched)
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.now_playing("living-room")
    assert excinfo.value.reason == "protocol"
    assert "exceeds" in str(excinfo.value)


def test_non_bytes_body_is_protocol_error(tmp_path):
    class WeirdBody:
        status = 200

        def read(self, size=-1):
            return ["not", "bytes"]

        def close(self):
            pass

    fetched = FakeFetcher().on("POST", "/jsonrpc", lambda request: WeirdBody())
    store = _store(tmp_path, fetched)
    store_mod = submodule("store")
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.now_playing("living-room")
    assert excinfo.value.reason == "protocol"


@pytest.mark.parametrize(
    ("body", "needle"),
    [
        (b"", "empty response"),
        (b"not json", "non-JSON"),
        (b"[1, 2]", "unexpected JSON-RPC response"),
        (b'"text"', "unexpected JSON-RPC response"),
        (b"null", "unexpected JSON-RPC response"),
    ],
)
def test_malformed_response_bodies(tmp_path, body, needle):
    fetched = FakeFetcher().on("POST", "/jsonrpc", FakeResponse(raw=body))
    store = _store(tmp_path, fetched)
    store_mod = submodule("store")
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.now_playing("living-room")
    assert excinfo.value.reason == "protocol"
    assert needle in str(excinfo.value)


def test_jsonrpc_envelope_validation(tmp_path):
    store_mod = submodule("store")
    cases = [
        ({"jsonrpc": "2.0", "id": 1}, "missing result"),
        ({"jsonrpc": "2.0", "id": 1, "error": "bad"}, "invalid JSON-RPC error"),
        ({"jsonrpc": "2.0", "id": 99, "result": "pong"}, "did not match"),
        ({"jsonrpc": "2.0", "id": 1, "result": {"volume": 50, "muted": False},
          "error": None}, None),
    ]
    # Third case: request id mismatch on the first RPC.
    for payload, needle in cases[:3]:
        fetched = FakeFetcher().on("POST", "/jsonrpc", payload)
        store = _store(tmp_path, fetched)
        with pytest.raises(store_mod.KodiError) as excinfo:
            store.now_playing("living-room")
        assert excinfo.value.reason == "protocol"
        assert needle in str(excinfo.value)

    # error=null with a valid result is accepted; response without an id is accepted.
    fetched = FakeFetcher().on(
        "POST",
        "/jsonrpc",
        {"jsonrpc": "2.0", "id": 1, "result": "pong", "error": None},
    )
    store = _store(tmp_path, fetched)
    assert store._ping(store._device("living-room")) == "pong"

    class SimIdless(KodiSim):
        def __call__(self, request):
            response = super().__call__(request)
            response.pop("id", None)
            return response

    store2, _fetcher = _sim_store(tmp_path, SimIdless())
    assert store2.now_playing("living-room")["ok"] is True


def test_jsonrpc_error_codes(tmp_path):
    store_mod = submodule("store")
    for code, reason, needle in [
        (-32601, "unsupported", "does not support"),
        (-32602, "invalid_params", "rejected the parameters"),
        (-32000, "kodi_error", "JSON-RPC error -32000"),
        ("oops", "kodi_error", "JSON-RPC error ?"),
    ]:
        sim = KodiSim()
        sim.error_overrides["Application.GetProperties"] = {
            "code": code, "message": "bad thing",
        }
        store, _fetcher = _sim_store(tmp_path, sim)
        with pytest.raises(store_mod.KodiError) as excinfo:
            store.now_playing("living-room")
        assert excinfo.value.reason == reason
        assert needle in str(excinfo.value)


def test_rpc_request_ids_increment_per_store(tmp_path):
    sim = KodiSim()
    store, fetcher = _sim_store(tmp_path, sim)
    store.now_playing("living-room")
    store.search("living-room", "dune", library="movies")
    store.devices(probe=True)
    ids = [call["json"]["id"] for call in fetcher.calls]
    assert ids == list(range(1, len(ids) + 1))


@pytest.mark.parametrize(
    ("exception", "reason", "detail"),
    [
        (urllib.error.URLError(socket.timeout("timed out")), "timeout", "timed out"),
        (urllib.error.URLError(TimeoutError()), "timeout", "timed out"),
        (urllib.error.URLError(ConnectionRefusedError()), "unreachable", "connection refused"),
        (urllib.error.URLError(socket.gaierror("no dns")), "unreachable",
         "name could not be resolved"),
        (OSError(errno.EHOSTUNREACH, "unreachable"), "unreachable", "host unreachable"),
        (OSError(errno.ENETUNREACH, "unreachable"), "unreachable", "host unreachable"),
        (OSError(errno.ETIMEDOUT, "timeout"), "timeout", "timed out"),
        (ConnectionResetError(), "unreachable", "connection reset"),
        (OSError("generic"), "unreachable", "network error"),
    ],
)
def test_network_errors_map_to_reasons(tmp_path, exception, reason, detail):
    store_mod = submodule("store")
    fetched = FakeFetcher().on("POST", "/jsonrpc", exception)
    store = _store(tmp_path, fetched)
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.now_playing("living-room")
    assert excinfo.value.reason == reason
    assert detail in str(excinfo.value)
    assert "Allow remote control via HTTP" in str(excinfo.value)


def test_configured_timeout_is_passed_to_transport(tmp_path):
    sim = KodiSim()
    store, fetcher = _sim_store(tmp_path, sim, request_timeout_seconds=7)
    store.now_playing("living-room")
    assert all(call["timeout"] == 7.0 for call in fetcher.calls)


def test_kodi_error_from_fetcher_propagates(tmp_path):
    store_mod = submodule("store")
    error = store_mod.KodiError("custom failure", reason="custom")
    fetched = FakeFetcher().on("POST", "/jsonrpc", error)
    store = _store(tmp_path, fetched)
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.now_playing("living-room")
    assert excinfo.value is error


# ── now playing edges ────────────────────────────────────────────────────────


def test_application_properties_validation(tmp_path):
    store_mod = submodule("store")
    bad_values = [
        "not a dict",
        {"muted": False, "name": "Kodi", "version": {"major": 21, "minor": 2}},
        {"volume": True, "muted": False, "name": "Kodi", "version": {"major": 21, "minor": 2}},
        {"volume": 101, "muted": False, "name": "Kodi", "version": {"major": 21, "minor": 2}},
        {"volume": -1, "muted": False, "name": "Kodi", "version": {"major": 21, "minor": 2}},
        {"volume": 50, "muted": "no", "name": "Kodi", "version": {"major": 21, "minor": 2}},
    ]
    for payload in bad_values:
        sim = KodiSim()
        sim.raw_overrides["Application.GetProperties"] = payload
        store, _fetcher = _sim_store(tmp_path, sim)
        with pytest.raises(store_mod.KodiError) as excinfo:
            store.now_playing("living-room")
        assert excinfo.value.reason == "protocol"


def test_application_properties_optional_fields(tmp_path):
    sim = KodiSim()
    sim.raw_overrides["Application.GetProperties"] = {
        "volume": 10, "muted": False, "version": "21.2 Omega",
    }
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.now_playing("living-room")
    assert result["kodi_name"] is None
    assert result["kodi_version"] == "21.2 Omega"

    sim.raw_overrides["Application.GetProperties"] = {
        "volume": 10, "muted": False, "version": {"major": "x", "minor": 2},
    }
    assert store.now_playing("living-room")["kodi_version"] is None


def test_active_players_validation(tmp_path):
    store_mod = submodule("store")
    for payload in ("not a list", {"playerid": 1}):
        sim = KodiSim()
        sim.raw_overrides["Player.GetActivePlayers"] = payload
        store, _fetcher = _sim_store(tmp_path, sim)
        with pytest.raises(store_mod.KodiError) as excinfo:
            store.now_playing("living-room")
        assert excinfo.value.reason == "protocol"


def test_player_item_normalization_edges(tmp_path):
    sim = KodiSim(players=[player_entry(1, "video", 1)])
    sim.raw_overrides["Player.GetItem"] = {
        "item": {
            "label": "  Fallback   Label  ",
            "artist": ["A", "", 5, "B"],
            "duration": -3,
            "thumbnail": "t" * 600,
            "file": "f" * 600,
        }
    }
    store, _fetcher = _sim_store(tmp_path, sim)
    item = store.now_playing("living-room")["players"][0]["item"]
    assert item["title"] == "Fallback Label"
    assert item["artist"] == ["A", "B"]
    assert item["duration"] is None
    assert len(item["thumbnail"]) == 500 and len(item["file"]) == 500

    sim3 = KodiSim(players=[player_entry(1, "video", 1)])
    sim3.raw_overrides["Player.GetItem"] = {
        "item": {"title": "Many", "artist": [f"A{i}" for i in range(12)]}
    }
    store3, _fetcher3 = _sim_store(tmp_path, sim3)
    assert store3.now_playing("living-room")["players"][0]["item"]["artist"] == [
        f"A{i}" for i in range(10)
    ]

    for bad in ("not a dict", {}, {"item": "nope"}):
        sim2 = KodiSim(players=[player_entry(1, "video", 1)])
        sim2.raw_overrides["Player.GetItem"] = bad
        store2, _fetcher2 = _sim_store(tmp_path, sim2)
        store_mod = submodule("store")
        with pytest.raises(store_mod.KodiError) as excinfo:
            store2.now_playing("living-room")
        assert excinfo.value.reason == "protocol"


def test_now_playing_string_duration_and_long_title_are_clamped(tmp_path):
    sim = KodiSim(players=[player_entry(1, "video", 1)])
    sim.raw_overrides["Player.GetItem"] = {
        "item": {"title": "  " + "T" * 300 + "  ", "duration": "120", "artist": "Solo"}
    }
    store, _fetcher = _sim_store(tmp_path, sim)
    item = store.now_playing("living-room")["players"][0]["item"]
    assert len(item["title"]) == 200
    assert item["duration"] == 120
    assert item["artist"] == ["Solo"]


# ── control edges ────────────────────────────────────────────────────────────


def test_control_set_volume_zero_is_valid(tmp_path):
    sim = KodiSim(volume=40)
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.control("living-room", "set_volume", 0)
    assert result["requested"] == {"volume": 0}
    assert result["result"] == 0 and result["state"]["volume"] == 0


def test_control_playpause_float_speed(tmp_path):
    sim = KodiSim(players=[player_entry(1, "video", 1)])
    sim.raw_overrides["Player.PlayPause"] = 1.0
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.control("living-room", "play")
    assert result["result"] == 1.0 and result["playing"] is True

    sim.raw_overrides["Player.PlayPause"] = 0.0
    assert store.control("living-room", "play")["playing"] is False


def test_control_accepts_lowercase_ok(tmp_path):
    sim = KodiSim(players=[player_entry(1, "video", 1)])
    sim.raw_overrides["Player.Stop"] = "ok"
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.control("living-room", "stop")
    assert result["result"] == "OK"


def test_control_action_synonyms(tmp_path):
    sim = KodiSim(players=[player_entry(1, "video", 1)])
    store, _fetcher = _sim_store(tmp_path, sim)
    assert store.control("living-room", " Volume-Down ")["action"] == "volume_down"
    result = store.control("living-room", "Set Volume", 25)
    assert result["action"] == "set_volume" and result["requested"] == {"volume": 25}


def test_control_reread_warning_on_stop(tmp_path):
    sim = KodiSim(players=[player_entry(1, "video", 1)])
    sim.break_after_action = True
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.control("living-room", "stop")
    assert result["ok"] is True and result["result"] == "OK"
    assert result["state"] is None and "warning" in result


def test_control_volume_up_uses_step(tmp_path):
    sim = KodiSim(volume=96)
    store, _fetcher = _sim_store(tmp_path, sim)
    assert store.control("living-room", "volume_up")["requested"] == {"volume": 100}


# ── search normalization edges ───────────────────────────────────────────────


def test_search_episode_and_music_normalization_edges(tmp_path):
    sim = KodiSim()
    sim.raw_overrides["VideoLibrary.GetEpisodes"] = {
        "episodes": [
            {"episodeid": 1, "title": "Ep", "showtitle": " Show ", "season": "2",
             "episode": 3.0, "rating": "7.5"},
            {"episodeid": True, "title": "Bad"},
            {"episodeid": 2, "label": "Labeled"},
            "junk",
        ],
        "limits": {"total": 9},
    }
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.search("living-room", "ep", library="tvshows")
    assert result["total"] == 9 and result["skipped"] == 2
    assert result["results"] == [
        {"media": "episode", "title": "Ep", "showtitle": "Show", "season": 2,
         "episode": 3, "rating": 7.5, "kodi_id": 1},
        {"media": "episode", "title": "Labeled", "kodi_id": 2},
    ]

    sim2 = KodiSim()
    sim2.raw_overrides["AudioLibrary.GetSongs"] = {
        "songs": [
            {"songid": 5, "title": "Song", "artist": ["A", "B"], "album": "Alb",
             "year": "-", "rating": 11},
            {"songid": 6, "label": "Label song", "artist": "Solo"},
        ]
    }
    store2, _fetcher2 = _sim_store(tmp_path, sim2)
    found = store2.search("living-room", "song", library="music")
    # Album call returns nothing for "song"; only songs appear.
    assert found["results"] == [
        {"media": "song", "title": "Song", "artist": "A, B", "album": "Alb", "kodi_id": 5},
        {"media": "song", "title": "Label song", "artist": "Solo", "kodi_id": 6},
    ]
    assert found["skipped"] == 0


def test_search_album_normalization_edges(tmp_path):
    sim = KodiSim()
    sim.raw_overrides["AudioLibrary.GetAlbums"] = {
        "albums": [
            {"albumid": 3, "title": "Album", "artist": ["A", "B"], "year": 1999,
             "rating": 8},
            {"albumid": 4, "label": "Label album"},
            {"albumid": 5, "title": "Bad rating", "rating": float("inf")},
        ]
    }
    store, _fetcher = _sim_store(tmp_path, sim)
    found = store.search("living-room", "album", library="music")
    albums = [row for row in found["results"] if row["media"] == "album"]
    assert albums == [
        {"media": "album", "title": "Album", "artist": "A, B", "year": 1999,
         "rating": 8.0, "kodi_id": 3},
        {"media": "album", "title": "Label album", "kodi_id": 4},
        {"media": "album", "title": "Bad rating", "kodi_id": 5},
    ]


def test_search_result_shapes_rejected(tmp_path):
    store_mod = submodule("store")
    cases = [
        ("VideoLibrary.GetMovies", "movies", "not a dict"),
        ("VideoLibrary.GetMovies", "movies", {"movies": "not a list", "limits": {"total": 1}}),
    ]
    for method, _key, payload in cases:
        sim = KodiSim()
        sim.raw_overrides[method] = payload
        store, _fetcher = _sim_store(tmp_path, sim)
        with pytest.raises(store_mod.KodiError) as excinfo:
            store.search("living-room", "dune", library="movies")
        assert excinfo.value.reason == "protocol"


def test_search_slices_oversized_arrays_and_counts_skipped(tmp_path):
    sim = KodiSim()
    sim.raw_overrides["VideoLibrary.GetMovies"] = {
        "movies": [
            {"movieid": 1, "title": "Match 1"},
            {"movieid": 2, "title": "Match 2"},
            {"movieid": 3, "title": "Match 3"},
            "junk",
        ],
        "limits": {"total": 4},
    }
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.search("living-room", "match", library="movies", limit=2)
    assert result["count"] == 2 and result["total"] == 4 and result["skipped"] == 1
    assert [row["kodi_id"] for row in result["results"]] == [1, 2]


def test_search_music_limit_one_returns_song_first(tmp_path):
    sim = KodiSim()
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.search("living-room", "kind of blue", library="music", limit=1)
    assert result["count"] == 1
    assert result["results"][0]["media"] == "song"
    assert result["total"] == 2


def test_search_query_whitespace_is_collapsed_in_filter(tmp_path):
    sim = KodiSim()
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.search("living-room", "  dune   part  two ", library="movies")
    assert result["query"] == "dune part two"
    assert sim.calls[0]["params"]["filter"]["value"] == "dune part two"


def test_search_propagates_later_library_errors(tmp_path):
    sim = KodiSim()
    sim.error_overrides["AudioLibrary.GetAlbums"] = {"code": -32601, "message": "nope"}
    store, _fetcher = _sim_store(tmp_path, sim)
    store_mod = submodule("store")
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.search("living-room", "dune", library="all")
    assert excinfo.value.reason == "unsupported"


def test_search_total_falls_back_to_length(tmp_path):
    sim = KodiSim()
    sim.raw_overrides["VideoLibrary.GetMovies"] = {
        "movies": [{"movieid": 1, "title": "One"}],
    }
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.search("living-room", "one", library="movies")
    assert result["total"] == 1


# ── play edges ───────────────────────────────────────────────────────────────


def test_play_by_query_filters_media_within_music(tmp_path):
    sim = KodiSim()
    store, fetcher = _sim_store(tmp_path, sim)

    song = store.play("living-room", "song", query="kind of blue")
    assert song["item_id"] == 22 and song["title"] == "Blue in Green"
    assert sim.calls[-1]["params"] == {"item": {"songid": 22}}

    album = store.play("living-room", "album", query="kind of blue")
    assert album["item_id"] == 30 and album["title"] == "Kind of Blue"
    assert sim.calls[-1]["params"] == {"item": {"albumid": 30}}


def test_play_by_query_exact_match_prefers_first_duplicate(tmp_path):
    library = sample_library()
    library["movies"].append(
        {"movieid": 4, "title": "Dune", "year": 1984, "rating": 6.5}
    )
    sim = KodiSim(library=library)
    store, _fetcher = _sim_store(tmp_path, sim)
    result = store.play("living-room", "movie", query="dune")
    assert result["item_id"] == 1


def test_play_by_query_ambiguous_candidates_are_bounded(tmp_path):
    library = interleave_library()
    for movie in library["movies"]:
        movie["title"] = f"X movie {movie['movieid']}"
    sim = KodiSim(library=library)
    store, _fetcher = _sim_store(tmp_path, sim)
    store_mod = submodule("store")
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.play("living-room", "movie", query="movie")
    assert excinfo.value.reason == "ambiguous"
    assert "X movie 1 (id 1)" in str(excinfo.value)


def test_play_by_query_search_ignores_unrelated_media(tmp_path):
    sim = KodiSim()
    store, _fetcher = _sim_store(tmp_path, sim)
    # "severance" matches episodes, but a movie request must not reuse them.
    store_mod = submodule("store")
    with pytest.raises(store_mod.KodiError) as excinfo:
        store.play("living-room", "movie", query="severance")
    assert excinfo.value.reason == "not_found"
    assert "no movie matching 'severance'" in str(excinfo.value)


def test_play_open_sends_only_item_key(tmp_path):
    sim = KodiSim()
    store, fetcher = _sim_store(tmp_path, sim)
    store.play("living-room", "movie", item_id=2)
    call = [c for c in sim.calls if c["method"] == "Player.Open"][-1]
    assert call["params"] == {"item": {"movieid": 2}}
    assert set(call["params"]["item"]) == {"movieid"}


def test_play_state_after_open_is_readable(tmp_path):
    sim = KodiSim()
    store, _fetcher = _sim_store(tmp_path, sim)
    store.play("living-room", "episode", query="pilot")
    playing = store.now_playing("living-room")
    assert playing["active"] is True
    assert playing["players"][0]["item"]["title"] == "Pilot"
    assert playing["players"][0]["item"]["showtitle"] == "Severance"


# ── tool and CLI edges ───────────────────────────────────────────────────────


def test_tools_limit_clamped_and_tool_error_shapes(tmp_path, monkeypatch):
    module = load_package()
    sim = KodiSim(library=interleave_library())
    fetcher = FakeFetcher().on("POST", "/jsonrpc", sim)
    _patch_transport(monkeypatch, fetcher)
    fake = _fake_services(tmp_path)
    with TestHost(module.plugin, services=fake, plugin_id="kodi-desk") as host:
        found = host.call_tool(
            "kodi_search",
            {"device_id": "living-room", "query": "x", "library": "movies", "limit": 99},
        )
        assert found["limit"] == 25
        assert sim.calls[-1]["params"]["limits"] == {"start": 0, "end": 25}

        ambiguous = host.call_tool(
            "kodi_play", {"device_id": "living-room", "media_type": "movie", "query": "movie"}
        )
        assert isinstance(ambiguous, ToolError)
        assert ambiguous.details["reason"] == "ambiguous"

        invalid_media = host.call_tool(
            "kodi_play", {"device_id": "living-room", "media_type": "show", "item_id": 1}
        )
        assert isinstance(invalid_media, ToolError)
        assert invalid_media.details["reason"] == "invalid_args"

        bad_config = _fake_services(tmp_path)
        bad_config.settings.set("devices", "{bad")
        with TestHost(module.plugin, services=bad_config, plugin_id="kodi-desk") as bad_host:
            error = bad_host.call_tool("kodi_devices", {"probe": True})
            assert isinstance(error, ToolError) and error.details["reason"] == "config"
            status = bad_host.call_tool("kodi_status", {})
            assert status["ok"] is True and "config_error" in status


def test_tool_errors_never_include_credentials(tmp_path, monkeypatch):
    module = load_package()
    _patch_transport(
        monkeypatch, FakeFetcher().on("POST", "/jsonrpc", _http_error(401))
    )
    fake = _fake_services(tmp_path, devices=[AUTH])
    with TestHost(module.plugin, services=fake, plugin_id="kodi-desk") as host:
        error = host.call_tool("kodi_now_playing", {"device_id": "den"})
        assert isinstance(error, ToolError)
        assert error.details["reason"] == "auth"
        assert "s3cr3t-pass" not in error.message
        assert "mediauser" not in error.message
        assert base64.b64encode(b"mediauser:s3cr3t-pass").decode("ascii") not in error.message


def test_cli_devices_credentials_and_invalid_entries(tmp_path, monkeypatch):
    module = load_package()
    fetched = FakeFetcher().on("POST", "/jsonrpc", KodiSim())
    _patch_transport(monkeypatch, fetched)
    ctx = _ctx(_services(tmp_path, devices=[KODI, AUTH]))
    devices_cmd = _cli_handler(module, "kodi devices")
    text = devices_cmd(ctx, {}).text
    assert "(credentials)" in text
    assert "s3cr3t-pass" not in text and "mediauser" not in text

    bad_services = _services(tmp_path)
    bad_services.settings.set("devices", "{bad")
    bad_ctx = _ctx(bad_services)
    status_cmd = _cli_handler(module, "kodi status")
    result = status_cmd(bad_ctx, {})
    assert result.status == 0 and "Config error" in result.text
    payload = json.loads(status_cmd(bad_ctx, {"json": True}).text)
    assert payload["config_error"]
    devices_result = devices_cmd(bad_ctx, {})
    assert devices_result.status == 1 and devices_result.text.startswith("✗ ")


def test_cli_invalid_registry_entries_are_listed(tmp_path, monkeypatch):
    module = load_package()
    fetched = FakeFetcher().on("POST", "/jsonrpc", KodiSim())
    _patch_transport(monkeypatch, fetched)
    bad_devices = [KODI, {"id": "bad", "host": "8.8.8.8"}, {"id": "p", "host": "192.168.1.70", "port": 70000}]
    ctx = _ctx(_services(tmp_path, devices=bad_devices))
    devices_cmd = _cli_handler(module, "kodi devices")
    text = devices_cmd(ctx, {}).text
    assert "invalid bad:" in text
    assert "invalid p:" in text


def test_cli_control_and_search_edge_formats(tmp_path, monkeypatch):
    module = load_package()
    sim = KodiSim(volume=55, muted=True, players=[player_entry(0, "audio", 1, title="Time",
                                                               artist=["Pink Floyd"],
                                                               album="The Dark Side of the Moon")])
    fetched = FakeFetcher().on("POST", "/jsonrpc", sim)
    _patch_transport(monkeypatch, fetched)
    ctx = _ctx(_services(tmp_path))
    control_cmd = _cli_handler(module, "kodi control")
    search_cmd = _cli_handler(module, "kodi search")

    result = control_cmd(ctx, {"device_id": "living-room", "action": "volume_up"})
    assert result.status == 0
    assert "→ 60%" in result.text and "(muted)" in result.text

    result = control_cmd(ctx, {"device_id": "living-room", "action": "mute"})
    assert result.status == 0
    assert "→ unmuted" in result.text

    result = control_cmd(ctx, {"device_id": "living-room", "action": "stop"})
    assert result.status == 0
    assert "nothing playing" in result.text

    text = search_cmd(ctx, {"device_id": "living-room", "query": "kind of blue", "library": "music"}).text
    assert "[song] Blue in Green — Miles Davis · Kind of Blue · 1959 · rating 9.0 · id 22" in text
    assert "[album] Kind of Blue — Miles Davis · 1959 · rating 9.0 · id 30" in text


def test_cli_now_playing_idle_text(tmp_path, monkeypatch):
    module = load_package()
    fetched = FakeFetcher().on("POST", "/jsonrpc", KodiSim(volume=20))
    _patch_transport(monkeypatch, fetched)
    ctx = _ctx(_services(tmp_path))
    now_cmd = _cli_handler(module, "kodi now-playing")
    text = now_cmd(ctx, {"device_id": "living-room"}).text
    assert "volume 20%" in text and "nothing playing" in text
    assert "Kodi 21.2" in text


def test_cli_kodi_error_path(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    ctx = _ctx(_services(tmp_path))
    status_cmd = _cli_handler(module, "kodi status")

    def boom(*args, **kwargs):
        raise store_mod.KodiError("specific failure", reason="config")

    monkeypatch.setattr(store_mod.KodiStore, "status", boom)
    result = status_cmd(ctx, {})
    assert result.status == 1 and result.text == "✗ specific failure"


def test_cli_search_and_play_json_shapes(tmp_path, monkeypatch):
    module = load_package()
    sim = KodiSim()
    fetched = FakeFetcher().on("POST", "/jsonrpc", sim)
    _patch_transport(monkeypatch, fetched)
    ctx = _ctx(_services(tmp_path))
    search_cmd = _cli_handler(module, "kodi search")
    play_cmd = _cli_handler(module, "kodi play")

    payload = json.loads(
        search_cmd(
            ctx,
            {"device_id": "living-room", "query": "dune", "library": "movies", "limit": 99,
             "json": True},
        ).text
    )
    assert payload["limit"] == 25 and payload["count"] == 2

    payload = json.loads(
        play_cmd(
            ctx,
            {"device_id": "living-room", "media_type": "movie", "query": "dune", "json": True},
        ).text
    )
    assert payload["ok"] is True and payload["title"] == "Dune"

    both = play_cmd(
        ctx,
        {"device_id": "living-room", "media_type": "movie", "item_id": 1, "query": "dune"},
    )
    assert both.status == 1 and both.text.startswith("✗ provide item_id or query, not both.")


def test_cli_help_lists_every_command(tmp_path):
    module = load_package()
    root = _cli_handler(module, "kodi")
    ctx = _ctx(_services(tmp_path))
    result = root(ctx, {})
    assert result.status == 0
    for command in ("status", "devices", "now-playing", "control", "search", "play"):
        assert f"eva kodi {command}" in result.text
