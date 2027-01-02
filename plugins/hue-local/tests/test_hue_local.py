"""Hue Local plugin: manifest, host guard, secret redaction, v1 shapes, conversions, tools and CLI (offline)."""
from __future__ import annotations

import copy
import json
import socket
import urllib.error

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from hue_local_test_support import ROOT, load_package, submodule

HOST = "192.168.1.23"
USERNAME = "0123456789abcdef0123456789abcdef01234567"
SECRET_MARKER = USERNAME

LIGHTS = {
    "1": {
        "state": {
            "on": True,
            "bri": 203,
            "hue": 10000,
            "sat": 200,
            "ct": 370,
            "xy": [0.3, 0.3],
            "reachable": True,
            "alert": "none",
            "effect": "none",
            "colormode": "ct",
        },
        "type": "Extended color light",
        "name": "Living room",
        "modelid": "LCT001",
        "manufacturername": "Signify",
        "swversion": "1.1",
    },
    "2": {
        "state": {"on": False, "bri": 1, "reachable": False},
        "type": "Dimmable light",
        "name": "Hall",
        "modelid": "LWA001",
    },
    "3": {
        "state": {"on": False, "bri": 254, "reachable": True},
        "type": "On/Off plug-in unit",
        "name": "Lamp plug",
        "modelid": "LOM001",
    },
}

GROUPS = {
    "1": {
        "name": "Living room",
        "lights": ["1", "2"],
        "type": "Room",
        "state": {"all_on": False, "any_on": True},
        "action": {"on": True, "bri": 127},
    },
    "2": {
        "name": "Evening",
        "lights": [],
        "type": "Zone",
        "state": {"all_on": False, "any_on": False},
        "action": {"on": False, "bri": 1},
    },
    "3": {
        "name": "Lit",
        "lights": ["1"],
        "state": {"all_on": True, "any_on": True},
    },
}

_UNSET = object()


class FakeResponse:
    def __init__(self, payload=_UNSET, *, status: int = 200, raw=None) -> None:
        if raw is not None:
            self._body = raw if isinstance(raw, bytes) else str(raw).encode("utf-8")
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
        body = request.data.decode("utf-8") if request.data else None
        self.calls.append(
            {
                "method": method,
                "url": url,
                "body": body,
                "timeout": timeout,
                "headers": {k.lower(): v for k, v in request.header_items()},
            }
        )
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


def _http_error(code: int, url: str = HOST) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "error", {}, None)


class HueSim:
    """Mutable Hue v1 bridge: GET lights/light, PUT state with re-read."""

    def __init__(
        self,
        lights: dict | None = None,
        groups: dict | None = None,
        *,
        put_response: object = None,
        re_read_result: object = None,
        put_error: BaseException | None = None,
        put_status: int | None = None,
    ) -> None:
        self.lights = copy.deepcopy(lights if lights is not None else LIGHTS)
        self.groups = copy.deepcopy(groups if groups is not None else GROUPS)
        self.put_response = put_response
        self.re_read_result = re_read_result
        self.put_error = put_error
        self.put_status = put_status
        self.puts: list[dict] = []
        self.fetcher = FakeFetcher()
        base = f"/api/{USERNAME}"
        self.fetcher.on("PUT", f"{base}/lights/", self._put)
        for light_id in self.lights:
            self.fetcher.on(
                "GET",
                f"{base}/lights/{light_id}",
                self._light_getter(light_id),
            )
        self.fetcher.on("GET", f"{base}/lights", lambda request: self.lights)
        self.fetcher.on("GET", f"{base}/groups", lambda request: self.groups)

    def _light_getter(self, light_id: str):
        def getter(request):
            if self.re_read_result is not None:
                return self.re_read_result
            return self.lights[light_id]

        return getter

    def _put(self, request):
        if self.put_error is not None:
            raise self.put_error
        if self.put_status is not None:
            raise _http_error(self.put_status)
        light_id = request.full_url.rsplit("/lights/", 1)[1].split("/", 1)[0]
        payload = json.loads(request.data.decode("utf-8"))
        self.puts.append({"light_id": light_id, "payload": payload})
        state = self.lights.setdefault(light_id, {"state": {}, "name": "x"}).setdefault("state", {})
        state.update(payload)
        if self.put_response is not None:
            return self.put_response
        return [{"success": {f"/lights/{light_id}/state/{key}": value} for key, value in payload.items()}]


def _fake_services(tmp_path, *, secrets: dict | None = None, **settings):
    base: dict = {}
    base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base, secrets=secrets)


def _services(tmp_path, *, secrets: dict | None = None, **settings):
    return _fake_services(tmp_path, secrets=secrets, **settings).to_services()


def _configured(tmp_path, **overrides):
    settings = {
        "hue_bridge_ip": HOST,
        "hue_username": USERNAME,
        "request_timeout_seconds": 10,
        "dry_run": False,
    }
    settings.update(overrides)
    return settings


def _store(tmp_path, fetcher, *, secrets: dict | None = None, **overrides):
    store_mod = submodule("store")
    return store_mod.HueStore(
        _services(tmp_path, secrets=secrets, **_configured(tmp_path, **overrides)),
        fetcher=fetcher,
    )


def _patch_transport(monkeypatch, fetcher):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "_default_fetch", lambda request, timeout: fetcher(request, timeout))
    return fetcher


def _ctx(services):
    return CliContext(plugin_id="hue-local", services=services)


def _cli_callback(name):
    module = load_package()
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


def _assert_no_secret(payload) -> None:
    text = payload if isinstance(payload, str) else json.dumps(payload, default=str)
    assert SECRET_MARKER not in text


# ── manifest and declarations ────────────────────────────────────────────────


def test_manifest_tools_and_cli_registration():
    module = load_package()
    tools = {tool.name: tool for tool in module.plugin.tools}
    assert sorted(tools) == sorted(["hue_status", "hue_lights", "hue_control", "hue_groups"])
    assert module.TOOLSET == "hue-local"
    for tool in tools.values():
        assert tool.toolset == "hue-local"
        assert tool.description.strip()
        assert tool.summary
        assert tool.emoji

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: hue-local" in text
    assert "label: Hue Local" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    for name in tools:
        assert f"  - {name}" in text
    for key in ("hue_bridge_ip:", "hue_username:", "request_timeout_seconds:", "dry_run:"):
        assert f"  {key}" in text
    provided = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    assert [line.strip()[2:] for line in provided.splitlines() if line.strip().startswith("- ")] == sorted(tools)
    assert "type: secret" in text
    assert "HUE_LOCAL_HUE_USERNAME" in text
    assert "tags:" in text

    cli_names = {
        extension.name
        for extension in module.plugin.extensions
        if type(extension).__name__ == "CliCommand"
    }
    assert {
        "hue",
        "hue status",
        "hue lights",
        "hue control",
        "hue groups",
    } <= cli_names


def test_control_params_schema():
    tools_mod = submodule("tools")
    assert set(tools_mod.ControlParams.model_fields) == {
        "light_id",
        "on",
        "brightness",
        "rgb",
        "color_temp_kelvin",
        "dry_run",
    }
    with pytest.raises(Exception):
        tools_mod.ControlParams(light_id="1", brightness=50, extra_field=True)
    with pytest.raises(Exception):
        tools_mod.ControlParams(light_id="1", rgb=[1, 2])
    # Range validation happens in the handler so it returns ToolError, not a schema error.
    parsed = tools_mod.ControlParams(light_id="1", brightness=150, color_temp_kelvin=9999, rgb=[256, 0, 0])
    assert parsed.brightness == 150


# ── host guard ───────────────────────────────────────────────────────────────


ACCEPTED_HOSTS = [
    ("10.0.0.1", "10.0.0.1"),
    ("10.255.255.254", "10.255.255.254"),
    ("172.16.0.1", "172.16.0.1"),
    ("172.31.255.254", "172.31.255.254"),
    ("192.168.0.1", "192.168.0.1"),
    ("192.168.1.23", "192.168.1.23"),
    ("127.0.0.1", "127.0.0.1"),
    ("169.254.1.1", "169.254.1.1"),
    ("localhost", "localhost"),
    ("LOCALHOST", "localhost"),
    ("hue.local", "hue.local"),
    ("bridge-1.local.", "bridge-1.local"),
    ("hue.localhost", "hue.localhost"),
    (" 192.168.1.23 ", "192.168.1.23"),
]

REJECTED_HOSTS = [
    "8.8.8.8",
    "1.1.1.1",
    "172.15.255.255",
    "172.32.0.1",
    "192.169.0.1",
    "11.0.0.1",
    "::1",
    "fe80::1",
    "2001:db8::1",
    "http://192.168.1.23",
    "https://hue.local",
    "192.168.1.23:80",
    "192.168.1.23/api",
    "192.168.1.23?x=1",
    "evil.com",
    "hue.local.evil.com",
    "hue.evil.com",
    "3232235799",
    "0x0a000001",
    "192.168.001.023",
    "",
    "   ",
    "192.168.1.23,8.8.8.8",
    "hue..local",
    "-bad.local",
    "bad_host.local",
    "user@192.168.1.23",
]


@pytest.mark.parametrize("raw,expected", ACCEPTED_HOSTS)
def test_validate_host_accepts_private_local(raw, expected):
    store_mod = submodule("store")
    assert store_mod.validate_host(raw) == expected


@pytest.mark.parametrize("raw", REJECTED_HOSTS)
def test_validate_host_rejects_everything_else(raw):
    store_mod = submodule("store")
    with pytest.raises(store_mod.HueError) as excinfo:
        store_mod.validate_host(raw)
    assert excinfo.value.reason == "unsafe_host"


def test_validate_host_rejects_non_strings():
    store_mod = submodule("store")
    for raw in (None, 192, ["192.168.1.1"]):
        with pytest.raises(store_mod.HueError):
            store_mod.validate_host(raw)


# ── status and secret redaction ──────────────────────────────────────────────


def test_status_unconfigured_defaults(tmp_path):
    store_mod = submodule("store")
    result = store_mod.HueStore(_services(tmp_path), fetcher=FakeFetcher()).status()
    assert result["bridge_configured"] is False
    assert result["host_configured"] is False
    assert result["bridge_ip"] is None
    assert result["username_configured"] is False
    assert result["username_source"] == "none"
    assert result["request_timeout_seconds"] == 10
    assert result["dry_run"] is False
    assert result["config_error"] is None
    assert "hue_bridge_ip" in result["note"]
    guard = result["guard"]
    assert guard["policy"] == "private-network-only"
    assert "192.168.0.0/16" in guard["accepted_hosts"]
    assert guard["redirects"] == "refused"
    assert guard["override_setting"] is None
    discovery = result["discovery"]
    assert discovery["url"] == "https://discovery.meethue.com/"
    assert discovery["auto_trusted"] is False
    assert discovery["used"] is False
    assert "HTTP 200" in discovery["note"]
    _assert_no_secret(result)


def test_status_configured_never_exposes_username(tmp_path):
    store_mod = submodule("store")
    fetcher = FakeFetcher()  # no routes: any network call fails the test
    store = _store(tmp_path, fetcher)
    result = store.status()
    assert result["bridge_configured"] is True
    assert result["host_configured"] is True
    assert result["bridge_ip"] == HOST
    assert result["username_configured"] is True
    assert result["username_source"] == "settings"
    assert result["config_error"] is None
    assert result["note"] is None
    assert fetcher.calls == []
    _assert_no_secret(result)


def test_username_read_from_profile_env_secret(tmp_path):
    store_mod = submodule("store")
    services = _services(
        tmp_path,
        secrets={"HUE_LOCAL_HUE_USERNAME": USERNAME},
        hue_bridge_ip=HOST,
    )
    result = store_mod.HueStore(services, fetcher=FakeFetcher()).status()
    assert result["bridge_configured"] is True
    assert result["username_configured"] is True
    assert result["username_source"] == "env"
    _assert_no_secret(result)


def test_username_read_from_process_env(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setenv("HUE_LOCAL_HUE_USERNAME", USERNAME)
    services = _services(tmp_path, hue_bridge_ip=HOST)
    result = store_mod.HueStore(services, fetcher=FakeFetcher()).status()
    assert result["bridge_configured"] is True
    assert result["username_source"] == "env"
    _assert_no_secret(result)


def test_status_invalid_public_host_is_reported_not_used(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, hue_bridge_ip="8.8.8.8", hue_username=USERNAME)
    result = store_mod.HueStore(services, fetcher=FakeFetcher()).status()
    assert result["bridge_configured"] is False
    assert result["bridge_ip"] is None
    assert "private/local range" in result["config_error"]
    assert result["username_configured"] is True


def test_status_url_shaped_host_does_not_echo_value(tmp_path):
    store_mod = submodule("store")
    raw = "http://192.168.1.23/api/secretpath"
    services = _services(tmp_path, hue_bridge_ip=raw)
    result = store_mod.HueStore(services, fetcher=FakeFetcher()).status()
    assert result["bridge_configured"] is False
    assert result["config_error"]
    assert "http://" not in result["config_error"]
    assert "secretpath" not in json.dumps(result)


def test_status_invalid_username_token_is_not_echoed(tmp_path):
    store_mod = submodule("store")
    bad = "../not a valid username!"
    result = store_mod.HueStore(
        _services(tmp_path, hue_bridge_ip=HOST, hue_username=bad), fetcher=FakeFetcher()
    ).status()
    assert result["bridge_configured"] is False
    assert "not a valid Hue v1 API username token" in result["config_error"]
    assert bad not in json.dumps(result)
    assert "not a valid username" not in json.dumps(result)


def test_status_timeout_clamped_and_dry_run_parsed(tmp_path):
    store_mod = submodule("store")
    high = store_mod.HueStore(
        _services(tmp_path, request_timeout_seconds=999, dry_run="true"), fetcher=FakeFetcher()
    ).status()
    assert high["request_timeout_seconds"] == 30
    assert high["dry_run"] is True
    low = store_mod.HueStore(
        _services(tmp_path, request_timeout_seconds=0), fetcher=FakeFetcher()
    ).status()
    assert low["request_timeout_seconds"] == 1
    bad = store_mod.HueStore(
        _services(tmp_path, request_timeout_seconds="not-a-number"), fetcher=FakeFetcher()
    ).status()
    assert bad["request_timeout_seconds"] == 10


# ── lights ───────────────────────────────────────────────────────────────────


def test_lights_normalized_shape(tmp_path):
    sim = HueSim()
    store = _store(tmp_path, sim.fetcher)
    result = store.lights()
    assert result["bridge"] == HOST
    assert result["count"] == 3
    rows = {row["id"]: row for row in result["lights"]}
    assert [row["id"] for row in result["lights"]] == ["1", "2", "3"]
    assert rows["1"] == {
        "id": "1",
        "name": "Living room",
        "on": True,
        "reachable": True,
        "brightness_pct": 80,
        "type": "Extended color light",
        "model": "LCT001",
    }
    assert rows["2"] == {
        "id": "2",
        "name": "Hall",
        "on": False,
        "reachable": False,
        "brightness_pct": 0,
        "type": "Dimmable light",
        "model": "LWA001",
    }
    assert rows["3"]["brightness_pct"] == 100
    assert rows["3"]["on"] is False
    assert rows["3"]["reachable"] is True
    for row in result["lights"]:
        assert "bri" not in row and "hue" not in row and "sat" not in row
    call = sim.fetcher.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == f"http://{HOST}/api/{USERNAME}/lights"
    assert call["timeout"] == 10.0
    assert "evahuelocal" in call["headers"]["user-agent"].lower()
    assert call["headers"]["accept"] == "application/json"
    _assert_no_secret(result)


def test_lights_requires_configuration(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    fetcher = _patch_transport(monkeypatch, FakeFetcher())
    result = tools_mod.lights(_services(tmp_path))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "not_configured"
    assert "hue_bridge_ip" in result.message

    result = tools_mod.lights(_services(tmp_path, hue_bridge_ip=HOST))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "not_configured"
    assert "hue_username" in result.message


def test_tools_lights_uses_default_transport(tmp_path, monkeypatch):
    sim = HueSim()
    _patch_transport(monkeypatch, sim.fetcher)
    tools_mod = submodule("tools")
    result = tools_mod.lights(_services(tmp_path, **_configured(tmp_path)))
    assert not isinstance(result, ToolError)
    assert result["count"] == 3
    assert len(sim.fetcher.calls) == 1


def test_lights_missing_state_fields_are_tolerated(tmp_path):
    sim = HueSim({"5": {"name": "Odd", "state": {"on": True}, "type": "Dimmable light"}})
    result = _store(tmp_path, sim.fetcher).lights()
    row = result["lights"][0]
    assert row == {"id": "5", "name": "Odd", "on": True, "reachable": None, "type": "Dimmable light"}


def test_lights_lists_unauthorized_envelope_maps_to_auth(tmp_path):
    fetcher = FakeFetcher().on(
        "GET",
        f"/api/{USERNAME}/lights",
        [{"error": {"type": 1, "address": "/", "description": "unauthorized user"}}],
    )
    store_mod = submodule("store")
    with pytest.raises(store_mod.HueError) as excinfo:
        _store(tmp_path, fetcher).lights()
    assert excinfo.value.reason == "auth"
    assert "unauthorized user" in str(excinfo.value)
    _assert_no_secret(str(excinfo.value))


def test_lights_error_description_redacts_username(tmp_path):
    fetcher = FakeFetcher().on(
        "GET",
        f"/api/{USERNAME}/lights",
        [{"error": {"type": 1, "address": "/", "description": f"bad user {USERNAME} rejected"}}],
    )
    store_mod = submodule("store")
    with pytest.raises(store_mod.HueError) as excinfo:
        _store(tmp_path, fetcher).lights()
    message = str(excinfo.value)
    assert USERNAME not in message
    assert "[redacted]" in message
    assert "rejected" in message


@pytest.mark.parametrize(
    "error,reason",
    [
        (_http_error(401), "auth"),
        (_http_error(403), "auth"),
        (_http_error(404), "not_found"),
        (_http_error(301), "redirect"),
        (_http_error(302), "redirect"),
        (_http_error(500), "http"),
        (urllib.error.URLError(ConnectionRefusedError()), "unreachable"),
        (urllib.error.URLError(socket.gaierror("nope")), "unreachable"),
        (TimeoutError("slow"), "timeout"),
        (socket.timeout("slow"), "timeout"),
        (OSError(65, "host unreachable"), "unreachable"),
    ],
)
def test_lights_transport_errors_map_to_reasons(tmp_path, error, reason):
    fetcher = FakeFetcher().on("GET", f"/api/{USERNAME}/lights", error)
    store_mod = submodule("store")
    with pytest.raises(store_mod.HueError) as excinfo:
        _store(tmp_path, fetcher).lights()
    assert excinfo.value.reason == reason
    _assert_no_secret(str(excinfo.value))
    assert "http://" not in str(excinfo.value)


def test_lights_protocol_errors(tmp_path):
    store_mod = submodule("store")
    cases = [
        FakeResponse(raw=b"not json"),
        FakeResponse(raw=b""),
        FakeResponse(raw=b"{}" + b" " * (store_mod.MAX_BODY_BYTES + 10)),
        FakeResponse(["not", "a", "dict"]),
        FakeResponse({"error": {"description": "boom"}}),
    ]
    expected = ["protocol", "protocol", "protocol", "protocol", "bridge_error"]
    for response, reason in zip(cases, expected):
        fetcher = FakeFetcher().on("GET", f"/api/{USERNAME}/lights", response)
        with pytest.raises(store_mod.HueError) as excinfo:
            _store(tmp_path, fetcher).lights()
        assert excinfo.value.reason == reason
        _assert_no_secret(str(excinfo.value))


def test_redirect_handler_refuses_redirects():
    store_mod = submodule("store")
    handler = store_mod._NoRedirectHandler()
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        handler.redirect_request(None, None, 302, "Found", {}, "http://8.8.8.8/")
    assert excinfo.value.code == 302


def test_default_fetch_uses_opener_and_timeout(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    class FakeOpener:
        def open(self, request, timeout):
            captured["url"] = request.full_url
            captured["timeout"] = timeout
            return FakeResponse(LIGHTS)

    monkeypatch.setattr(store_mod, "_build_opener", lambda: FakeOpener())
    sim = HueSim()
    services = _services(tmp_path, **_configured(tmp_path))
    result = store_mod.HueStore(services).lights()
    assert result["count"] == 3
    assert captured == {"url": f"http://{HOST}/api/{USERNAME}/lights", "timeout": 10.0}


# ── groups ───────────────────────────────────────────────────────────────────


def test_groups_normalized_shape(tmp_path):
    sim = HueSim()
    result = _store(tmp_path, sim.fetcher).groups()
    assert result["bridge"] == HOST
    assert result["count"] == 3
    rows = {row["id"]: row for row in result["groups"]}
    assert rows["1"] == {
        "id": "1",
        "name": "Living room",
        "lights": ["1", "2"],
        "on": True,
        "brightness_pct": 50,
    }
    assert rows["2"] == {
        "id": "2",
        "name": "Evening",
        "lights": [],
        "on": False,
        "brightness_pct": 0,
    }
    assert rows["3"] == {"id": "3", "name": "Lit", "lights": ["1"], "on": True}
    assert sim.fetcher.calls[0]["url"] == f"http://{HOST}/api/{USERNAME}/groups"
    _assert_no_secret(result)


def test_groups_tool_errors(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    unreachable = FakeFetcher().on(
        "GET", f"/api/{USERNAME}/groups", urllib.error.URLError(ConnectionRefusedError())
    )
    _patch_transport(monkeypatch, unreachable)
    result = tools_mod.groups(_services(tmp_path, **_configured(tmp_path)))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "unreachable"
    _assert_no_secret(result.message)

    result = tools_mod.groups(_services(tmp_path))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "not_configured"


# ── conversions ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "pct,bri",
    [(0, 0), (1, 3), (10, 25), (25, 64), (50, 127), (99, 251), (100, 254)],
)
def test_pct_to_bri(pct, bri):
    store_mod = submodule("store")
    assert store_mod.pct_to_bri(pct) == bri
    assert store_mod.bri_to_pct(bri) == pct


@pytest.mark.parametrize("bri,pct", [(0, 0), (1, 0), (127, 50), (203, 80), (254, 100)])
def test_bri_to_pct(bri, pct):
    store_mod = submodule("store")
    assert store_mod.bri_to_pct(bri) == pct
    assert store_mod.bri_to_pct(None) is None
    assert store_mod.bri_to_pct(True) is None


@pytest.mark.parametrize(
    "rgb,expected",
    [
        ((255, 0, 0), (0.64, 0.33)),
        ((0, 255, 0), (0.30, 0.60)),
        ((0, 0, 255), (0.15, 0.06)),
        ((255, 255, 255), (0.3127, 0.3290)),
        ((0, 0, 0), (0.3127, 0.3290)),
        ((128, 128, 128), (0.3127, 0.3290)),
    ],
)
def test_rgb_to_xy_primaries_and_white(rgb, expected):
    store_mod = submodule("store")
    x, y = store_mod.rgb_to_xy(rgb)
    assert abs(x - expected[0]) <= 0.002, (rgb, x, y)
    assert abs(y - expected[1]) <= 0.002, (rgb, x, y)
    assert 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0


def test_rgb_to_xy_properties():
    store_mod = submodule("store")
    # Equal channels stay on the white point; out-of-range channels clamp.
    assert store_mod.rgb_to_xy([10, 10, 10]) == store_mod.rgb_to_xy([200, 200, 200])
    assert store_mod.rgb_to_xy([300, -5, 0]) == store_mod.rgb_to_xy([255, 0, 0])
    # Linear segment (<= 0.04045): dark red stays red-ish, not white.
    x, y = store_mod.rgb_to_xy([1, 0, 0])
    assert x > 0.6 and y < 0.35


@pytest.mark.parametrize(
    "kelvin,mired",
    [(2000, 500), (2700, 370), (4000, 250), (6500, 154), (6535, 153)],
)
def test_kelvin_to_mired(kelvin, mired):
    store_mod = submodule("store")
    assert store_mod.kelvin_to_mired(kelvin) == mired


@pytest.mark.parametrize("bad", [1999, 6536, 0, -10, True, "2700", float("nan"), float("inf")])
def test_kelvin_to_mired_rejects_out_of_range(bad):
    store_mod = submodule("store")
    with pytest.raises(store_mod.HueError) as excinfo:
        store_mod.kelvin_to_mired(bad)
    assert excinfo.value.reason == "invalid_args"


# ── control ──────────────────────────────────────────────────────────────────


def test_control_on_and_brightness_put_and_reread(tmp_path):
    sim = HueSim()
    store_mod = submodule("store")
    result = _store(tmp_path, sim.fetcher).control("1", on=False, brightness=50)
    assert result["ok"] is True
    assert result["dry_run"] is False
    assert result["sent"] is True
    assert result["light_id"] == "1"
    assert result["requested"] == {"on": False, "brightness": 50, "bri": 127}
    assert result["applied"] == {"on": False, "bri": 127}
    assert sim.puts == [{"light_id": "1", "payload": {"on": False, "bri": 127}}]
    assert result["light"]["on"] is False
    assert result["light"]["brightness_pct"] == 50
    assert [c["method"] for c in sim.fetcher.calls] == ["PUT", "GET"]
    put_call = sim.fetcher.calls[0]
    assert put_call["url"] == f"http://{HOST}/api/{USERNAME}/lights/1/state"
    assert put_call["headers"]["content-type"] == "application/json"
    assert json.loads(put_call["body"]) == {"on": False, "bri": 127}
    assert result["bridge"] == HOST
    _assert_no_secret(result)


def test_control_rgb_sends_xy(tmp_path):
    sim = HueSim()
    result = _store(tmp_path, sim.fetcher).control("1", rgb=[255, 0, 0])
    put = sim.puts[0]["payload"]
    assert list(put) == ["xy"]
    assert abs(put["xy"][0] - 0.64) <= 0.002
    assert abs(put["xy"][1] - 0.33) <= 0.002
    assert result["requested"]["rgb"] == [255, 0, 0]
    assert result["requested"]["xy"] == put["xy"]
    assert result["applied"] == {"xy": put["xy"]}
    assert sim.lights["1"]["state"]["xy"] == put["xy"]


def test_control_color_temp_and_on_together(tmp_path):
    sim = HueSim()
    result = _store(tmp_path, sim.fetcher).control("1", on=True, color_temp_kelvin=2700)
    assert sim.puts[0]["payload"] == {"on": True, "ct": 370}
    assert result["requested"]["color_temp_kelvin"] == 2700
    assert result["requested"]["ct"] == 370
    assert result["applied"] == {"on": True, "ct": 370}


def test_control_dry_run_setting_and_override(tmp_path):
    store_mod = submodule("store")
    sim = HueSim()
    dry_store = _store(tmp_path, sim.fetcher, dry_run=True)
    result = dry_store.control("1", on=True, brightness=25)
    assert result["ok"] is True and result["dry_run"] is True and result["sent"] is False
    assert result["payload"] == {"on": True, "bri": 64}
    assert result["requested"] == {"on": True, "brightness": 25, "bri": 64}
    assert sim.fetcher.calls == []
    assert "dry_run" in result["note"]

    live_store = _store(tmp_path, sim.fetcher, dry_run=False)
    preview = live_store.control("1", on=True, dry_run=True)
    assert preview["dry_run"] is True and sim.fetcher.calls == []
    sent = dry_store.control("1", on=True, dry_run=False)
    assert sent["dry_run"] is False and sent["sent"] is True
    assert len(sim.puts) == 1


def test_control_requires_an_action_and_valid_values(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    sim = HueSim()
    _patch_transport(monkeypatch, sim.fetcher)
    services = _services(tmp_path, **_configured(tmp_path))

    no_action = tools_mod.control(services, tools_mod.ControlParams(light_id="1"))
    assert isinstance(no_action, ToolError)
    assert no_action.details["reason"] == "invalid_args"
    assert "At least one" in no_action.message

    bad_brightness = tools_mod.control(services, tools_mod.ControlParams(light_id="1", brightness=150))
    assert isinstance(bad_brightness, ToolError)
    assert bad_brightness.details["reason"] == "invalid_args"

    bad_rgb = tools_mod.control(services, tools_mod.ControlParams(light_id="1", rgb=[256, 0, 0]))
    assert isinstance(bad_rgb, ToolError)
    assert bad_rgb.details["reason"] == "invalid_args"

    both = tools_mod.control(
        services,
        tools_mod.ControlParams(light_id="1", rgb=[1, 2, 3], color_temp_kelvin=3000),
    )
    assert isinstance(both, ToolError)
    assert "cannot be combined" in both.message

    bad_kelvin = tools_mod.control(
        services, tools_mod.ControlParams(light_id="1", color_temp_kelvin=1999)
    )
    assert isinstance(bad_kelvin, ToolError)
    assert bad_kelvin.details["reason"] == "invalid_args"

    for bad_id in ("", "abc", "0", "65536", "-1", "1/../2", "1,2"):
        result = tools_mod.control(services, tools_mod.ControlParams(light_id=bad_id, on=True))
        assert isinstance(result, ToolError), bad_id
        assert result.details["reason"] == "invalid_args"
        _assert_no_secret(result.message)
    assert sim.fetcher.calls == []


def test_control_error_envelope_is_redacted(tmp_path):
    sim = HueSim(
        put_response=[
            {
                "error": {
                    "type": 7,
                    "address": "/lights/1/state/bri",
                    "description": f"invalid value for {USERNAME}, bri",
                }
            }
        ]
    )
    store_mod = submodule("store")
    with pytest.raises(store_mod.HueError) as excinfo:
        _store(tmp_path, sim.fetcher).control("1", brightness=50)
    assert excinfo.value.reason == "bridge_error"
    message = str(excinfo.value)
    assert "invalid value" in message and "[redacted]" in message
    assert USERNAME not in message
    assert len(sim.puts) == 1  # no re-read GET after an error


def test_control_success_envelope_required(tmp_path):
    store_mod = submodule("store")
    for payload, reason in (
        ([], "protocol"),
        ({}, "protocol"),
        ([{"unknown": True}], "protocol"),
        (["nope"], "protocol"),
        ([{"error": {"description": "denied"}}], "bridge_error"),
    ):
        sim = HueSim(put_response=payload)
        with pytest.raises(store_mod.HueError) as excinfo:
            _store(tmp_path, sim.fetcher).control("1", on=True)
        assert excinfo.value.reason == reason


def test_control_re_read_failure_is_warning_not_failure(tmp_path):
    sim = HueSim(re_read_result=FakeResponse(status=500))
    result = _store(tmp_path, sim.fetcher).control("1", on=True)
    assert result["ok"] is True
    assert result["sent"] is True
    assert result["light"] is None
    assert "re-read failed" in result["warning"]
    assert "HTTP 500" in result["warning"]
    _assert_no_secret(result)


def test_control_put_transport_errors(tmp_path):
    store_mod = submodule("store")
    sim = HueSim(put_status=403)
    with pytest.raises(store_mod.HueError) as excinfo:
        _store(tmp_path, sim.fetcher).control("1", on=True)
    assert excinfo.value.reason == "auth"
    _assert_no_secret(str(excinfo.value))

    sim = HueSim(put_error=urllib.error.URLError(TimeoutError("slow")))
    with pytest.raises(store_mod.HueError) as excinfo:
        _store(tmp_path, sim.fetcher).control("1", on=True)
    assert excinfo.value.reason == "timeout"


def test_control_tool_returns_tool_error_for_bridge_unreachable(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    sim = HueSim(put_error=urllib.error.URLError(ConnectionRefusedError()))
    _patch_transport(monkeypatch, sim.fetcher)
    result = tools_mod.control(
        _services(tmp_path, **_configured(tmp_path)),
        tools_mod.ControlParams(light_id="1", on=True),
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "unreachable"
    assert "could not reach Hue bridge" in result.message
    _assert_no_secret(result.message)


def test_control_tool_returns_tool_error_when_not_configured(tmp_path):
    tools_mod = submodule("tools")
    result = tools_mod.control(
        _services(tmp_path), tools_mod.ControlParams(light_id="1", on=True)
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "not_configured"


def test_status_tool_never_raises(tmp_path):
    tools_mod = submodule("tools")

    class BrokenSettings:
        def get(self, key, default=None):
            raise RuntimeError("boom")

    class BrokenServices:
        settings = BrokenSettings()

    result = tools_mod.status(BrokenServices())
    assert result["bridge_configured"] is False


# ── CLI ──────────────────────────────────────────────────────────────────────


def test_cli_root_help(tmp_path):
    module = load_package()
    host = TestHost(module.plugin, services=_fake_services(tmp_path), plugin_id="hue-local")
    with host:
        result = host.run_command("hue", [])
    assert result.status == 0
    assert "eva hue status" in result.text
    assert "eva hue control" in result.text


def test_cli_status_and_lights(tmp_path, monkeypatch):
    module = load_package()
    sim = HueSim()
    _patch_transport(monkeypatch, sim.fetcher)
    host = TestHost(
        module.plugin,
        services=_fake_services(tmp_path, **_configured(tmp_path)),
        plugin_id="hue-local",
    )
    with host:
        status = host.run_command("hue status", [])
        assert status.status == 0
        assert "bridge configured" in status.text
        assert "private/local hosts only" in status.text
        assert "Discovery:" in status.text
        _assert_no_secret(status.text)

        status_json = host.run_command("hue status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["bridge_configured"] is True
        _assert_no_secret(status_json.text)

        lights = host.run_command("hue lights", [])
        assert lights.status == 0
        assert "Lights: 3" in lights.text
        assert "Living room" in lights.text
        assert "brightness 80%" in lights.text
        _assert_no_secret(lights.text)

        lights_json = host.run_command("hue lights", ["--json"])
        assert lights_json.status == 0
        assert json.loads(lights_json.text)["count"] == 3

        groups = host.run_command("hue groups", [])
        assert groups.status == 0
        assert "Groups: 3" in groups.text
        assert "lights 1,2" in groups.text

        groups_json = host.run_command("hue groups", ["--json"])
        assert json.loads(groups_json.text)["groups"][0]["on"] is True


def test_cli_control_actions_and_errors(tmp_path, monkeypatch):
    module = load_package()
    sim = HueSim()
    _patch_transport(monkeypatch, sim.fetcher)
    host = TestHost(
        module.plugin,
        services=_fake_services(tmp_path, **_configured(tmp_path)),
        plugin_id="hue-local",
    )
    with host:
        result = host.run_command("hue control", ["1", "--on", "off", "--brightness", "50", "--json"])
        assert result.status == 0
        payload = json.loads(result.text)
        assert payload["ok"] is True
        assert payload["applied"] == {"on": False, "bri": 127}
        _assert_no_secret(result.text)

        text_result = host.run_command("hue control", ["1", "--on", "on", "--rgb", "255,128,0"])
        assert text_result.status == 0
        assert "✓ light 1 updated" in text_result.text
        assert "xy" in text_result.text

        dry = host.run_command(
            "hue control", ["1", "--color-temp-kelvin", "2700", "--dry-run", "--json"]
        )
        assert dry.status == 0
        dry_payload = json.loads(dry.text)
        assert dry_payload["dry_run"] is True
        assert dry_payload["payload"] == {"ct": 370}

        bad_rgb = host.run_command("hue control", ["1", "--rgb", "255,0"])
        assert bad_rgb.status == 1
        assert bad_rgb.text.startswith("✗")

        bad_kelvin = host.run_command("hue control", ["1", "--color-temp-kelvin", "1999"])
        assert bad_kelvin.status == 1
        assert bad_kelvin.text.startswith("✗")
        assert "2000" in bad_kelvin.text

        no_action = host.run_command("hue control", ["1"])
        assert no_action.status == 1
        assert no_action.text.startswith("✗")


def test_cli_errors_are_exit_one_and_redacted(tmp_path, monkeypatch):
    module = load_package()
    sim = HueSim(
        put_response=[
            {"error": {"type": 1, "description": f"unauthorized for {USERNAME}"}}
        ]
    )
    _patch_transport(monkeypatch, sim.fetcher)
    host = TestHost(
        module.plugin,
        services=_fake_services(tmp_path, **_configured(tmp_path)),
        plugin_id="hue-local",
    )
    with host:
        result = host.run_command("hue control", ["1", "--on", "on"])
        assert result.status == 1
        assert result.text.startswith("✗")
        assert "[redacted]" in result.text
        _assert_no_secret(result.text)

    failing = FakeFetcher().on(
        "GET", f"/api/{USERNAME}/lights", urllib.error.URLError(ConnectionRefusedError())
    )
    _patch_transport(monkeypatch, failing)
    host2 = TestHost(
        module.plugin,
        services=_fake_services(tmp_path, **_configured(tmp_path)),
        plugin_id="hue-local",
    )
    with host2:
        result = host2.run_command("hue lights", ["--json"])
        assert result.status == 1
        assert result.text.startswith("✗")
        assert "unreachable" in result.text or "could not reach" in result.text
        _assert_no_secret(result.text)

    host3 = TestHost(module.plugin, services=_fake_services(tmp_path), plugin_id="hue-local")
    with host3:
        result = host3.run_command("hue lights", [])
        assert result.status == 1
        assert result.text.startswith("✗")
        assert "hue_bridge_ip" in result.text


def test_cli_status_unconfigured(tmp_path):
    module = load_package()
    host = TestHost(module.plugin, services=_fake_services(tmp_path), plugin_id="hue-local")
    with host:
        result = host.run_command("hue status", ["--json"])
    assert result.status == 0
    payload = json.loads(result.text)
    assert payload["bridge_configured"] is False


def test_cli_direct_context_handlers(tmp_path, monkeypatch):
    """Exercise the registered callbacks directly with a CliContext."""
    load_package()
    sim = HueSim()
    _patch_transport(monkeypatch, sim.fetcher)
    services = _services(tmp_path, **_configured(tmp_path))
    ctx = _ctx(services)
    status = _cli_callback("hue status")(ctx, {})
    assert status.status == 0
    assert "bridge configured" in status.text
    root = _cli_callback("hue")(ctx, {})
    assert root.status == 0
    lights = _cli_callback("hue lights")(ctx, {"json": True})
    assert lights.status == 0
    assert json.loads(lights.text)["count"] == 3
    groups = _cli_callback("hue groups")(ctx, {"json": True})
    assert json.loads(groups.text)["count"] == 3
    control = _cli_callback("hue control")(ctx, {"light_id": "1", "on": "on", "json": True})
    assert control.status == 0
    assert json.loads(control.text)["applied"] == {"on": True}
    bad = _cli_callback("hue control")(ctx, {"light_id": "1", "rgb": "x,y,z"})
    assert bad.status == 1
    assert bad.text.startswith("✗")
