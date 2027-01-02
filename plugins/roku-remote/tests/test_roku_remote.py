"""Roku Remote: manifest, host guard, registry, ECP endpoints, tools and CLI (offline)."""
from __future__ import annotations

import ast
import errno
import json
import socket
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from roku_remote_test_support import ROOT, load_package, submodule

ROKU = {"id": "living-room", "name": "Living Room TV", "host": "192.168.1.60", "port": 8060}
BEDROOM = {"id": "bedroom", "name": "Bedroom TV", "host": "192.168.1.61"}

DEVICE_INFO_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<device-info>
  <udn>015e5108-9000-1046-8035-b0a737964dfb</udn>
  <serial-number>X00000LIVING</serial-number>
  <device-id>X00000LIVING</device-id>
  <vendor-name>Roku</vendor-name>
  <model-number>3810X</model-number>
  <model-name>Roku Streaming Stick+</model-name>
  <model-region>US</model-region>
  <is-tv>false</is-tv>
  <network-type>wifi</network-type>
  <friendly-device-name>Living Room Roku</friendly-device-name>
  <user-device-name>Living Room</user-device-name>
  <software-version>14.1.0</software-version>
  <software-build>1410</software-build>
  <power-mode>PowerOn</power-mode>
  <supports-tv-power-control>false</supports-tv-power-control>
  <supports-audio-volume-control>false</supports-audio-volume-control>
</device-info>
"""

APPS_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<apps>
  <app id="12" type="appl" version="3.1.0">Netflix</app>
  <app id="2213" type="appl" version="2.0.0">YouTube</app>
  <app id="dev" type="appl" version="1.0">Preview</app>
  <app id="8378">Roku Channel</app>
</apps>
"""

_UNSET = object()


class FakeResponse:
    def __init__(self, payload=_UNSET, *, status: int = 200, raw=None) -> None:
        if raw is not None:
            self._body = raw if isinstance(raw, (bytes, bytearray)) else str(raw).encode("utf-8")
        elif payload is _UNSET:
            self._body = b""
        else:
            self._body = str(payload).encode("utf-8")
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


def _http_error(code: int, url: str = "http://192.168.1.60:8060/") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "error", {}, None)


def _services(tmp_path, devices=None, **settings):
    base = {"devices": json.dumps(devices if devices is not None else [ROKU, BEDROOM])}
    base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base).to_services()


def _fake_services(tmp_path, devices=None, **settings):
    base = {"devices": json.dumps(devices if devices is not None else [ROKU, BEDROOM])}
    base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base)


def _store(tmp_path, fetcher, devices=None, **settings):
    store_mod = submodule("store")
    return store_mod.RokuStore(
        _services(tmp_path, devices=devices, **settings), fetcher=fetcher
    )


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
    return CliContext(plugin_id="roku-remote", services=services)


# ── manifest and declarations ────────────────────────────────────────────────


def test_manifest_tools_and_cli_registration():
    module = load_package()
    tools = {tool.name: tool for tool in module.plugin.tools}
    assert sorted(tools) == sorted([
        "roku_status", "roku_devices", "roku_apps", "roku_launch", "roku_key", "roku_search",
    ])
    assert module.TOOLSET == "roku-remote"
    for tool in tools.values():
        assert tool.toolset == "roku-remote"
        assert tool.description.strip()
        assert tool.summary
        assert tool.emoji

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in tools:
        assert f"  - {name}" in text
    for expected in (
        "name: roku-remote",
        "label: Roku Remote",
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
        "roku", "roku status", "roku devices", "roku apps", "roku launch", "roku key",
        "roku search",
    } <= cli_names


def test_tool_arguments_never_include_host_url_or_path():
    tools_mod = submodule("tools")
    assert set(tools_mod.DevicesParams.model_fields) == {"probe"}
    assert set(tools_mod.DeviceParams.model_fields) == {"device_id"}
    assert set(tools_mod.LaunchParams.model_fields) == {"device_id", "app_id", "app_name"}
    assert set(tools_mod.KeyParams.model_fields) == {"device_id", "key"}
    assert set(tools_mod.SearchParams.model_fields) == {"device_id", "query", "search_type"}


def test_production_modules_import_stdlib_only():
    allowed = {
        "__future__", "ast", "dataclasses", "difflib", "errno", "ipaddress", "json", "math",
        "re", "socket", "typing", "urllib", "xml", "hermes_sdk", "pydantic",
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
        ("192.168.1.60", "192.168.1.60"),
        ("127.0.0.1", "127.0.0.1"),
        ("127.255.255.254", "127.255.255.254"),
        ("169.254.1.1", "169.254.1.1"),
        ("localhost", "localhost"),
        ("foo.localhost", "foo.localhost"),
        ("roku.local", "roku.local"),
        ("Living-Room.LOCAL.", "living-room.local"),
        ("  192.168.1.60  ", "192.168.1.60"),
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
        "192.168.1.60:8060",
        "http://192.168.1.60",
        "https://192.168.1.60:8060",
        "192.168.1.60/query",
        "192.168.1.60?x=1",
        "user@192.168.1.60",
        "192.168.1.60#frag",
        "roku.local.evil.com",
        "evil.com",
        "3232235836",
        "0xC0A8013C",
        "192.168.01.60",
        ".local",
        "local",
        "a..local",
        "-roku.local",
        "roku-.local",
        "roku_local.local",
        "roku local",
        "",
        "   ",
        None,
        8060,
        "a" * 254 + ".local",
    ],
)
def test_validate_host_rejects_public_ipv6_and_url_shapes(raw):
    store_mod = submodule("store")
    with pytest.raises(store_mod.RokuError) as excinfo:
        store_mod.validate_host(raw)
    assert excinfo.value.reason == "unsafe_host"


# ── registry and settings ────────────────────────────────────────────────────


def test_registry_parsing_defaults_errors_and_duplicates():
    store_mod = submodule("store")
    registry = store_mod.parse_registry(json.dumps([
        ROKU,
        BEDROOM,
        {"id": "den", "host": "192.168.1.62"},
        {"id": "bad-host", "host": "8.8.8.8"},
        {"id": "living-room", "host": "192.168.1.60"},
        {"id": "bad-port", "host": "192.168.1.63", "port": 70000},
        {"id": "bad-name", "host": "192.168.1.64", "name": 7},
        "not-an-object",
    ]))
    assert registry.config_error is None
    assert [device.id for device in registry.devices] == ["living-room", "bedroom", "den"]
    assert registry.devices[0].port == 8060
    assert registry.devices[1].port is None and registry.devices[1].name == "Bedroom TV"
    assert registry.devices[2].name == "den"
    assert len(registry.errors) == 5


def test_registry_config_error_states():
    store_mod = submodule("store")
    assert "not valid JSON" in (store_mod.parse_registry("{bad").config_error or "")
    assert "JSON array" in (store_mod.parse_registry('{"id":"x"}').config_error or "")
    too_many = [{"id": f"r{i}", "host": "192.168.1.60"} for i in range(store_mod.MAX_DEVICES + 1)]
    assert "at most" in (store_mod.parse_registry(json.dumps(too_many)).config_error or "")
    assert store_mod.parse_registry("").devices == []
    assert store_mod.parse_registry(None).devices == []
    assert store_mod.parse_registry("[]").errors == []

    # Port strings and name truncation are normalized at parse time.
    registry = store_mod.parse_registry([
        {"id": "a", "host": "192.168.1.60", "port": "8061", "name": "  Living   Room  "},
        {"id": "b", "host": "192.168.1.61", "name": "x" * 200},
    ])
    assert registry.devices[0].port == 8061 and registry.devices[0].name == "Living Room"
    assert len(registry.devices[1].name) == 80


def test_config_error_surfaces_in_status_but_blocks_device_ops(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    services.settings.set("devices", "{bad")
    store = store_mod.RokuStore(services)
    status = store.status()
    assert status["ok"] is True
    assert "not valid JSON" in status["config_error"]
    assert status["device_count"] == 0

    with pytest.raises(store_mod.RokuError) as excinfo:
        store.devices()
    assert excinfo.value.reason == "config"
    with pytest.raises(store_mod.RokuError) as excinfo:
        store.device_info("living-room")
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
    assert status["plugin"] == "roku-remote"
    assert status["device_count"] == 2
    assert status["device_ids"] == ["living-room", "bedroom"]
    assert status["devices"] == [
        {"device_id": "living-room", "name": "Living Room TV"},
        {"device_id": "bedroom", "name": "Bedroom TV"},
    ]
    policy = status["policy"]
    assert policy["registry_only"] is True
    assert policy["hosts_from_tools"] is False
    assert policy["redirects"] == "refused"
    assert "10.0.0.0/8" in policy["allowed_networks"]
    assert ".local" in policy["allowed_hostnames"]
    ecp = status["ecp"]
    assert ecp["default_port"] == 8060
    assert "Control by mobile apps" in ecp["control_by_mobile_apps"]
    assert "Roku OS 12.0" in ecp["search_sunset"]
    assert "PowerOff" in ecp["allowed_keys"]
    assert "192.168.1.60" not in json.dumps(status)


# ── device-info ───────────────────────────────────────────────────────────────


def test_device_info_normalization_and_request_shape(tmp_path):
    fetched = FakeFetcher().on("GET", "/query/device-info", DEVICE_INFO_XML)
    store = _store(tmp_path, fetched)
    info = store.device_info("living-room")
    assert info == {
        "device_id": "living-room",
        "name": "Living Room TV",
        "reachable": True,
        "friendly_name": "Living Room Roku",
        "model_name": "Roku Streaming Stick+",
        "model_number": "3810X",
        "serial_number": "X00000LIVING",
        "software_version": "14.1.0",
        "software_build": "1410",
        "power_mode": "PowerOn",
        "is_tv": False,
        "network_type": "wifi",
        "vendor_name": "Roku",
        "supports_tv_power_control": False,
        "supports_audio_volume_control": False,
    }
    call = fetched.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == "http://192.168.1.60:8060/query/device-info"
    assert call["timeout"] == 10.0
    assert call["data"] is None
    assert "EvaRokuRemote" in call["headers"]["user-agent"]


def test_device_info_friendly_name_fallback_and_shapes(tmp_path):
    store_mod = submodule("store")
    legacy = (
        "<device-info><user-device-name>Old Name</user-device-name>"
        "<is-tv>TRUE</is-tv><supports-tv-power-control>yes</supports-tv-power-control>"
        "</device-info>"
    )
    fetched = FakeFetcher().on("GET", "/query/device-info", legacy)
    info = _store(tmp_path, fetched).device_info("living-room")
    assert info["friendly_name"] == "Old Name"
    assert info["is_tv"] is True
    assert info["supports_tv_power_control"] is True
    assert info["model_name"] is None and info["supports_audio_volume_control"] is None

    # Whitespace, XML entities, BOM and namespaces are handled defensively.
    messy = (
        "\ufeff<?xml version='1.0' encoding='UTF-8'?>"
        "<ns:device-info xmlns:ns='http://example.invalid/ecp'>"
        "<ns:friendly-device-name>  Cinema &amp;  Den  </ns:friendly-device-name>"
        "<ns:model-name>Roku &lt;Ultra&gt;</ns:model-name>"
        "<ns:is-tv>maybe</ns:is-tv>"
        "</ns:device-info>"
    )
    info = _store(tmp_path, FakeFetcher().on("GET", "/query/device-info", messy)).device_info(
        "living-room"
    )
    assert info["friendly_name"] == "Cinema & Den"
    assert info["model_name"] == "Roku <Ultra>"
    assert info["is_tv"] is None


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        (b"", "empty response"),
        (b"   \n", "empty response"),
        (b"<device-info><friendly-device-name>Broken", "malformed XML"),
        (b"<apps><app id='1'>X</app></apps>", "expected <device-info>"),
        (
            b"<!DOCTYPE foo [<!ENTITY xxe 'boom'>]><device-info/>",
            "DOCTYPE or ENTITY",
        ),
        (b"\xff\xfe<device-info/>", "malformed XML"),
    ],
)
def test_device_info_rejects_bad_xml(tmp_path, body, fragment):
    store_mod = submodule("store")
    fetched = FakeFetcher().on("GET", "/query/device-info", FakeResponse(raw=body))
    with pytest.raises(store_mod.RokuError) as excinfo:
        _store(tmp_path, fetched).device_info("living-room")
    assert excinfo.value.reason == "protocol"
    assert fragment in str(excinfo.value)


def test_device_info_rejects_oversized_and_non_byte_bodies(tmp_path):
    store_mod = submodule("store")
    big = b"x" * (store_mod.MAX_BODY_BYTES + 1)
    fetched = FakeFetcher().on("GET", "/query/device-info", FakeResponse(raw=big))
    with pytest.raises(store_mod.RokuError) as excinfo:
        _store(tmp_path, fetched).device_info("living-room")
    assert excinfo.value.reason == "protocol"
    assert "exceeds" in str(excinfo.value)

    class WeirdResponse:
        status = 200

        def read(self, size=-1):
            return 12345

        def close(self):
            pass

    fetched = FakeFetcher().on("GET", "/query/device-info", lambda request: WeirdResponse())
    with pytest.raises(store_mod.RokuError) as excinfo:
        _store(tmp_path, fetched).device_info("living-room")
    assert excinfo.value.reason == "protocol"


def test_device_info_custom_port_and_close_errors_are_swallowed(tmp_path):
    class ClosingResponse(FakeResponse):
        def close(self):
            self.closed = True
            raise RuntimeError("close failed")

    fetched = FakeFetcher().on(
        "GET", "/query/device-info", ClosingResponse(raw=DEVICE_INFO_XML)
    )
    device = {"id": "den", "host": "roku-den.local", "port": 9060}
    info = _store(tmp_path, fetched, devices=[device]).device_info("den")
    assert info["friendly_name"] == "Living Room Roku"
    assert fetched.calls[0]["url"] == "http://roku-den.local:9060/query/device-info"


# ── apps ──────────────────────────────────────────────────────────────────────


def test_apps_normalization(tmp_path):
    fetched = FakeFetcher().on("GET", "/query/apps", APPS_XML)
    result = _store(tmp_path, fetched).apps("living-room")
    assert result == {
        "ok": True,
        "device_id": "living-room",
        "name": "Living Room TV",
        "count": 4,
        "apps": [
            {"id": "12", "name": "Netflix", "version": "3.1.0", "type": "appl"},
            {"id": "2213", "name": "YouTube", "version": "2.0.0", "type": "appl"},
            {"id": "dev", "name": "Preview", "version": "1.0", "type": "appl"},
            {"id": "8378", "name": "Roku Channel", "version": "", "type": ""},
        ],
        "skipped": 0,
    }
    assert fetched.calls[0]["url"] == "http://192.168.1.60:8060/query/apps"


def test_apps_skips_malformed_entries_and_handles_empty_list(tmp_path):
    xml = (
        "<apps>"
        "<app id='12' type='appl' version='1'> Netflix </app>"
        "<app id=''>No Id</app>"
        "<app id='bad/id'>Slash</app>"
        "<app id='..'>Dots</app>"
        "<app>Nameless</app>"
        "<app id='99'>   </app>"
        "</apps>"
    )
    result = _store(tmp_path, FakeFetcher().on("GET", "/query/apps", xml)).apps("living-room")
    assert result["count"] == 1
    assert result["apps"][0]["name"] == "Netflix"
    assert result["skipped"] == 5

    empty = _store(tmp_path, FakeFetcher().on("GET", "/query/apps", "<apps/>")).apps(
        "living-room"
    )
    assert empty["count"] == 0 and empty["apps"] == [] and empty["skipped"] == 0


def test_apps_rejects_wrong_root_and_malformed_xml(tmp_path):
    store_mod = submodule("store")
    for body, fragment in (
        (b"", "empty response"),
        (b"<apps><app id='1'>X", "malformed XML"),
        (b"<device-info/>", "expected <apps>"),
    ):
        fetched = FakeFetcher().on("GET", "/query/apps", FakeResponse(raw=body))
        with pytest.raises(store_mod.RokuError) as excinfo:
            _store(tmp_path, fetched).apps("living-room")
        assert excinfo.value.reason == "protocol" and fragment in str(excinfo.value)


# ── devices probe ─────────────────────────────────────────────────────────────


def test_devices_list_and_probe_error_isolation(tmp_path):
    payload = [ROKU, BEDROOM]
    fetched = FakeFetcher()
    fetched.on("GET", "192.168.1.60:8060/query/device-info", DEVICE_INFO_XML)
    fetched.on("GET", "192.168.1.61:8060/query/device-info", _http_error(500))
    store = _store(tmp_path, fetched, devices=payload)

    plain = store.devices()
    assert plain["count"] == 2
    assert plain["devices"][0] == {
        "device_id": "living-room",
        "name": "Living Room TV",
        "host": "192.168.1.60",
        "port": 8060,
        "url": "http://192.168.1.60:8060",
    }
    assert plain["devices"][1]["url"] == "http://192.168.1.61:8060"
    assert "invalid" not in plain

    probed = store.devices(probe=True)
    rows = {row["device_id"]: row for row in probed["devices"]}
    assert rows["living-room"]["info"]["reachable"] is True
    assert rows["living-room"]["info"]["friendly_name"] == "Living Room Roku"
    assert rows["bedroom"]["info"] == {
        "device_id": "bedroom",
        "name": "Bedroom TV",
        "reachable": False,
        "error": "bedroom: Roku returned HTTP 500.",
    }


def test_devices_includes_registry_errors(tmp_path):
    store = _store(
        tmp_path,
        FakeFetcher(),
        devices=[ROKU, {"id": "bad", "host": "8.8.8.8"}],
    )
    result = store.devices()
    assert result["count"] == 1
    assert result["invalid"] and result["invalid"][0]["id"] == "bad"


# ── launch ────────────────────────────────────────────────────────────────────


def test_launch_by_app_id(tmp_path):
    fetched = FakeFetcher().on("POST", "/launch/12", FakeResponse(raw=b""))
    result = _store(tmp_path, fetched).launch("living-room", app_id="12")
    assert result == {
        "ok": True,
        "device_id": "living-room",
        "name": "Living Room TV",
        "action": "launch",
        "sent": True,
        "state_changing": True,
        "app_id": "12",
        "app_name": None,
    }
    call = fetched.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "http://192.168.1.60:8060/launch/12"
    assert call["data"] == b""
    assert call["timeout"] == 10.0


def test_launch_by_app_name_is_case_insensitive(tmp_path):
    fetched = FakeFetcher()
    fetched.on("GET", "/query/apps", APPS_XML)
    fetched.on("POST", "/launch/12", FakeResponse(raw=b""))
    store = _store(tmp_path, fetched)

    for wanted in ("Netflix", "  netflix ", "NETFLIX"):
        result = store.launch("living-room", app_name=wanted)
        assert result["ok"] is True and result["app_id"] == "12"
        assert result["app_name"] == "Netflix"
    assert [call["method"] for call in fetched.calls] == ["GET", "POST", "GET", "POST", "GET", "POST"]


def test_launch_unknown_name_gives_suggestions(tmp_path):
    store_mod = submodule("store")
    fetched = FakeFetcher().on("GET", "/query/apps", APPS_XML)
    store = _store(tmp_path, fetched)
    with pytest.raises(store_mod.RokuError) as excinfo:
        store.launch("living-room", app_name="Netflx")
    exc = excinfo.value
    assert exc.reason == "app_not_found"
    assert "Netflx" in str(exc)
    assert "Netflix (12)" in str(exc)
    assert "Netflix" in exc.details["suggestions"]
    assert [call["method"] for call in fetched.calls] == ["GET"]

    fuzzy = _store(tmp_path, FakeFetcher().on("GET", "/query/apps", APPS_XML))
    with pytest.raises(store_mod.RokuError) as excinfo:
        fuzzy.launch("living-room", app_name="Roku")
    assert "Roku Channel" in str(excinfo.value)

    empty = _store(tmp_path, FakeFetcher().on("GET", "/query/apps", "<apps/>"))
    with pytest.raises(store_mod.RokuError) as excinfo:
        empty.launch("living-room", app_name="Netflix")
    assert "no installed apps" in str(excinfo.value)
    assert excinfo.value.details["suggestions"] == ""


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"app_id": "12", "app_name": "Netflix"},
        {"app_id": ""},
        {"app_id": "  "},
        {"app_id": "12/34"},
        {"app_id": "../dev"},
        {"app_id": "12?x=1"},
        {"app_id": "12 34"},
        {"app_id": "."},
        {"app_id": "%2e%2e"},
        {"app_id": 12},
        {"app_name": 12},
        {"app_name": "x" * 121},
    ],
)
def test_launch_argument_validation(tmp_path, kwargs):
    store_mod = submodule("store")
    fetched = FakeFetcher()
    store = _store(tmp_path, fetched)
    with pytest.raises(store_mod.RokuError) as excinfo:
        store.launch("living-room", **kwargs)
    assert excinfo.value.reason == "invalid_args"
    assert fetched.calls == []


def test_launch_404_mentions_installed_ids(tmp_path):
    store_mod = submodule("store")
    fetched = FakeFetcher().on("POST", "/launch/999", FakeResponse(raw=b"", status=404))
    with pytest.raises(store_mod.RokuError) as excinfo:
        _store(tmp_path, fetched).launch("living-room", app_id="999")
    assert excinfo.value.reason == "not_found"
    assert "roku_apps" in str(excinfo.value)


# ── keypress ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("Home", "Home"),
        ("home", "Home"),
        ("PLAY", "Play"),
        ("volume_up", "VolumeUp"),
        ("Volume Up", "VolumeUp"),
        ("instant-replay", "InstantReplay"),
        ("back space", "Backspace"),
        ("poweroff", "PowerOff"),
        ("Channel Down", "ChannelDown"),
        ("Select", "Select"),
        ("rev", "Rev"),
        ("eNtEr", "Enter"),
    ],
)
def test_key_allowlist_canonicalization(tmp_path, raw, canonical):
    fetched = FakeFetcher().on("POST", f"/keypress/{canonical}", FakeResponse(raw=b""))
    result = _store(tmp_path, fetched).key("living-room", raw)
    assert result["ok"] is True and result["key"] == canonical
    assert result["action"] == "keypress" and result["state_changing"] is True
    assert fetched.calls[0]["url"] == f"http://192.168.1.60:8060/keypress/{canonical}"
    assert fetched.calls[0]["method"] == "POST"
    assert fetched.calls[0]["data"] == b""


def test_key_poweroff_carries_note(tmp_path):
    fetched = FakeFetcher().on("POST", "/keypress/PowerOff", FakeResponse(raw=b""))
    result = _store(tmp_path, fetched).key("living-room", "PowerOff")
    assert result["key"] == "PowerOff"
    assert "disruptive" in result["note"]


@pytest.mark.parametrize(
    "raw",
    ["Lit_a", "PowerOn", "FindRemote", "Home/../x", "", "   ", "play pause", "PlayPause", None, 7],
)
def test_key_rejects_unknown_and_unsafe_values(tmp_path, raw):
    store_mod = submodule("store")
    fetched = FakeFetcher()
    with pytest.raises(store_mod.RokuError) as excinfo:
        _store(tmp_path, fetched).key("living-room", raw)
    assert excinfo.value.reason == "invalid_key"
    assert "Allowed keys" in str(excinfo.value)
    assert fetched.calls == []


# ── search ────────────────────────────────────────────────────────────────────


def test_search_default_movie_and_sunset_note(tmp_path):
    fetched = FakeFetcher().on("POST", "/search?", FakeResponse(raw=b""))
    result = _store(tmp_path, fetched).search("living-room", "Star Wars")
    assert result["ok"] is True
    assert result["query"] == "Star Wars"
    assert result["search_type"] == "movie"
    assert "Roku OS 12.0" in result["note"]
    assert result["state_changing"] is True

    call = fetched.calls[0]
    assert call["method"] == "POST"
    assert call["data"] == b""
    split = urllib.parse.urlsplit(call["url"])
    assert f"{split.scheme}://{split.netloc}{split.path}" == "http://192.168.1.60:8060/search"
    assert urllib.parse.parse_qs(split.query) == {"title": ["Star Wars"], "type": ["movie"]}


def test_search_type_validation_and_encoding(tmp_path):
    fetched = FakeFetcher().on("POST", "/search?", FakeResponse(raw=b""))
    store = _store(tmp_path, fetched)
    result = store.search("living-room", "  Star & Wars / 100% café  ", "TV_SHOW")
    assert result["query"] == "Star & Wars / 100% café"
    assert result["search_type"] == "tv-show"
    assert fetched.calls[0]["url"].startswith("http://192.168.1.60:8060/search?")
    query = urllib.parse.urlsplit(fetched.calls[0]["url"]).query
    assert urllib.parse.parse_qs(query) == {
        "title": ["Star & Wars / 100% café"],
        "type": ["tv-show"],
    }
    assert " " not in query and "café" not in query

    for blank in (None, "", "   "):
        assert store.search("living-room", "Alien", blank)["search_type"] == "movie"


@pytest.mark.parametrize(
    ("query", "search_type"),
    [
        ("", "movie"),
        ("   ", "movie"),
        ("x" * 201, "movie"),
        (123, "movie"),
        ("Alien", "film"),
        ("Alien", "music"),
        ("Alien", 7),
    ],
)
def test_search_argument_validation(tmp_path, query, search_type):
    store_mod = submodule("store")
    fetched = FakeFetcher()
    with pytest.raises(store_mod.RokuError) as excinfo:
        _store(tmp_path, fetched).search("living-room", query, search_type)
    assert excinfo.value.reason == "invalid_args"
    assert fetched.calls == []


@pytest.mark.parametrize("status", [404, 410])
def test_search_maps_404_and_410_to_sunset_message(tmp_path, status):
    store_mod = submodule("store")
    fetched = FakeFetcher().on("POST", "/search?", FakeResponse(raw=b"", status=status))
    with pytest.raises(store_mod.RokuError) as excinfo:
        _store(tmp_path, fetched).search("living-room", "Star Wars")
    assert excinfo.value.reason == "unsupported"
    assert "Roku OS 12.0" in str(excinfo.value)


# ── errors ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("status", "reason", "fragment"),
    [
        (301, "redirect", "redirects are refused"),
        (302, "redirect", "redirects are refused"),
        (307, "redirect", "redirects are refused"),
        (401, "blocked", "HTTP 401"),
        (403, "blocked", "Control by mobile apps"),
        (404, "not_found", "HTTP 404"),
        (410, "not_found", "HTTP 410"),
        (405, "http", "HTTP 405"),
        (500, "http", "HTTP 500"),
    ],
)
def test_http_status_mapping_on_response(tmp_path, status, reason, fragment):
    store_mod = submodule("store")
    fetched = FakeFetcher().on(
        "GET", "/query/device-info", FakeResponse(raw=b"", status=status)
    )
    with pytest.raises(store_mod.RokuError) as excinfo:
        _store(tmp_path, fetched).device_info("living-room")
    assert excinfo.value.reason == reason
    assert fragment in str(excinfo.value)
    assert "http://" not in str(excinfo.value)


@pytest.mark.parametrize("status", [302, 403, 404, 500])
def test_http_error_exception_mapping(tmp_path, status):
    store_mod = submodule("store")
    fetched = FakeFetcher().on("GET", "/query/device-info", _http_error(status))
    with pytest.raises(store_mod.RokuError) as excinfo:
        _store(tmp_path, fetched).device_info("living-room")
    expected = {
        302: "redirect", 403: "blocked", 404: "not_found", 500: "http",
    }[status]
    assert excinfo.value.reason == expected
    assert "http://" not in str(excinfo.value)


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
    fetched = FakeFetcher().on("GET", "/query/device-info", exception)
    with pytest.raises(store_mod.RokuError) as excinfo:
        _store(tmp_path, fetched).device_info("living-room")
    assert excinfo.value.reason == reason
    assert detail in str(excinfo.value)
    assert "http://" not in str(excinfo.value)


def test_unknown_device_message_lists_configured_ids_without_hosts(tmp_path):
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher())
    with pytest.raises(store_mod.RokuError) as excinfo:
        store.apps("nope")
    # The unknown id is echoed (bounded) but configured hosts are not.
    assert "Configured devices: living-room, bedroom" in str(excinfo.value)
    assert "192.168.1.60" not in str(excinfo.value)


# ── transport ─────────────────────────────────────────────────────────────────


def test_no_redirect_handler_refuses_redirects():
    store_mod = submodule("store")
    handler = store_mod._NoRedirectHandler()
    request = urllib.request.Request("http://192.168.1.60:8060/query/device-info")
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        handler.redirect_request(request, None, 302, "Found", {}, "http://evil.example/")
    assert excinfo.value.code == 302


def test_build_opener_uses_no_redirect_handler():
    store_mod = submodule("store")
    opener = store_mod._build_opener()
    assert any(isinstance(h, store_mod._NoRedirectHandler) for h in opener.handlers)
    assert not any(type(h) is urllib.request.HTTPRedirectHandler for h in opener.handlers)


def test_default_fetch_builds_opener_and_passes_timeout(monkeypatch):
    store_mod = submodule("store")
    captured = {}

    class _Opener:
        def open(self, request, timeout=None):
            captured["request"] = request
            captured["timeout"] = timeout
            return FakeResponse(raw=DEVICE_INFO_XML)

    def fake_build_opener():
        captured["built"] = True
        return _Opener()

    monkeypatch.setattr(store_mod, "_build_opener", fake_build_opener)
    request = urllib.request.Request("http://192.168.1.60:8060/query/device-info")
    result = store_mod._default_fetch(request, 7.5)
    assert isinstance(result, FakeResponse)
    assert captured["built"] is True
    assert captured["request"] is request
    assert captured["timeout"] == 7.5


def test_weird_response_status_defaults_to_200_and_close_errors_swallowed(tmp_path):
    class OddStatus(FakeResponse):
        def __init__(self):
            super().__init__(raw=DEVICE_INFO_XML)
            self.status = "not-a-number"

    fetched = FakeFetcher().on("GET", "/query/device-info", lambda request: OddStatus())
    info = _store(tmp_path, fetched).device_info("living-room")
    assert info["friendly_name"] == "Living Room Roku"


# ── tools through TestHost ────────────────────────────────────────────────────


def test_tools_end_to_end_with_testhost(tmp_path, monkeypatch):
    module = load_package()
    fetched = FakeFetcher()
    fetched.on("GET", "/query/device-info", DEVICE_INFO_XML)
    fetched.on("GET", "/query/apps", APPS_XML)
    fetched.on("POST", "/launch/12", FakeResponse(raw=b""))
    fetched.on("POST", "/keypress/Play", FakeResponse(raw=b""))
    fetched.on("POST", "/search?", FakeResponse(raw=b""))
    _patch_transport(monkeypatch, fetched)

    fake = _fake_services(tmp_path)
    with TestHost(module.plugin, services=fake, plugin_id="roku-remote") as host:
        status = host.call_tool("roku_status", {})
        assert status["ok"] is True and status["device_count"] == 2
        assert status["settings"]["request_timeout_seconds"] == 10

        devices = host.call_tool("roku_devices", {})
        assert devices["count"] == 2
        probed = host.call_tool("roku_devices", {"probe": True})
        assert all(row["info"]["reachable"] for row in probed["devices"])

        apps = host.call_tool("roku_apps", {"device_id": "living-room"})
        assert apps["count"] == 4 and apps["apps"][0]["name"] == "Netflix"

        launched = host.call_tool("roku_launch", {"device_id": "living-room", "app_id": "12"})
        assert launched["ok"] is True and launched["app_id"] == "12"
        launched = host.call_tool("roku_launch", {"device_id": "living-room", "app_name": "netflix"})
        assert launched["app_name"] == "Netflix"

        pressed = host.call_tool("roku_key", {"device_id": "living-room", "key": "play"})
        assert pressed["key"] == "Play"

        searched = host.call_tool(
            "roku_search", {"device_id": "living-room", "query": "Star Wars", "search_type": "tv-show"}
        )
        assert searched["search_type"] == "tv-show" and "Roku OS 12.0" in searched["note"]

        error = host.call_tool("roku_apps", {"device_id": "nope"})
        assert isinstance(error, ToolError) and error.details["reason"] == "unknown_device"

        error = host.call_tool("roku_key", {"device_id": "living-room", "key": "Lit_a"})
        assert isinstance(error, ToolError) and error.details["reason"] == "invalid_key"

        error = host.call_tool("roku_launch", {"device_id": "living-room"})
        assert isinstance(error, ToolError) and error.details["reason"] == "invalid_args"

        error = host.call_tool(
            "roku_launch",
            {"device_id": "living-room", "app_id": "12", "app_name": "Netflix"},
        )
        assert isinstance(error, ToolError) and error.details["reason"] == "invalid_args"

        error = host.call_tool("roku_search", {"device_id": "living-room", "query": "x", "search_type": "film"})
        assert isinstance(error, ToolError) and error.details["reason"] == "invalid_args"


def test_tools_reject_bad_argument_types_and_extra_fields(tmp_path, monkeypatch):
    module = load_package()
    fetched = FakeFetcher()
    _patch_transport(monkeypatch, fetched)
    fake = _fake_services(tmp_path)
    with TestHost(module.plugin, services=fake, plugin_id="roku-remote") as host:
        with pytest.raises(ArgumentError):
            host.call_tool("roku_status", {"host": "192.168.1.60"})
        with pytest.raises(ArgumentError):
            host.call_tool("roku_devices", {"probe": "yes"})
        with pytest.raises(ArgumentError):
            host.call_tool("roku_apps", {})
        with pytest.raises(ArgumentError):
            host.call_tool("roku_apps", {"device_id": "living-room", "url": "http://x"})
        with pytest.raises(ArgumentError):
            host.call_tool("roku_launch", {"device_id": "living-room", "app_id": 12})
        with pytest.raises(ArgumentError):
            host.call_tool("roku_key", {"device_id": "living-room"})
        with pytest.raises(ArgumentError):
            host.call_tool("roku_search", {"device_id": "living-room", "query": "x", "search_type": 5})
    assert fetched.calls == []


def test_tool_boundary_catches_unexpected_exceptions(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    services = _services(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("internal-secret-detail")

    monkeypatch.setattr(store_mod.RokuStore, "status", boom)
    monkeypatch.setattr(store_mod.RokuStore, "devices", boom)
    monkeypatch.setattr(store_mod.RokuStore, "apps", boom)
    monkeypatch.setattr(store_mod.RokuStore, "launch", boom)
    monkeypatch.setattr(store_mod.RokuStore, "key", boom)
    monkeypatch.setattr(store_mod.RokuStore, "search", boom)

    results = [
        tools_mod.status(services),
        tools_mod.devices(services, tools_mod.DevicesParams(probe=False)),
        tools_mod.apps(services, tools_mod.DeviceParams(device_id="living-room")),
        tools_mod.launch(
            services, tools_mod.LaunchParams(device_id="living-room", app_id="12")
        ),
        tools_mod.key(services, tools_mod.KeyParams(device_id="living-room", key="Home")),
        tools_mod.search(services, tools_mod.SearchParams(device_id="living-room", query="x")),
    ]
    for result in results:
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "error"
        assert "internal-secret-detail" not in result.message
        assert "RuntimeError" in result.message


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_status_devices_and_root_help(tmp_path, monkeypatch):
    module = load_package()
    fetched = FakeFetcher()
    fetched.on("GET", "192.168.1.60:8060/query/device-info", DEVICE_INFO_XML)
    fetched.on("GET", "192.168.1.61:8060/query/device-info", _http_error(500))
    _patch_transport(monkeypatch, fetched)
    ctx = _ctx(_services(tmp_path))
    root = _cli_handler(module, "roku")
    status_cmd = _cli_handler(module, "roku status")
    devices_cmd = _cli_handler(module, "roku devices")

    help_result = root(ctx, {})
    assert help_result.status == 0
    assert "Usage: eva roku status [--json]" in help_result.text
    assert "eva roku search DEVICE_ID QUERY" in help_result.text

    text = status_cmd(ctx, {}).text
    assert "Roku Remote: 2 device(s) [living-room, bedroom]" in text
    assert "timeout 10s" in text
    assert "port 8060" in text
    assert "living-room — Living Room TV" in text
    assert "Policy: registry-only ids" in text
    assert "192.168.1.60" not in text
    payload = json.loads(status_cmd(ctx, {"json": True}).text)
    assert payload["device_count"] == 2

    text = devices_cmd(ctx, {}).text
    assert "Roku devices: 2" in text
    assert "living-room Living Room TV — http://192.168.1.60:8060" in text
    assert "bedroom Bedroom TV — http://192.168.1.61:8060" in text
    payload = json.loads(devices_cmd(ctx, {"json": True}).text)
    assert payload["count"] == 2

    text = devices_cmd(ctx, {"probe": True}).text
    assert "Living Room Roku (Roku Streaming Stick+)" in text
    assert "bedroom Bedroom TV — http://192.168.1.61:8060 · unreachable: bedroom: Roku returned HTTP 500." in text


def test_cli_apps_launch_key_search(tmp_path, monkeypatch):
    module = load_package()
    fetched = FakeFetcher()
    fetched.on("GET", "/query/apps", APPS_XML)
    fetched.on("POST", "/launch/12", FakeResponse(raw=b""))
    fetched.on("POST", "/keypress/PowerOff", FakeResponse(raw=b""))
    fetched.on("POST", "/search?", FakeResponse(raw=b""))
    _patch_transport(monkeypatch, fetched)
    ctx = _ctx(_services(tmp_path))
    apps_cmd = _cli_handler(module, "roku apps")
    launch_cmd = _cli_handler(module, "roku launch")
    key_cmd = _cli_handler(module, "roku key")
    search_cmd = _cli_handler(module, "roku search")

    apps_result = apps_cmd(ctx, {"device_id": "living-room"})
    assert apps_result.status == 0
    assert "Apps: 4" in apps_result.text
    assert "12  Netflix · version 3.1.0 · appl" in apps_result.text
    assert "8378  Roku Channel" in apps_result.text
    payload = json.loads(apps_cmd(ctx, {"device_id": "living-room", "json": True}).text)
    assert payload["count"] == 4

    result = launch_cmd(ctx, {"device_id": "living-room", "app": "12"})
    assert result.status == 0 and result.text == "✓ living-room launch sent (app 12)"
    payload = json.loads(
        launch_cmd(ctx, {"device_id": "living-room", "app": "12", "json": True}).text
    )
    assert payload["app_id"] == "12"

    result = launch_cmd(ctx, {"device_id": "living-room", "app": "Netflix"})
    assert result.status == 0 and result.text == "✓ living-room launched Netflix (app 12)"

    result = key_cmd(ctx, {"device_id": "living-room", "key": "poweroff"})
    assert result.status == 0
    assert result.text.startswith("✓ living-room key PowerOff · PowerOff is disruptive")
    payload = json.loads(
        key_cmd(ctx, {"device_id": "living-room", "key": "poweroff", "json": True}).text
    )
    assert payload["key"] == "PowerOff"

    result = search_cmd(ctx, {"device_id": "living-room", "query": "Star Wars"})
    assert result.status == 0
    assert "✓ living-room search sent: 'Star Wars' (type movie)" in result.text
    assert "Roku OS 12.0" in result.text
    result = search_cmd(
        ctx, {"device_id": "living-room", "query": "Star Wars", "type": "tv-show"}
    )
    assert "(type tv-show)" in result.text


def test_cli_errors_and_exit_codes(tmp_path, monkeypatch):
    module = load_package()
    fetched = FakeFetcher()
    _patch_transport(monkeypatch, fetched)
    ctx = _ctx(_services(tmp_path))
    apps_cmd = _cli_handler(module, "roku apps")
    launch_cmd = _cli_handler(module, "roku launch")
    key_cmd = _cli_handler(module, "roku key")
    search_cmd = _cli_handler(module, "roku search")

    result = apps_cmd(ctx, {"device_id": "nope"})
    assert result.status == 1 and result.text.startswith("✗ Unknown device 'nope'")
    result = key_cmd(ctx, {"device_id": "living-room", "key": "Lit_a"})
    assert result.status == 1 and result.text.startswith("✗ Unsupported key 'Lit_a'")
    result = search_cmd(ctx, {"device_id": "living-room", "query": "x", "type": "film"})
    assert result.status == 1 and result.text.startswith("✗ Unsupported search_type 'film'")
    result = launch_cmd(ctx, {"device_id": "living-room", "app": ""})
    assert result.status == 1 and result.text.startswith("✗ app_id or app_name is required.")

    bad_services = _services(tmp_path)
    bad_services.settings.set("devices", "{bad")
    bad_ctx = _ctx(bad_services)
    status_cmd = _cli_handler(module, "roku status")
    devices_cmd = _cli_handler(module, "roku devices")
    for cmd in (status_cmd, devices_cmd):
        result = cmd(bad_ctx, {})
        if cmd is status_cmd:
            assert result.status == 0 and "Config error" in result.text
        else:
            assert result.status == 1
            assert result.text.startswith("✗ devices setting is not valid JSON")
    assert fetched.calls == []


def test_cli_unexpected_error_hides_details(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    ctx = _ctx(_services(tmp_path))
    status_cmd = _cli_handler(module, "roku status")
    devices_cmd = _cli_handler(module, "roku devices")

    def boom(self):
        raise RuntimeError("internal-secret-detail")

    monkeypatch.setattr(store_mod.RokuStore, "status", boom)
    result = status_cmd(ctx, {})
    assert result.status == 1
    assert result.text == "✗ Roku Remote status failed (RuntimeError)."

    def boom_devices(self, probe=False):
        raise RuntimeError("internal-secret-detail")

    monkeypatch.setattr(store_mod.RokuStore, "devices", boom_devices)
    result = devices_cmd(ctx, {})
    assert result.status == 1
    assert result.text == "✗ Roku Remote device listing failed (RuntimeError)."
