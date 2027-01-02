"""Local IoT hardening: transport, redirects, error mapping, secret hygiene (offline)."""
from __future__ import annotations

import errno
import json
import socket
import urllib.error
import urllib.parse
import urllib.request

import pytest
from hermes_sdk import ToolError

from local_iot_test_support import load_package, submodule
from test_local_iot import (
    DESK,
    RELAY,
    SHELLY_INFO,
    SHELLY_STATUS,
    STRIP,
    TASMOTA_STATUS0,
    FakeFetcher,
    FakeResponse,
    _http_error,
    _patch_transport,
    _services,
    _store,
)


# ── redirects and opener construction ────────────────────────────────────────


def test_no_redirect_handler_refuses_redirects():
    store_mod = submodule("store")
    handler = store_mod._NoRedirectHandler()
    request = urllib.request.Request("http://192.168.1.50/cm?cmnd=State")
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        handler.redirect_request(request, None, 302, "Found", {}, "http://evil.example/")
    assert excinfo.value.code == 302


def test_redirect_refused_in_store_paths(tmp_path):
    store_mod = submodule("store")
    fetched = FakeFetcher().on("GET", "/cm?", _http_error(302))
    device = {**DESK, "password": "redirect-secret"}
    store = _store(tmp_path, fetched, devices=[device])
    state = store.state("desk-lamp")
    assert state["reachable"] is False
    assert "redirects are refused" in state["error"]
    assert "redirect-secret" not in json.dumps(state)

    with pytest.raises(store_mod.IoTError) as excinfo:
        store.power("desk-lamp", True)
    assert excinfo.value.reason == "redirect"
    assert "redirect-secret" not in str(excinfo.value) and "http://" not in str(excinfo.value)

    # A 301/302 status on a response object is refused before reading the body.
    fetched = FakeFetcher().on(
        "GET", "cmnd=Status%200", FakeResponse(TASMOTA_STATUS0, status=301)
    )
    state = _store(tmp_path, fetched, devices=[DESK]).state("desk-lamp")
    assert state["reachable"] is False and "redirects are refused" in state["error"]


def test_default_fetch_builds_opener_and_passes_timeout(monkeypatch):
    store_mod = submodule("store")
    captured = {}

    class _Opener:
        def open(self, request, timeout=None):
            captured["request"] = request
            captured["timeout"] = timeout
            return FakeResponse({"ok": True})

    def fake_build_opener(**kwargs):
        captured["build_kwargs"] = kwargs
        return _Opener()

    monkeypatch.setattr(store_mod, "_build_opener", fake_build_opener)
    request = urllib.request.Request("http://192.168.1.60/json")
    result = store_mod._default_fetch(
        request, 7.5, username="admin", password="pw", base_url="http://192.168.1.60/"
    )
    assert isinstance(result, FakeResponse)
    assert json.loads(result.read()) == {"ok": True}
    assert captured["timeout"] == 7.5
    assert captured["build_kwargs"] == {
        "username": "admin",
        "password": "pw",
        "base_url": "http://192.168.1.60/",
    }


def test_build_opener_has_no_redirect_and_auth_handlers():
    store_mod = submodule("store")
    plain = store_mod._build_opener()
    assert any(isinstance(h, store_mod._NoRedirectHandler) for h in plain.handlers)
    assert not any(type(h) is urllib.request.HTTPRedirectHandler for h in plain.handlers)
    assert not any(isinstance(h, urllib.request.HTTPDigestAuthHandler) for h in plain.handlers)
    assert not any(isinstance(h, urllib.request.HTTPBasicAuthHandler) for h in plain.handlers)

    authed = store_mod._build_opener(
        username="admin", password="pw", base_url="http://192.168.1.70/"
    )
    types = [type(h) for h in authed.handlers]
    assert store_mod._NoRedirectHandler in types
    assert urllib.request.HTTPDigestAuthHandler in types
    assert urllib.request.HTTPBasicAuthHandler in types
    assert urllib.request.HTTPRedirectHandler not in types


def test_store_uses_opener_for_shelly_credentials_only(monkeypatch, tmp_path):
    store_mod = submodule("store")
    opened = []

    class _Opener:
        def open(self, request, timeout=None):
            opened.append({"url": request.full_url, "timeout": timeout})
            if "/rpc/Shelly.GetStatus" in request.full_url:
                return FakeResponse(SHELLY_STATUS)
            if "/rpc/Shelly.GetDeviceInfo" in request.full_url:
                return FakeResponse(SHELLY_INFO)
            return FakeResponse(TASMOTA_STATUS0)

    build_calls = []

    def fake_build_opener(**kwargs):
        build_calls.append(kwargs)
        return _Opener()

    monkeypatch.setattr(store_mod, "_build_opener", fake_build_opener)
    shelly = {**RELAY, "username": "admin", "password": "shelly-pw"}
    tasmota = {**DESK, "password": "tasmota-pw"}
    services = _services(tmp_path, devices=[shelly, tasmota], request_timeout_seconds=9)
    store = store_mod.IoTStore(services)  # production transport, no injected fetcher

    state = store.state("den-relay")
    assert state["reachable"] is True and state["power"] is True
    assert build_calls[0]["username"] == "admin"
    assert build_calls[0]["password"] == "shelly-pw"
    assert build_calls[0]["base_url"] == "http://192.168.1.70/"

    state = store.state("desk-lamp")
    assert state["reachable"] is True and state["power"] is True
    # Tasmota credentials travel as documented query parameters, not opener auth handlers.
    assert build_calls[-1]["username"] == ""
    assert build_calls[-1]["password"] == ""
    assert build_calls[-1]["base_url"] == "http://192.168.1.50/"
    assert all(call["timeout"] == 9.0 for call in opened)
    tasmota_url = opened[-1]["url"]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(tasmota_url).query)
    assert query["password"] == ["tasmota-pw"]
    assert query["user"] == ["admin"]


# ── error mapping and secret hygiene ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("exception", "detail", "reason"),
    [
        (TimeoutError("slow"), "timed out", "timeout"),
        (socket.timeout("slow"), "timed out", "timeout"),
        (ConnectionRefusedError(61, "refused"), "connection refused", "unreachable"),
        (ConnectionResetError(54, "reset"), "connection reset", "unreachable"),
        (socket.gaierror(-2, "unknown"), "name could not be resolved", "unreachable"),
        (urllib.error.URLError(ConnectionRefusedError(61, "refused")), "connection refused", "unreachable"),
        (urllib.error.URLError(TimeoutError("slow")), "timed out", "timeout"),
        (urllib.error.URLError(socket.gaierror(-2, "unknown")), "name could not be resolved", "unreachable"),
        (urllib.error.URLError("opaque transport text"), "network error", "unreachable"),
        (OSError(errno.ECONNREFUSED, "refused"), "connection refused", "unreachable"),
        (OSError(errno.EHOSTUNREACH, "unreachable"), "host unreachable", "unreachable"),
        (OSError(errno.ENETUNREACH, "unreachable"), "host unreachable", "unreachable"),
        (OSError(errno.EIO, "io"), "network error", "unreachable"),
    ],
)
def test_network_error_mapping(tmp_path, exception, detail, reason):
    store_mod = submodule("store")
    fetched = FakeFetcher().on("GET", "/cm?", exception)
    device = {**DESK, "password": "net-secret"}
    store = _store(tmp_path, fetched, devices=[device])
    state = store.state("desk-lamp")
    assert state["reachable"] is False
    assert detail in state["error"]
    assert "net-secret" not in state["error"]
    assert "opaque transport text" not in state["error"]
    with pytest.raises(store_mod.IoTError) as excinfo:
        store.power("desk-lamp", True)
    assert excinfo.value.reason == reason
    assert "net-secret" not in str(excinfo.value)


@pytest.mark.parametrize(
    ("code", "needle", "reason"),
    [
        (401, "HTTP 401", "auth"),
        (403, "HTTP 403", "auth"),
        (404, "HTTP 404", "not_found"),
        (500, "HTTP 500", "http"),
        (418, "HTTP 418", "http"),
    ],
)
def test_http_error_mapping(tmp_path, code, needle, reason):
    store_mod = submodule("store")
    fetched = FakeFetcher().on("GET", "/cm?", _http_error(code))
    device = {**DESK, "username": "admin-user", "password": "http-secret"}
    store = _store(tmp_path, fetched, devices=[device])
    state = store.state("desk-lamp")
    assert state["reachable"] is False
    assert needle in state["error"]
    dumped = json.dumps(state)
    for secret in ("http-secret", "admin-user", "cmnd=State", "http://"):
        assert secret not in dumped
    with pytest.raises(store_mod.IoTError) as excinfo:
        store.power("desk-lamp", True)
    assert excinfo.value.reason == reason
    for secret in ("http-secret", "admin-user", "cmnd=State", "http://"):
        assert secret not in str(excinfo.value)
    if code in (401, 403):
        assert "check username/password" in state["error"]
    if code == 404:
        assert "endpoint not supported" in state["error"]


def test_response_size_limits_and_parse_errors(tmp_path):
    store_mod = submodule("store")

    def state_for(response):
        fetched = FakeFetcher().on("GET", "cmnd=Status%200", response)
        return store_mod.IoTStore(
            _services(tmp_path, devices=[DESK]), fetcher=fetched
        ).state("desk-lamp")

    assert "exceeds" in state_for(FakeResponse(raw=b" " * (256 * 1024 + 1)))["error"]

    prefix = '{"POWER":"ON","pad":"'
    suffix = '"}'
    pad = "x" * (256 * 1024 - len(prefix) - len(suffix))
    exact = (prefix + pad + suffix).encode("utf-8")
    assert len(exact) == 256 * 1024
    state = state_for(FakeResponse(raw=exact))
    assert state["reachable"] is True and state["power"] is True

    assert "empty response" in state_for(FakeResponse(raw=b""))["error"]
    assert "empty response" in state_for(FakeResponse(raw=b"   \n"))["error"]
    assert "non-JSON" in state_for(FakeResponse(raw=b"<html>nope</html>"))["error"]
    assert "non-JSON" in state_for(FakeResponse(raw=b'{"POWER":'))["error"]
    assert "unexpected Tasmota response" in state_for(FakeResponse([1, 2, 3]))["error"]

    # Minimal response object without close() is accepted.
    class _Minimal:
        status = 200

        def read(self, size=-1):
            return json.dumps({"POWER": "ON"}).encode("utf-8")

    fetched = FakeFetcher().on("GET", "cmnd=Status%200", lambda request: _Minimal())
    state = _store(tmp_path, fetched, devices=[DESK]).state("desk-lamp")
    assert state["reachable"] is True and state["power"] is True


def test_tasmota_command_parse_errors(tmp_path):
    store_mod = submodule("store")
    fetched = FakeFetcher().on("GET", "cmnd=Power%20On", FakeResponse([1, 2]))
    store = _store(tmp_path, fetched, devices=[DESK])
    with pytest.raises(store_mod.IoTError) as excinfo:
        store.power("desk-lamp", True)
    assert excinfo.value.reason == "protocol"
    assert "unexpected Tasmota response" in str(excinfo.value)

    fetched = FakeFetcher().on("GET", "cmnd=Power%20On", FakeResponse(raw=b""))
    store = _store(tmp_path, fetched, devices=[DESK])
    with pytest.raises(store_mod.IoTError) as excinfo:
        store.power("desk-lamp", True)
    assert excinfo.value.reason == "protocol"
    assert "empty response" in str(excinfo.value)


# ── URLs, ports, headers, encoding ───────────────────────────────────────────


@pytest.mark.parametrize(
    ("device", "https", "expected"),
    [
        ({**STRIP, "port": 8080}, False, "http://192.168.1.60:8080/json"),
        ({**STRIP, "port": 80}, False, "http://192.168.1.60/json"),
        ({**STRIP, "port": None}, False, "http://192.168.1.60/json"),
        ({**STRIP, "port": None}, True, "https://192.168.1.60/json"),
        ({**STRIP, "port": 443}, True, "https://192.168.1.60/json"),
        ({**STRIP, "port": 8443}, True, "https://192.168.1.60:8443/json"),
    ],
)
def test_url_building_ports_and_https(tmp_path, device, https, expected):
    store_mod = submodule("store")
    fetched = FakeFetcher().on("GET", "/json", {
        "state": {"on": True, "bri": 255, "seg": [{"id": 0, "col": [[1, 2, 3]], "fx": 0}]},
        "info": {"name": "Desk Strip", "ver": "0.15.0"},
        "effects": ["Solid"],
    })
    services = _services(tmp_path, devices=[device], use_https=https)
    state = store_mod.IoTStore(services, fetcher=fetched).state("strip")
    assert state["reachable"] is True
    assert fetched.calls[0]["url"] == expected
    listing = store_mod.IoTStore(services, fetcher=fetched).devices()
    assert listing["devices"][0]["scheme"] == ("https" if https else "http")
    assert listing["devices"][0]["port"] == (device["port"] or (443 if https else 80))


def test_tasmota_auth_query_encoding_and_referer(tmp_path):
    fetched = FakeFetcher().on("GET", "cmnd=Status%200", TASMOTA_STATUS0)
    device = {**DESK, "username": "ad min&x=1", "password": "p@ss word&x=1/+~"}
    store = _store(tmp_path, fetched, devices=[device])
    assert store.state("desk-lamp")["reachable"] is True
    call = fetched.calls[0]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(call["url"]).query)
    assert query["cmnd"] == ["Status 0"]
    assert query["user"] == ["ad min&x=1"]
    assert query["password"] == ["p@ss word&x=1/+~"]
    assert " " not in call["url"]
    assert call["headers"]["referer"] == "http://192.168.1.50/"
    assert call["headers"]["user-agent"].startswith("EvaLocalIoT/0.1")


def test_wled_post_body_is_compact_json_without_referer(tmp_path):
    fetched = FakeFetcher()
    fetched.on("POST", "/json/state", {"success": True})
    fetched.on("GET", "/json", {
        "state": {"on": True, "bri": 128, "seg": [{"id": 0, "col": [[1, 2, 3]], "fx": 0}]},
        "info": {"name": "Desk Strip", "ver": "0.15.0"},
        "effects": ["Solid"],
    })
    store = _store(tmp_path, fetched, devices=[STRIP])
    result = store.color("strip", [255, 0, 128], 2)
    assert result["ok"] is True
    post = next(call for call in fetched.calls if call["method"] == "POST")
    assert post["url"] == "http://192.168.1.60/json/state"
    assert post["headers"]["content-type"] == "application/json"
    assert "referer" not in post["headers"]
    assert post["body"] == '{"seg":[{"id":0,"col":[[255,0,128]],"fx":2}]}'


# ── credentials never echoed (registry, tools, CLI) ──────────────────────────


def test_registry_repr_and_errors_redact_passwords():
    store_mod = submodule("store")
    registry = store_mod.parse_registry([
        {"id": "relay", "kind": "shelly", "host": "192.168.1.70",
         "username": "admin-user", "password": "hide-me-please"},
        {"id": "bad", "kind": "shelly", "host": "8.8.8.8",
         "username": "admin-user", "password": "bad-entry-secret"},
    ])
    assert [d.id for d in registry.devices] == ["relay"]
    assert "hide-me-please" not in repr(registry)
    assert "admin-user" not in repr(registry)
    assert "bad-entry-secret" not in json.dumps(registry.errors)


def test_tools_and_cli_never_echo_credentials(tmp_path, monkeypatch):
    module = load_package()
    tools_mod = submodule("tools")
    fetched = FakeFetcher()
    fetched.on("GET", "cmnd=Status%200", _http_error(401))
    fetched.on("GET", "cmnd=Power%20On", _http_error(401))
    _patch_transport(monkeypatch, fetched)
    device = {**DESK, "username": "admin-user", "password": "tool-secret-pw"}
    services = _services(tmp_path, devices=[device])

    state = tools_mod.state(services, tools_mod.DeviceParams(device_id="desk-lamp"))
    assert isinstance(state, dict) and state["reachable"] is False
    assert "HTTP 401" in state["error"] and "check username/password" in state["error"]
    dumped = json.dumps(state)
    assert "tool-secret-pw" not in dumped and "admin-user" not in dumped

    error = tools_mod.power(services, tools_mod.PowerParams(device_id="desk-lamp", on=True))
    assert isinstance(error, ToolError) and error.details["reason"] == "auth"
    assert "tool-secret-pw" not in error.message and "admin-user" not in error.message

    ctx = _cli_context(services)
    status_cmd = next(
        item.callback for item in module.plugin.extensions
        if getattr(item, "name", None) == "iot status"
    )
    devices_cmd = next(
        item.callback for item in module.plugin.extensions
        if getattr(item, "name", None) == "iot devices"
    )
    status_text = status_cmd(ctx, {}).text
    devices_text = devices_cmd(ctx, {}).text
    for text in (status_text, devices_text):
        assert "tool-secret-pw" not in text and "admin-user" not in text
    assert "(credentials)" in devices_text

    state_cmd = next(
        item.callback for item in module.plugin.extensions
        if getattr(item, "name", None) == "iot state"
    )
    result = state_cmd(ctx, {"device_id": "desk-lamp"})
    assert result.status == 1
    assert "tool-secret-pw" not in result.text and "admin-user" not in result.text


def _cli_context(services):
    from hermes_sdk import CliContext

    return CliContext(plugin_id="local-iot", services=services)


def test_credentialed_device_listing_flags_but_hides(tmp_path):
    store_mod = submodule("store")
    device = {**RELAY, "username": "admin", "password": "pw"}
    listing = store_mod.IoTStore(_services(tmp_path, devices=[device])).devices()
    row = listing["devices"][0]
    assert row["has_credentials"] is True
    assert "pw" not in json.dumps(row).replace("http://", "")
    plain = store_mod.IoTStore(_services(tmp_path, devices=[DESK])).devices()["devices"][0]
    assert plain["has_credentials"] is False
