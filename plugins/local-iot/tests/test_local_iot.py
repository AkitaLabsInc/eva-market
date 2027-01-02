"""Local IoT: manifest, host guard, registry, Tasmota/Shelly/WLED, tools and CLI (offline)."""
from __future__ import annotations

import json
import urllib.error

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from local_iot_test_support import ROOT, load_package, submodule

DESK = {"id": "desk-lamp", "kind": "tasmota", "host": "192.168.1.50", "name": "Desk Lamp"}
STRIP = {"id": "strip", "kind": "wled", "host": "192.168.1.60", "name": "Desk Strip"}
RELAY = {"id": "den-relay", "kind": "shelly", "host": "192.168.1.70", "name": "Den Relay"}
DIMMER = {"id": "hall-dimmer", "kind": "shelly", "host": "192.168.1.71", "name": "Hall Dimmer"}

TASMOTA_STATUS0 = {
    "Status": {
        "Module": 1,
        "DeviceName": "Desk Lamp",
        "FriendlyName": ["Desk Lamp"],
        "Topic": "tasmota_desk",
        "Power": 1,
    },
    "StatusFWR": {"Version": "14.1.0(tasmota)", "Hardware": "ESP8266EX"},
    "StatusSNS": {
        "Time": "2027-01-02T10:00:00",
        "ENERGY": {"Total": 12.5, "Power": 7, "Voltage": 120.1, "Current": 0.06},
    },
    "StatusSTS": {
        "Time": "2027-01-02T10:00:00",
        "Uptime": "0T01:02:03",
        "POWER": "ON",
        "Dimmer": 80,
        "Color": "255,128,0",
        "HSBColor": "30,100,100",
        "Wifi": {"AP": 1, "SSId": "Lab", "RSSI": 92, "Signal": -58},
    },
}

SHELLY_STATUS = {
    "ble": {},
    "cloud": {"connected": False},
    "input:0": {"id": 0, "state": False},
    "mqtt": {"connected": False},
    "switch:0": {
        "id": 0,
        "source": "init",
        "output": True,
        "apower": 12.5,
        "voltage": 230.1,
        "current": 0.1,
        "aenergy": {"total": 100.5},
        "temperature": {"tC": 31.2, "tF": 88.2},
    },
    "sys": {"mac": "AABBCCDDEEFF", "uptime": 1234},
    "wifi": {"sta_ip": "192.168.1.70", "sta_rssi": -55, "rssi": -55, "ssid": "Lab"},
}

SHELLY_INFO = {
    "id": "shellyplus1pm-aabbccddeeff",
    "mac": "AABBCCDDEEFF",
    "model": "SNSW-001P16EU",
    "gen": 2,
    "fw_id": "20240101-000000/1.4.4-gabcdef",
    "ver": "1.4.4",
    "app": "Plus1PM",
    "auth_en": False,
}

WLED_JSON = {
    "state": {
        "on": True,
        "bri": 128,
        "transition": 7,
        "ps": -1,
        "seg": [
            {
                "id": 0,
                "start": 0,
                "stop": 60,
                "len": 60,
                "col": [[255, 10, 20, 0], [0, 0, 0, 0], [0, 0, 0, 0]],
                "fx": 2,
                "sx": 127,
                "ix": 127,
                "pal": 0,
                "sel": True,
            }
        ],
    },
    "info": {
        "ver": "0.15.0",
        "name": "Desk Strip",
        "leds": {"count": 60, "rgbw": True},
        "wifi": {"signal": 80, "rssi": -52},
        "uptime": 1234,
        "fxcount": 3,
        "arch": "esp32",
    },
    "effects": ["Solid", "Blink", "Rainbow"],
    "palettes": ["Default"],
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
        self.transport_kwargs: dict = {}

    def on(self, method: str, needle: str, value: object) -> "FakeFetcher":
        self.routes.append((method.upper(), needle, value))
        return self

    def __call__(self, request, timeout: float):
        method = request.get_method()
        url = request.full_url
        body = request.data.decode("utf-8") if request.data else None
        self.calls.append({
            "method": method,
            "url": url,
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


class WledSim:
    """Mutable WLED device: GET /json and POST /json/state with state re-read."""

    def __init__(
        self,
        state: dict | None = None,
        *,
        info: dict | None = None,
        effects: list | None = None,
        post_response: object = None,
    ) -> None:
        self.state = state if state is not None else {
            "on": False,
            "bri": 128,
            "seg": [{"id": 0, "col": [[0, 0, 0], [0, 0, 0], [0, 0, 0]], "fx": 0}],
        }
        self.info = info if info is not None else {
            "ver": "0.15.0",
            "name": "Desk Strip",
            "leds": {"count": 60},
            "uptime": 100,
        }
        self.effects = effects if effects is not None else ["Solid", "Blink", "Rainbow"]
        self.post_response = post_response
        self.posts: list[dict] = []

    def attach(self, fetcher: FakeFetcher) -> "WledSim":
        fetcher.on("GET", "/json/state", lambda request: {"state": self.state})
        fetcher.on(
            "GET",
            "/json",
            lambda request: {"state": self.state, "info": self.info, "effects": self.effects},
        )
        fetcher.on("POST", "/json/state", self._post)
        return self

    def _post(self, request):
        payload = json.loads(request.data.decode("utf-8"))
        self.posts.append(payload)
        if "on" in payload:
            self.state["on"] = bool(payload["on"])
        if "bri" in payload:
            self.state["bri"] = payload["bri"]
        segments = self.state.get("seg")
        target = segments[0] if isinstance(segments, list) else segments
        if isinstance(target, dict):
            for segment in payload.get("seg", []):
                if "col" in segment:
                    target["col"] = segment["col"]
                if "fx" in segment:
                    target["fx"] = segment["fx"]
        if self.post_response is not None:
            return self.post_response
        return {"success": True}


def _http_error(code: int, url: str = "http://192.168.1.50/") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "error", {}, None)


def _services(tmp_path, devices=None, **settings):
    base = {"devices": json.dumps(devices if devices is not None else [DESK, STRIP, RELAY, DIMMER])}
    base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base).to_services()


def _fake_services(tmp_path, devices=None, **settings):
    base = {"devices": json.dumps(devices if devices is not None else [DESK, STRIP, RELAY, DIMMER])}
    base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base)


def _store(tmp_path, fetcher, devices=None, **settings):
    store_mod = submodule("store")
    return store_mod.IoTStore(
        _services(tmp_path, devices=devices, **settings), fetcher=fetcher
    )


def _patch_transport(monkeypatch, fetcher):
    store_mod = submodule("store")

    def fake_default_fetch(request, timeout, **kwargs):
        fetcher.transport_kwargs = kwargs
        return fetcher(request, timeout)

    monkeypatch.setattr(store_mod, "_default_fetch", fake_default_fetch)
    return fetcher


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


def _ctx(services):
    return CliContext(plugin_id="local-iot", services=services)


# ── manifest and declarations ────────────────────────────────────────────────


def test_manifest_tools_and_cli_registration():
    module = load_package()
    tools = {tool.name: tool for tool in module.plugin.tools}
    assert sorted(tools) == sorted([
        "iot_status", "iot_devices", "iot_state", "iot_power", "iot_brightness", "iot_color",
    ])
    assert module.TOOLSET == "local-iot"
    for tool in tools.values():
        assert tool.toolset == "local-iot"
        assert tool.description.strip()
        assert tool.summary
        assert tool.emoji

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in tools:
        assert f"  - {name}" in text
    assert "name: local-iot" in text
    assert "label: Local IoT" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    for key in ("devices:", "request_timeout_seconds:", "use_https:", "dry_run:"):
        assert f"  {key}" in text
    assert "tags:" in text

    cli_names = {
        extension.name
        for extension in module.plugin.extensions
        if type(extension).__name__ == "CliCommand"
    }
    assert {
        "iot", "iot status", "iot devices", "iot state", "iot power",
        "iot brightness", "iot color",
    } <= cli_names


def test_tool_arguments_never_include_host_url_or_path():
    tools_mod = submodule("tools")
    assert set(tools_mod.DevicesParams.model_fields) == {"probe"}
    assert set(tools_mod.DeviceParams.model_fields) == {"device_id"}
    assert set(tools_mod.PowerParams.model_fields) == {"device_id", "on"}
    assert set(tools_mod.BrightnessParams.model_fields) == {"device_id", "brightness"}
    assert set(tools_mod.ColorParams.model_fields) == {"device_id", "rgb", "effect"}


# ── host guard ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("10.0.0.1", "10.0.0.1"),
        ("10.255.255.255", "10.255.255.255"),
        ("172.16.0.1", "172.16.0.1"),
        ("172.31.255.255", "172.31.255.255"),
        ("192.168.0.1", "192.168.0.1"),
        ("192.168.1.50", "192.168.1.50"),
        ("127.0.0.1", "127.0.0.1"),
        ("127.255.255.254", "127.255.255.254"),
        ("169.254.1.1", "169.254.1.1"),
        ("localhost", "localhost"),
        ("foo.localhost", "foo.localhost"),
        ("desk-lamp.local", "desk-lamp.local"),
        ("WLED.LOCAL", "wled.local"),
        ("Sub.Desk.LOCAL.", "sub.desk.local"),
        ("  192.168.1.50  ", "192.168.1.50"),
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
        "0.0.0.0",
        "255.255.255.255",
        "224.0.0.1",
        "::1",
        "fe80::1",
        "http://192.168.1.50",
        "https://desk.local/",
        "192.168.1.50/cm",
        "192.168.1.50:80",
        "user@192.168.1.50",
        "192.168.1.50?x=1",
        "192.168.1.50#frag",
        "evil.com",
        "desk.local.evil.com",
        "localhost.evil.com",
        "evil-local",
        "local",
        ".local",
        "foo..local",
        "-bad.local",
        "bad_.local",
        "desk .local",
        "2130706433",
        "0x7f000001",
        "192.168.01.1",
        "",
        "   ",
        None,
        123,
        "a" * 260 + ".local",
    ],
)
def test_validate_host_rejects_public_and_odd_forms(raw):
    store_mod = submodule("store")
    with pytest.raises(store_mod.IoTError) as excinfo:
        store_mod.validate_host(raw)
    assert excinfo.value.reason == "unsafe_host"


def test_validate_host_range_boundaries():
    store_mod = submodule("store")
    assert store_mod.validate_host("172.16.0.0") == "172.16.0.0"
    assert store_mod.validate_host("172.31.255.255") == "172.31.255.255"
    assert store_mod.validate_host("169.254.0.1") == "169.254.0.1"
    for bad in ("172.15.255.255", "172.32.0.0", "169.255.0.1", "192.168.1.256"):
        with pytest.raises(store_mod.IoTError):
            store_mod.validate_host(bad)


# ── registry parsing ─────────────────────────────────────────────────────────


def test_parse_registry_valid_defaults_and_error_isolation():
    store_mod = submodule("store")
    raw = [
        {"id": "desk-lamp", "kind": "Tasmota", "host": "192.168.1.50",
         "username": " admin ", "password": "pw1"},
        {"id": "strip", "kind": "wled", "host": "STRIP.LOCAL.", "name": "  Desk\n Strip  "},
        {"id": "relay", "kind": "shelly", "host": "10.0.0.5", "port": "8080", "name": ""},
        # invalid entries below
        {"id": "bad-kind", "kind": "hue", "host": "192.168.1.80"},
        {"id": "public", "kind": "tasmota", "host": "8.8.8.8", "password": "topsecret-1"},
        {"id": "http-host", "kind": "tasmota", "host": "http://192.168.1.80"},
        {"id": "bad id!", "kind": "wled", "host": "192.168.1.81"},
        {"kind": "wled", "host": "192.168.1.82"},
        {"id": "desk-lamp", "kind": "wled", "host": "192.168.1.83"},
        {"id": "bad-port", "kind": "wled", "host": "192.168.1.84", "port": 0},
        {"id": "bad-port2", "kind": "wled", "host": "192.168.1.85", "port": "abc"},
        {"id": "bad-port3", "kind": "wled", "host": "192.168.1.86", "port": True},
        {"id": "bad-name", "kind": "wled", "host": "192.168.1.87", "name": 5},
        {"id": "bad-user", "kind": "wled", "host": "192.168.1.88", "username": ["x"]},
        "not-an-object",
    ]
    registry = store_mod.parse_registry(json.dumps(raw))
    assert registry.config_error is None
    assert [d.id for d in registry.devices] == ["desk-lamp", "strip", "relay"]
    desk, strip, relay = registry.devices
    assert desk.kind == "tasmota" and desk.host == "192.168.1.50"
    assert desk.username == "admin" and desk.password == "pw1"
    assert desk.port is None and desk.name == "desk-lamp"
    assert strip.host == "strip.local" and strip.name == "Desk Strip"
    assert relay.port == 8080 and relay.name == "relay"
    assert len(registry.errors) == 12
    index = {entry["index"]: entry for entry in registry.errors}
    assert index[3]["id"] == "bad-kind" and "kind" in index[3]["error"]
    assert index[4]["id"] == "public" and "private/local" in index[4]["error"]
    assert "topsecret-1" not in json.dumps(registry.errors)
    assert index[5]["id"] == "http-host"
    assert index[8]["id"] == "desk-lamp" and "duplicate" in index[8]["error"]
    assert index[9]["id"] == "bad-port" and "port" in index[9]["error"]
    assert index[13]["id"] == "bad-user"
    assert "index" in index[14]
    assert "pw1" not in repr(desk) and "pw1" not in str(desk)


@pytest.mark.parametrize("raw", ["{not json", "{\"id\": \"x\"}", "42", "null"])
def test_parse_registry_config_errors(raw):
    store_mod = submodule("store")
    registry = store_mod.parse_registry(raw)
    assert registry.config_error
    assert registry.devices == []


def test_parse_registry_accepts_list_and_limits_count():
    store_mod = submodule("store")
    empty = store_mod.parse_registry("")
    assert empty.devices == [] and empty.config_error is None
    lst = store_mod.parse_registry([{"id": "a", "kind": "wled", "host": "192.168.1.2"}])
    assert [d.id for d in lst.devices] == ["a"]
    too_many = [
        {"id": f"d{i}", "kind": "wled", "host": f"192.168.1.{i}"} for i in range(65)
    ]
    capped = store_mod.parse_registry(json.dumps(too_many))
    assert capped.config_error and "at most 64" in capped.config_error
    assert capped.devices == []


# ── settings and status ──────────────────────────────────────────────────────


def test_settings_defaults_and_coercion(tmp_path):
    store_mod = submodule("store")
    fetched = FakeFetcher()
    store = store_mod.IoTStore(
        _services(tmp_path, devices=[], request_timeout_seconds="999", use_https="true", dry_run="off"),
        fetcher=fetched,
    )
    settings = store.status()["settings"]
    assert settings == {"request_timeout_seconds": 30, "use_https": True, "dry_run": False}
    store2 = store_mod.IoTStore(
        _services(tmp_path, devices=[], request_timeout_seconds=0, use_https="False", dry_run="on"),
        fetcher=fetched,
    )
    assert store2.status()["settings"] == {
        "request_timeout_seconds": 1, "use_https": False, "dry_run": True,
    }
    store3 = store_mod.IoTStore(
        _services(tmp_path, devices=[], request_timeout_seconds="oops"), fetcher=fetched
    )
    assert store3.status()["settings"]["request_timeout_seconds"] == 5


def test_status_shape_redacts_hosts_and_credentials(tmp_path):
    devices = [
        {**DESK, "username": "admin", "password": "state-secret-pw"},
        STRIP,
        {"id": "bad", "kind": "wled", "host": "8.8.8.8"},
    ]
    store = _store(tmp_path, FakeFetcher(), devices=devices)
    status = store.status()
    assert status["ok"] is True
    assert status["device_count"] == 2
    assert status["device_ids"] == ["desk-lamp", "strip"]
    assert status["kinds"] == {"tasmota": 1, "wled": 1}
    assert status["invalid_count"] == 1
    assert status["config_errors"][0]["id"] == "bad"
    assert status["settings"] == {
        "request_timeout_seconds": 5, "use_https": False, "dry_run": False,
    }
    policy = status["policy"]
    assert policy["registry_only"] is True
    assert "192.168.0.0/16" in policy["allowed_networks"]
    assert policy["allowed_hostnames"] == [".local", ".localhost", "localhost"]
    assert policy["redirects"] == "refused"
    dumped = json.dumps(status)
    for secret in ("192.168.1.50", "192.168.1.60", "admin", "state-secret-pw"):
        assert secret not in dumped


def test_config_error_status_and_tool_errors(tmp_path):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    services = _services(tmp_path, devices=[])
    services.settings.set("devices", "{broken")
    status = store_mod.IoTStore(services).status()
    assert status["ok"] is True and status["device_count"] == 0
    assert "not valid JSON" in status["config_error"]

    error = tools_mod.devices(services, tools_mod.DevicesParams(probe=False))
    assert isinstance(error, ToolError) and error.details["reason"] == "config"
    error = tools_mod.state(services, tools_mod.DeviceParams(device_id="x"))
    assert isinstance(error, ToolError) and error.details["reason"] == "config"


# ── device listing and unknown ids ───────────────────────────────────────────


def test_devices_list_and_probe_isolates_errors(tmp_path):
    devices = [DESK, STRIP, RELAY]
    fetched = FakeFetcher()
    fetched.on("GET", "192.168.1.50/cm?cmnd=Status%200", TASMOTA_STATUS0)
    fetched.on("GET", "192.168.1.60/json", urllib.error.URLError(ConnectionRefusedError(61, "refused")))
    fetched.on("GET", "192.168.1.70/rpc/Shelly.GetStatus", _http_error(500))
    store = _store(tmp_path, fetched, devices=devices)

    listing = store.devices(probe=False)
    assert listing["count"] == 3
    assert listing["devices"][0] == {
        "device_id": "desk-lamp", "kind": "tasmota", "name": "Desk Lamp",
        "host": "192.168.1.50", "port": 80, "scheme": "http", "has_credentials": False,
    }
    assert fetched.calls == []

    probed = store.devices(probe=True)
    rows = {row["device_id"]: row for row in probed["devices"]}
    assert rows["desk-lamp"]["state"]["reachable"] is True
    assert rows["desk-lamp"]["state"]["power"] is True
    assert rows["desk-lamp"]["state"]["brightness"] == 80
    assert rows["strip"]["state"]["reachable"] is False
    assert "connection refused" in rows["strip"]["state"]["error"]
    assert rows["den-relay"]["state"]["reachable"] is False
    assert "HTTP 500" in rows["den-relay"]["state"]["error"]


def test_unknown_and_blank_device_ids(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    fetched = FakeFetcher()
    services = _services(tmp_path, devices=[DESK])
    store = store_mod.IoTStore(services, fetcher=fetched)
    with pytest.raises(store_mod.IoTError) as excinfo:
        store.state("missing")
    assert excinfo.value.reason == "unknown_device"
    assert "Configured devices: desk-lamp" in str(excinfo.value)
    error = tools_mod.state(services, tools_mod.DeviceParams(device_id="missing"))
    assert isinstance(error, ToolError) and error.details["reason"] == "unknown_device"

    with pytest.raises(store_mod.IoTError) as excinfo:
        store.power("   ", True)
    assert excinfo.value.reason == "invalid_args"

    empty = store_mod.IoTStore(_services(tmp_path, devices=[]), fetcher=fetched)
    with pytest.raises(store_mod.IoTError) as excinfo:
        empty.state("desk-lamp")
    assert "Configured devices: none" in str(excinfo.value)
    assert fetched.calls == []


def test_device_id_cannot_inject_paths_or_urls(tmp_path):
    store_mod = submodule("store")
    fetched = FakeFetcher()
    store = store_mod.IoTStore(_services(tmp_path, devices=[DESK]), fetcher=fetched)
    for needle in ("../../etc/passwd", "http://evil.example/", "desk-lamp/cm?x=1", "desk-lamp;id", "http://evil.example/?device=desk-lamp"):
        with pytest.raises(store_mod.IoTError) as excinfo:
            store.state(needle)
        assert excinfo.value.reason == "unknown_device"
    assert fetched.calls == []


# ── Tasmota ───────────────────────────────────────────────────────────────────


def test_tasmota_state_status0_normalization(tmp_path):
    fetched = FakeFetcher().on("GET", "cmnd=Status%200", TASMOTA_STATUS0)
    store = _store(tmp_path, fetched, devices=[DESK])
    state = store.state("desk-lamp")
    assert state == {
        "device_id": "desk-lamp",
        "kind": "tasmota",
        "name": "Desk Lamp",
        "reachable": True,
        "power": True,
        "brightness": 80,
        "color": [255, 128, 0],
        "raw_summary": {
            "device": "Desk Lamp",
            "firmware": "14.1.0(tasmota)",
            "hardware": "ESP8266EX",
            "wifi_rssi": 92,
            "wifi_signal_dbm": -58,
            "uptime": "0T01:02:03",
            "energy": {"power_w": 7, "voltage_v": 120.1, "current_a": 0.06, "total_kwh": 12.5},
        },
    }
    assert len(fetched.calls) == 1
    call = fetched.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == "http://192.168.1.50/cm?cmnd=Status%200"
    assert call["timeout"] == 5.0
    assert call["headers"]["user-agent"].startswith("EvaLocalIoT/0.1")
    assert call["headers"]["referer"] == "http://192.168.1.50/"
    assert "accept" in call["headers"]


def test_tasmota_multichannel_and_flat_state_fallback(tmp_path):
    multichannel = {
        "StatusSTS": {"POWER1": "OFF", "POWER2": "ON", "Wifi": {"RSSI": 70}},
    }
    fetched = FakeFetcher().on("GET", "cmnd=Status%200", multichannel)
    state = _store(tmp_path, fetched, devices=[DESK]).state("desk-lamp")
    assert state["power"] is False
    assert "brightness" not in state
    assert state["raw_summary"]["power_channels"] == {"POWER1": "OFF", "POWER2": "ON"}

    fetched = FakeFetcher()
    fetched.on("GET", "cmnd=Status%200", {"Command": "Unknown"})
    fetched.on("GET", "cmnd=State", {
        "POWER": "ON", "Dimmer": 35, "Color": "#00FF00",
        "Wifi": {"RSSI": 77, "Signal": -61}, "Uptime": "0T01:02:03",
    })
    state = _store(tmp_path, fetched, devices=[DESK]).state("desk-lamp")
    assert state["power"] is True
    assert state["brightness"] == 35
    assert state["color"] == [0, 255, 0]
    assert state["raw_summary"]["wifi_rssi"] == 77
    assert state["raw_summary"]["wifi_signal_dbm"] == -61
    assert [call["url"].split("?")[1] for call in fetched.calls] == [
        "cmnd=Status%200", "cmnd=State",
    ]


def test_tasmota_power_then_dimmer_fallbacks(tmp_path):
    fetched = FakeFetcher()
    fetched.on("GET", "cmnd=Status%200", {"Command": "Unknown"})
    fetched.on("GET", "cmnd=State", {"Command": "Unknown"})
    fetched.on("GET", "cmnd=Power", {"POWER": "ON"})
    fetched.on("GET", "cmnd=Dimmer", {"Dimmer": 60})
    state = _store(tmp_path, fetched, devices=[DESK]).state("desk-lamp")
    assert state["power"] is True
    assert state["brightness"] == 60
    assert [call["url"].split("?")[1] for call in fetched.calls] == [
        "cmnd=Status%200", "cmnd=State", "cmnd=Power", "cmnd=Dimmer",
    ]

    # Power-only device: Dimmer query is unknown, so brightness is simply absent.
    fetched = FakeFetcher()
    fetched.on("GET", "cmnd=Status%200", {"Command": "Unknown"})
    fetched.on("GET", "cmnd=State", {"Command": "Unknown"})
    fetched.on("GET", "cmnd=Power", {"POWER": "OFF"})
    fetched.on("GET", "cmnd=Dimmer", {"Command": "Unknown"})
    state = _store(tmp_path, fetched, devices=[DESK]).state("desk-lamp")
    assert state["power"] is False
    assert "brightness" not in state


def test_tasmota_all_unknown_is_protocol_error(tmp_path):
    fetched = FakeFetcher()
    for needle in ("cmnd=Status%200", "cmnd=State", "cmnd=Power"):
        fetched.on("GET", needle, {"Command": "Unknown"})
    state = _store(tmp_path, fetched, devices=[DESK]).state("desk-lamp")
    assert state["reachable"] is False
    assert state["power"] is None
    assert "Tasmota" in state["error"]
    assert len(fetched.calls) == 3


@pytest.mark.parametrize(
    ("color", "hsb", "expected"),
    [
        ("255,0,0", None, [255, 0, 0]),
        ("255, 64, 32, 0, 0", None, [255, 64, 32]),
        ("0000008679", None, [0, 0, 0]),
        ("#0A141E", None, [10, 20, 30]),
        ("0A141EFF", None, [10, 20, 30]),
        (None, "120,100,100", [0, 255, 0]),
        (None, "240,100,100", [0, 0, 255]),
        ("not-a-color", "0,100,100", [255, 0, 0]),
        (None, None, None),
        ("123", None, None),
    ],
)
def test_tasmota_color_parsing(color, hsb, expected):
    store_mod = submodule("store")
    assert store_mod._parse_tasmota_color(color, hsb) == expected


def test_tasmota_power_and_brightness_with_credentials(tmp_path):
    fetched = FakeFetcher()
    states = {"state": {"POWER": "OFF", "Dimmer": 10, "Color": "0,0,0"}}

    def after_power(request):
        states["state"] = {"POWER": "ON", "Dimmer": 10, "Color": "0,0,0"}
        return {"POWER": "ON"}

    def after_dimmer(request):
        states["state"] = {"POWER": "ON", "Dimmer": 40, "Color": "0,0,0"}
        return {"POWER": "ON", "Dimmer": 40}

    fetched.on("GET", "cmnd=Power%20On", after_power)
    fetched.on("GET", "cmnd=Dimmer%2040", after_dimmer)
    fetched.on("GET", "cmnd=State", lambda request: states["state"])
    device = {**DESK, "username": "admin", "password": "s3cret pw&x=1"}
    store = _store(tmp_path, fetched, devices=[device])

    result = store.power("desk-lamp", True)
    assert result["ok"] is True and result["dry_run"] is False
    assert result["action"] == "power" and result["requested"] == {"on": True}
    assert result["state"]["power"] is True
    assert result["state"]["brightness"] == 10
    assert "s3cret" not in json.dumps(result)
    power_url = fetched.calls[0]["url"]
    assert power_url.startswith("http://192.168.1.50/cm?cmnd=Power%20On&")
    assert "s3cret%20pw%26x%3D1" in power_url
    assert "user=admin" in power_url
    assert fetched.calls[1]["url"].split("?")[1].startswith("cmnd=State&")

    result = store.brightness("desk-lamp", 40)
    assert result["action"] == "brightness" and result["requested"] == {"brightness": 40}
    assert result["state"]["brightness"] == 40
    assert "cmnd=Dimmer%2040" in fetched.calls[2]["url"]


def test_tasmota_password_only_defaults_user_admin(tmp_path):
    fetched = FakeFetcher()
    fetched.on("GET", "cmnd=Status%200", TASMOTA_STATUS0)
    device = {**DESK, "password": "only-password"}
    state = _store(tmp_path, fetched, devices=[device]).state("desk-lamp")
    assert state["reachable"] is True
    assert "user=admin" in fetched.calls[0]["url"]
    assert "password=only-password" in fetched.calls[0]["url"]


def test_tasmota_unknown_dimmer_is_unsupported_and_power_off(tmp_path):
    fetched = FakeFetcher()
    fetched.on("GET", "cmnd=Dimmer%2050", {"Command": "Unknown"})
    fetched.on("GET", "cmnd=Power%20Off", {"POWER": "OFF"})
    fetched.on("GET", "cmnd=State", {"POWER": "OFF"})
    store = _store(tmp_path, fetched, devices=[DESK])

    with pytest.raises(submodule("store").IoTError) as excinfo:
        store.brightness("desk-lamp", 50)
    assert excinfo.value.reason == "unsupported"
    assert "Dimmer" in str(excinfo.value)
    assert len(fetched.calls) == 1

    result = store.power("desk-lamp", False)
    assert result["requested"] == {"on": False}
    assert result["state"]["power"] is False
    assert result["state"]["reachable"] is True


def test_tasmota_state_reread_failure_returns_warning(tmp_path):
    fetched = FakeFetcher()
    fetched.on("GET", "cmnd=Power%20On", {"POWER": "ON"})
    fetched.on("GET", "cmnd=State", _http_error(500))
    store = _store(tmp_path, fetched, devices=[DESK])
    result = store.power("desk-lamp", True)
    assert result["ok"] is True
    assert result["state"] is None
    assert "state re-read failed" in result["warning"]


# ── Shelly ────────────────────────────────────────────────────────────────────


def _shelly_routes(fetcher, status=SHELLY_STATUS, info=SHELLY_INFO):
    fetcher.on("GET", "/rpc/Shelly.GetStatus", status)
    fetcher.on("GET", "/rpc/Shelly.GetDeviceInfo", info)
    return fetcher


def test_shelly_gen2_relay_state_normalization(tmp_path):
    fetched = _shelly_routes(FakeFetcher())
    store = _store(tmp_path, fetched, devices=[RELAY])
    state = store.state("den-relay")
    assert state["reachable"] is True
    assert state["power"] is True
    assert "brightness" not in state
    assert "color" not in state
    assert state["raw_summary"] == {
        "generation": 2,
        "component": "switch:0",
        "model": "SNSW-001P16EU",
        "app": "Plus1PM",
        "firmware": "1.4.4",
        "firmware_id": "20240101-000000/1.4.4-gabcdef",
        "shelly_id": "shellyplus1pm-aabbccddeeff",
        "wifi_rssi_dbm": -55,
        "uptime_seconds": 1234,
        "power_w": 12.5,
        "voltage_v": 230.1,
        "current_a": 0.1,
        "energy_wh": 100.5,
        "temperature_c": 31.2,
    }
    assert [call["url"].split("192.168.1.70")[1] for call in fetched.calls] == [
        "/rpc/Shelly.GetStatus", "/rpc/Shelly.GetDeviceInfo",
    ]
    assert all("referer" not in call["headers"] for call in fetched.calls)


def test_shelly_gen2_dimmer_state_and_component_selection(tmp_path):
    status = {
        "switch:0": {"id": 0, "output": False},
        "light:0": {"id": 0, "output": True, "brightness": 65, "apower": 4.2},
        "sys": {"uptime": 50},
    }
    fetched = FakeFetcher().on("GET", "/rpc/Shelly.GetStatus", status)
    fetched.on("GET", "/rpc/Shelly.GetDeviceInfo", {"id": "shellydimmer-x", "gen": 2, "ver": "2.0.0"})
    state = _store(tmp_path, fetched, devices=[DIMMER]).state("hall-dimmer")
    assert state["power"] is True
    assert state["brightness"] == 65
    assert state["raw_summary"]["component"] == "light:0"
    assert state["raw_summary"]["power_w"] == 4.2
    assert state["raw_summary"]["shelly_id"] == "shellydimmer-x"


def test_shelly_gen2_multichannel_picks_lowest_id(tmp_path):
    status = {
        "switch:2": {"id": 2, "output": True},
        "switch:0": {"id": 0, "output": False},
        "switch:1": {"id": 1, "output": True},
    }
    fetched = FakeFetcher().on("GET", "/rpc/Shelly.GetStatus", status)
    fetched.on("GET", "/rpc/Shelly.GetDeviceInfo", SHELLY_INFO)
    state = _store(tmp_path, fetched, devices=[RELAY]).state("den-relay")
    assert state["power"] is False
    assert state["raw_summary"]["component"] == "switch:0"


def test_shelly_gen2_power_set_switch(tmp_path):
    current = {"status": {"switch:0": {"id": 0, "output": False}, "sys": {"uptime": 10}}}

    def set_switch(request):
        current["status"] = {"switch:0": {"id": 0, "output": True, "apower": 1.5}, "sys": {"uptime": 11}}
        return {"was_on": False}

    fetched = FakeFetcher()
    fetched.on("GET", "/rpc/Switch.Set?id=0&on=true", set_switch)
    fetched.on("GET", "/rpc/Shelly.GetStatus", lambda request: current["status"])
    store = _store(tmp_path, fetched, devices=[RELAY])
    result = store.power("den-relay", True)
    assert result["ok"] is True
    assert result["requested"] == {"on": True}
    assert result["state"]["power"] is True
    assert result["state"]["raw_summary"]["power_w"] == 1.5
    assert [call["url"].split("192.168.1.70")[1] for call in fetched.calls] == [
        "/rpc/Shelly.GetStatus",
        "/rpc/Switch.Set?id=0&on=true",
        "/rpc/Shelly.GetStatus",
    ]
    assert all("GetDeviceInfo" not in call["url"] for call in fetched.calls)


def test_shelly_gen2_power_and_brightness_on_light(tmp_path):
    current = {"status": {"light:0": {"id": 0, "output": True, "brightness": 90}}}

    def set_light(request):
        url = request.full_url
        if "brightness=40" in url:
            current["status"] = {"light:0": {"id": 0, "output": True, "brightness": 40}}
        elif "on=false" in url:
            current["status"] = {"light:0": {"id": 0, "output": False, "brightness": 40}}
        return None  # Light.Set returns JSON null

    fetched = FakeFetcher()
    fetched.on("GET", "/rpc/Light.Set?", set_light)
    fetched.on("GET", "/rpc/Shelly.GetStatus", lambda request: current["status"])
    store = _store(tmp_path, fetched, devices=[DIMMER])

    result = store.power("hall-dimmer", False)
    assert result["state"]["power"] is False
    assert "/rpc/Light.Set?id=0&on=false" in fetched.calls[1]["url"]

    result = store.brightness("hall-dimmer", 40)
    assert result["state"]["brightness"] == 40
    brightness_sets = [
        call for call in fetched.calls if "/rpc/Light.Set?id=0&brightness=40" in call["url"]
    ]
    assert len(brightness_sets) == 1
    assert "on=" not in brightness_sets[0]["url"].split("?")[1]


def test_shelly_gen2_relay_brightness_unsupported_without_set_call(tmp_path):
    fetched = _shelly_routes(FakeFetcher())
    store = _store(tmp_path, fetched, devices=[RELAY])
    with pytest.raises(submodule("store").IoTError) as excinfo:
        store.brightness("den-relay", 30)
    assert excinfo.value.reason == "unsupported"
    assert "relay/switch" in str(excinfo.value)
    assert len(fetched.calls) == 1  # only the GetStatus inspection


def test_shelly_gen2_rpc_error_and_missing_components(tmp_path):
    fetched = FakeFetcher().on(
        "GET", "/rpc/Shelly.GetStatus", {"code": -103, "message": "bad request"}
    )
    state = _store(tmp_path, fetched, devices=[RELAY]).state("den-relay")
    assert state["reachable"] is False
    assert "Shelly RPC error -103: bad request" in state["error"]

    fetched = FakeFetcher()
    fetched.on("GET", "/rpc/Shelly.GetStatus", {"switch:0": {"id": 0, "output": True}})
    fetched.on("GET", "/rpc/Switch.Set?id=0&on=true", {"code": -105, "message": "id 0 not found"})
    store = _store(tmp_path, fetched, devices=[RELAY])
    with pytest.raises(submodule("store").IoTError) as excinfo:
        store.power("den-relay", True)
    assert excinfo.value.reason == "device_error"
    assert "-105" in str(excinfo.value)

    fetched = FakeFetcher().on(
        "GET", "/rpc/Shelly.GetStatus", {"rgbw:0": {"id": 0, "output": True, "rgb": [1, 2, 3]}}
    )
    state = _store(tmp_path, fetched, devices=[RELAY]).state("den-relay")
    assert state["reachable"] is False
    assert "RGBW" in state["error"]

    fetched = FakeFetcher().on("GET", "/rpc/Shelly.GetStatus", {"sys": {"uptime": 5}})
    state = _store(tmp_path, fetched, devices=[RELAY]).state("den-relay")
    assert state["reachable"] is False
    assert "no Shelly switch or light component" in state["error"]


def test_shelly_gen1_fallback_state_power_brightness(tmp_path):
    gen1 = {
        "lights": [{"ison": True, "brightness": 45}],
        "relays": [],
        "device": {"type": "SHDM-2", "mac": "AABB", "hostname": "shelly1-abc"},
        "fw": "20230913-114018/v1.14.0-gcb84623",
        "wifi_sta": {"rssi": -60},
        "uptime": 500,
    }
    fetched = FakeFetcher()
    fetched.on("GET", "/rpc/Shelly.GetStatus", _http_error(404))
    fetched.on("GET", "/status", lambda request: gen1)

    def set_light(request):
        url = request.full_url
        if "turn=off" in url:
            gen1["lights"][0]["ison"] = False
        if "brightness=70" in url:
            gen1["lights"][0]["brightness"] = 70
        return gen1["lights"][0]

    fetched.on("GET", "/light/0?", set_light)
    store = _store(tmp_path, fetched, devices=[DIMMER])

    state = store.state("hall-dimmer")
    assert state["reachable"] is True
    assert state["power"] is True
    assert state["brightness"] == 45
    assert state["raw_summary"] == {
        "generation": 1,
        "component": "light:0",
        "model": "SHDM-2",
        "firmware": "20230913-114018/v1.14.0-gcb84623",
        "wifi_rssi_dbm": -60,
        "uptime_seconds": 500,
    }

    result = store.power("hall-dimmer", False)
    assert result["state"]["power"] is False
    assert any("/light/0?turn=off" in call["url"] for call in fetched.calls)

    result = store.brightness("hall-dimmer", 70)
    assert result["state"]["brightness"] == 70
    assert any("/light/0?brightness=70" in call["url"] for call in fetched.calls)
    assert not any("turn=on&brightness" in call["url"] for call in fetched.calls)


def test_shelly_gen1_relay_fallback_and_unsupported_brightness(tmp_path):
    gen1 = {
        "relays": [{"ison": False}],
        "device": {"type": "SHSW-1"},
        "fw": "20230913-114018/v1.14.0",
        "wifi_sta": {"rssi": -66},
        "uptime": 20,
    }
    fetched = FakeFetcher()
    fetched.on("GET", "/rpc/Shelly.GetStatus", _http_error(404))
    fetched.on("GET", "/status", lambda request: gen1)
    fetched.on("GET", "/relay/0?turn=on", {"ison": True})
    store = _store(tmp_path, fetched, devices=[RELAY])

    state = store.state("den-relay")
    assert state["power"] is False
    assert "brightness" not in state
    assert state["raw_summary"]["component"] == "relay:0"

    with pytest.raises(submodule("store").IoTError) as excinfo:
        store.brightness("den-relay", 20)
    assert excinfo.value.reason == "unsupported"

    result = store.power("den-relay", True)
    assert any("/relay/0?turn=on" in call["url"] for call in fetched.calls)
    # Re-read still reports the simulated old status; state is returned as read.
    assert result["state"]["reachable"] is True


def test_shelly_gen1_fallback_only_on_404(tmp_path):
    fetched = FakeFetcher().on("GET", "/rpc/Shelly.GetStatus", _http_error(500))
    fetched.on("GET", "/status", {"relays": [{"ison": True}]})
    store = _store(tmp_path, fetched, devices=[RELAY])
    state = store.state("den-relay")
    assert state["reachable"] is False
    assert "HTTP 500" in state["error"]
    assert len(fetched.calls) == 1


def test_shelly_device_info_failure_keeps_state(tmp_path):
    fetched = FakeFetcher()
    fetched.on("GET", "/rpc/Shelly.GetStatus", SHELLY_STATUS)
    fetched.on("GET", "/rpc/Shelly.GetDeviceInfo", _http_error(500))
    state = _store(tmp_path, fetched, devices=[RELAY]).state("den-relay")
    assert state["reachable"] is True
    assert state["power"] is True
    assert "model" not in state["raw_summary"]
    assert state["raw_summary"]["component"] == "switch:0"


def test_shelly_state_reread_failure_returns_warning(tmp_path):
    calls = {"n": 0}

    def get_status(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"switch:0": {"id": 0, "output": False}}
        raise _http_error(500)

    fetched = FakeFetcher()
    fetched.on("GET", "/rpc/Shelly.GetStatus", get_status)
    fetched.on("GET", "/rpc/Switch.Set?id=0&on=true", {"was_on": False})
    result = _store(tmp_path, fetched, devices=[RELAY]).power("den-relay", True)
    assert result["ok"] is True
    assert result["state"] is None
    assert "state re-read failed" in result["warning"]


# ── WLED ──────────────────────────────────────────────────────────────────────


def test_wled_state_json_normalization(tmp_path):
    fetched = FakeFetcher().on("GET", "192.168.1.60/json", WLED_JSON)
    state = _store(tmp_path, fetched, devices=[STRIP]).state("strip")
    assert state == {
        "device_id": "strip",
        "kind": "wled",
        "name": "Desk Strip",
        "reachable": True,
        "power": True,
        "brightness": 50,
        "color": [255, 10, 20],
        "effect": {"id": 2, "name": "Rainbow"},
        "raw_summary": {
            "device": "Desk Strip",
            "firmware": "0.15.0",
            "leds": 60,
            "wifi_signal": 80,
            "uptime_seconds": 1234,
            "effect_count": 3,
            "segments": 1,
        },
    }
    assert fetched.calls[0]["url"] == "http://192.168.1.60/json"
    assert "referer" not in fetched.calls[0]["headers"]


def test_wled_state_segment_dict_hex_color_and_json_state_fallback(tmp_path):
    fetched = FakeFetcher()
    fetched.on("GET", "192.168.1.60/json/state", {
        "on": False,
        "bri": 255,
        "seg": {"id": 0, "col": ["FFAA00", [0, 0, 0]], "fx": 0},
    })
    fetched.on("GET", "192.168.1.60/json", _http_error(404))
    state = _store(tmp_path, fetched, devices=[STRIP]).state("strip")
    assert state["power"] is False
    assert state["brightness"] == 100
    assert state["color"] == [255, 170, 0]
    assert state["effect"] == {"id": 0, "name": None}
    assert [call["url"].split("192.168.1.60")[1] for call in fetched.calls] == [
        "/json", "/json/state",
    ]


def test_wled_state_direct_state_body_and_multi_segment(tmp_path):
    body = {
        "on": True,
        "bri": 255,
        "seg": [
            {"id": 1, "col": [[1, 2, 3]], "fx": 5},
            {"id": 0, "col": [[9, 8, 7]], "fx": 1},
        ],
    }
    fetched = FakeFetcher()
    fetched.on("GET", "192.168.1.60/json", body)
    state = _store(tmp_path, fetched, devices=[STRIP]).state("strip")
    assert state["power"] is True
    assert state["brightness"] == 100
    assert state["color"] == [9, 8, 7]
    assert state["effect"] == {"id": 1, "name": None}
    assert state["raw_summary"]["segments"] == 2


def test_wled_state_protocol_errors(tmp_path):
    fetched = FakeFetcher().on("GET", "/json", {"state": {"bri": 10}, "info": {}})
    state = _store(tmp_path, fetched, devices=[STRIP]).state("strip")
    assert state["reachable"] is False
    assert "no readable 'on' field" in state["error"]

    fetched = FakeFetcher().on("GET", "/json", FakeResponse(raw=b"<html>hi</html>"))
    state = _store(tmp_path, fetched, devices=[STRIP]).state("strip")
    assert state["reachable"] is False
    assert "non-JSON" in state["error"]


def test_wled_power_brightness_color_posts_and_verify(tmp_path):
    wled = WledSim()
    fetched = FakeFetcher()
    wled.attach(fetched)
    store = _store(tmp_path, fetched, devices=[STRIP])

    result = store.power("strip", True)
    assert result["ok"] is True and result["requested"] == {"on": True}
    assert result["state"]["power"] is True
    assert wled.posts[-1] == {"on": True}

    result = store.brightness("strip", 50)
    assert result["requested"] == {"brightness": 50}
    assert result["state"]["brightness"] == 50
    assert wled.posts[-1] == {"bri": 128}
    assert result["state"]["reachable"] is True

    store.brightness("strip", 33)
    assert wled.posts[-1] == {"bri": 84}
    store.brightness("strip", 100)
    assert wled.posts[-1] == {"bri": 255}
    store.brightness("strip", 0)
    assert wled.posts[-1] == {"bri": 0}

    result = store.color("strip", [255, 0, 64], 4)
    assert result["requested"] == {"rgb": [255, 0, 64], "effect": 4}
    assert wled.posts[-1] == {"seg": [{"id": 0, "col": [[255, 0, 64]], "fx": 4}]}
    assert result["state"]["color"] == [255, 0, 64]
    assert result["state"]["effect"] == {"id": 4, "name": None}

    result = store.color("strip", [1, 2, 3])
    assert result["requested"] == {"rgb": [1, 2, 3]}
    assert wled.posts[-1] == {"seg": [{"id": 0, "col": [[1, 2, 3]]}]}

    post_calls = [call for call in fetched.calls if call["method"] == "POST"]
    assert len(post_calls) == 7
    for call in post_calls:
        assert call["url"] == "http://192.168.1.60/json/state"
        assert call["headers"]["content-type"] == "application/json"
    assert len([call for call in fetched.calls if call["method"] == "GET"]) == 7


def test_wled_post_success_false_error_and_empty_response(tmp_path):
    for payload, expected in (
        ({"success": False}, "success=false"),
        ({"error": "bad segment"}, "bad segment"),
    ):
        wled = WledSim(post_response=payload)
        fetched = FakeFetcher()
        wled.attach(fetched)
        store = _store(tmp_path, fetched, devices=[STRIP])
        with pytest.raises(submodule("store").IoTError) as excinfo:
            store.power("strip", True)
        assert excinfo.value.reason == "device_error"
        assert expected in str(excinfo.value)

    wled = WledSim(post_response=FakeResponse(raw=b""))
    fetched = FakeFetcher()
    wled.attach(fetched)
    result = _store(tmp_path, fetched, devices=[STRIP]).power("strip", True)
    assert result["ok"] is True


def test_wled_control_state_reread_failure_returns_warning(tmp_path):
    wled = WledSim()

    def get_json(request):
        raise _http_error(500)

    fetched = FakeFetcher()
    wled.attach(fetched)
    fetched.routes = [
        route for route in fetched.routes if not (route[0] == "GET" and route[1] == "/json")
    ]
    fetched.on("GET", "/json", get_json)
    result = _store(tmp_path, fetched, devices=[STRIP]).power("strip", True)
    assert result["ok"] is True
    assert result["state"] is None
    assert "state re-read failed" in result["warning"]


def test_color_is_wled_only_even_in_dry_run(tmp_path):
    tools_mod = submodule("tools")
    fetched = FakeFetcher()
    store = _store(tmp_path, fetched, devices=[DESK, RELAY], dry_run=True)
    for device_id in ("desk-lamp", "den-relay"):
        with pytest.raises(submodule("store").IoTError) as excinfo:
            store.color(device_id, [255, 0, 0])
        assert excinfo.value.reason == "unsupported"
        assert "WLED" in str(excinfo.value)
    assert fetched.calls == []
    services = _services(tmp_path, devices=[DESK])
    error = tools_mod.color(services, tools_mod.ColorParams(device_id="desk-lamp", rgb=[1, 2, 3]))
    assert isinstance(error, ToolError) and error.details["reason"] == "unsupported"


# ── validation and dry run ───────────────────────────────────────────────────


@pytest.mark.parametrize("bad", [-1, 101, "50", 50.0, True, None])
def test_brightness_validation(tmp_path, bad):
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher(), devices=[DESK])
    with pytest.raises(store_mod.IoTError) as excinfo:
        store.brightness("desk-lamp", bad)
    assert excinfo.value.reason == "invalid_args"


@pytest.mark.parametrize(
    "bad",
    [
        [256, 0, 0],
        [-1, 0, 0],
        [1, 2],
        [1, 2, 3, 4],
        ["1", "2", "3"],
        [True, 0, 0],
        None,
        "255,0,0",
    ],
)
def test_color_rgb_validation(tmp_path, bad):
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher(), devices=[STRIP])
    with pytest.raises(store_mod.IoTError) as excinfo:
        store.color("strip", bad)
    assert excinfo.value.reason == "invalid_args"


@pytest.mark.parametrize("bad", [-1, 256, "3", True, 3.0])
def test_color_effect_validation(tmp_path, bad):
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher(), devices=[STRIP])
    with pytest.raises(store_mod.IoTError) as excinfo:
        store.color("strip", [1, 2, 3], bad)
    assert excinfo.value.reason == "invalid_args"


def test_dry_run_plans_without_sending(tmp_path):
    fetched = FakeFetcher()
    store = _store(tmp_path, fetched, devices=[DESK, STRIP], dry_run=True)
    result = store.power("desk-lamp", True)
    assert result == {
        "ok": True,
        "dry_run": True,
        "sent": False,
        "device_id": "desk-lamp",
        "kind": "tasmota",
        "action": "power",
        "requested": {"on": True},
        "note": "dry_run is enabled; no request was sent to the device.",
    }
    result = store.brightness("strip", 25)
    assert result["dry_run"] is True and result["requested"] == {"brightness": 25}
    result = store.color("strip", [10, 20, 30], 2)
    assert result["requested"] == {"rgb": [10, 20, 30], "effect": 2}
    assert fetched.calls == []


# ── tools through TestHost ───────────────────────────────────────────────────


def test_tools_end_to_end_with_testhost(tmp_path, monkeypatch):
    module = load_package()
    wled = WledSim()
    fetched = FakeFetcher()
    wled.attach(fetched)
    fetched.on("GET", "192.168.1.50/cm?cmnd=Status%200", TASMOTA_STATUS0)
    _patch_transport(monkeypatch, fetched)

    fake = _fake_services(tmp_path, devices=[DESK, STRIP])
    with TestHost(module.plugin, services=fake, plugin_id="local-iot") as host:
        status = host.call_tool("iot_status", {})
        assert status["device_count"] == 2 and status["ok"] is True

        devices = host.call_tool("iot_devices", {})
        assert devices["count"] == 2

        probed = host.call_tool("iot_devices", {"probe": True})
        by_id = {row["device_id"]: row for row in probed["devices"]}
        assert by_id["desk-lamp"]["state"]["power"] is True
        assert by_id["strip"]["state"]["power"] is False

        state = host.call_tool("iot_state", {"device_id": "strip"})
        assert state["reachable"] is True and state["color"] == [0, 0, 0]

        result = host.call_tool("iot_power", {"device_id": "strip", "on": True})
        assert result["ok"] is True and result["state"]["power"] is True

        result = host.call_tool("iot_brightness", {"device_id": "strip", "brightness": 50})
        assert result["state"]["brightness"] == 50

        result = host.call_tool(
            "iot_color", {"device_id": "strip", "rgb": [0, 128, 255], "effect": 1}
        )
        assert result["state"]["color"] == [0, 128, 255]
        assert result["state"]["effect"] == {"id": 1, "name": "Blink"}

        error = host.call_tool("iot_state", {"device_id": "nope"})
        assert isinstance(error, ToolError)
        assert error.details["reason"] == "unknown_device"

        error = host.call_tool("iot_color", {"device_id": "desk-lamp", "rgb": [1, 2, 3]})
        assert isinstance(error, ToolError)
        assert error.details["reason"] == "unsupported"

        error = host.call_tool("iot_color", {"device_id": "strip", "rgb": [300, 0, 0]})
        assert isinstance(error, ToolError)
        assert error.details["reason"] == "invalid_args"


def test_tools_reject_bad_argument_types_and_extra_fields(tmp_path, monkeypatch):
    module = load_package()
    fetched = FakeFetcher()
    _patch_transport(monkeypatch, fetched)
    fake = _fake_services(tmp_path, devices=[STRIP])
    with TestHost(module.plugin, services=fake, plugin_id="local-iot") as host:
        with pytest.raises(ArgumentError):
            host.call_tool("iot_power", {"device_id": "strip", "on": "yes"})
        with pytest.raises(ArgumentError):
            host.call_tool("iot_brightness", {"device_id": "strip", "brightness": 150})
        with pytest.raises(ArgumentError):
            host.call_tool("iot_state", {"device_id": "strip", "host": "192.168.1.60"})
        with pytest.raises(ArgumentError):
            host.call_tool("iot_devices", {"probe": "yes"})
        with pytest.raises(ArgumentError):
            host.call_tool("iot_color", {"device_id": "strip", "rgb": [1, 2]})
        with pytest.raises(ArgumentError):
            host.call_tool("iot_state", {})
    assert fetched.calls == []


def test_tool_boundary_catches_unexpected_exceptions(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    services = _services(tmp_path, devices=[DESK, STRIP])

    def boom(*args, **kwargs):
        raise RuntimeError("internal-secret-detail")

    monkeypatch.setattr(store_mod.IoTStore, "status", boom)
    monkeypatch.setattr(store_mod.IoTStore, "devices", boom)
    monkeypatch.setattr(store_mod.IoTStore, "state", boom)
    monkeypatch.setattr(store_mod.IoTStore, "power", boom)
    monkeypatch.setattr(store_mod.IoTStore, "brightness", boom)
    monkeypatch.setattr(store_mod.IoTStore, "color", boom)

    results = [
        tools_mod.status(services),
        tools_mod.devices(services, tools_mod.DevicesParams(probe=False)),
        tools_mod.state(services, tools_mod.DeviceParams(device_id="desk-lamp")),
        tools_mod.power(services, tools_mod.PowerParams(device_id="desk-lamp", on=True)),
        tools_mod.brightness(services, tools_mod.BrightnessParams(device_id="strip", brightness=10)),
        tools_mod.color(services, tools_mod.ColorParams(device_id="strip", rgb=[1, 2, 3])),
    ]
    for result in results:
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "error"
        assert "internal-secret-detail" not in result.message
        assert "RuntimeError" in result.message


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_status_devices_and_state(tmp_path, monkeypatch):
    module = load_package()
    fetched = FakeFetcher()
    fetched.on("GET", "192.168.1.50/cm?cmnd=Status%200", TASMOTA_STATUS0)
    WledSim().attach(fetched)
    _patch_transport(monkeypatch, fetched)
    services = _services(tmp_path, devices=[DESK, STRIP])
    ctx = _ctx(services)
    status_cmd = _cli_handler(module, "iot status")
    devices_cmd = _cli_handler(module, "iot devices")
    state_cmd = _cli_handler(module, "iot state")

    text = status_cmd(ctx, {}).text
    assert "Local IoT: 2 device(s) [tasmota=1, wled=1]" in text
    assert "timeout 5s" in text
    assert "dry_run=false" in text
    assert "desk-lamp [tasmota] Desk Lamp" in text
    assert "Policy: registry-only ids" in text
    assert "192.168.1.50" not in text
    payload = json.loads(status_cmd(ctx, {"json": True}).text)
    assert payload["device_count"] == 2

    text = devices_cmd(ctx, {}).text
    assert "Devices: 2" in text
    assert "desk-lamp [tasmota] Desk Lamp — http://192.168.1.50" in text
    assert "strip [wled] Desk Strip — http://192.168.1.60" in text
    payload = json.loads(devices_cmd(ctx, {"json": True}).text)
    assert payload["count"] == 2

    text = devices_cmd(ctx, {"probe": True}).text
    assert "power ON · brightness 80% · color #FF8000 · load 7 W" in text
    assert "strip [wled] Desk Strip" in text and "power OFF" in text

    result = state_cmd(ctx, {"device_id": "desk-lamp"})
    assert result.status == 0
    assert result.text.startswith("✓ desk-lamp [tasmota] Desk Lamp: power ON · brightness 80%")
    payload = json.loads(state_cmd(ctx, {"device_id": "desk-lamp", "json": True}).text)
    assert payload["color"] == [255, 128, 0]

    error = state_cmd(ctx, {"device_id": "nope"})
    assert error.status == 1 and error.text.startswith("✗ Unknown device 'nope'")


def test_cli_state_unreachable_and_errors(tmp_path, monkeypatch):
    module = load_package()
    fetched = FakeFetcher().on("GET", "/json", _http_error(500))
    _patch_transport(monkeypatch, fetched)
    ctx = _ctx(_services(tmp_path, devices=[STRIP]))
    state_cmd = _cli_handler(module, "iot state")
    result = state_cmd(ctx, {"device_id": "strip"})
    assert result.status == 1
    assert result.text.startswith("✗ strip: device returned HTTP 500")

    bad_services = _services(tmp_path, devices=[])
    bad_services.settings.set("devices", "{bad")
    devices_cmd = _cli_handler(module, "iot devices")
    result = devices_cmd(_ctx(bad_services), {})
    assert result.status == 1 and result.text.startswith("✗ devices setting is not valid JSON")


def test_cli_power_brightness_color_and_validation(tmp_path, monkeypatch):
    module = load_package()
    wled = WledSim()
    fetched = FakeFetcher()
    wled.attach(fetched)
    current = {"state": {"POWER": "ON", "Dimmer": 50}}

    def after_power(request):
        current["state"] = {"POWER": "ON", "Dimmer": 50}
        return {"POWER": "ON"}

    def power_off(request):
        current["state"] = {"POWER": "OFF", "Dimmer": 50}
        return {"POWER": "OFF"}

    fetched.on("GET", "cmnd=Power%20On", after_power)
    fetched.on("GET", "cmnd=Power%20Off", power_off)
    fetched.on("GET", "cmnd=Dimmer%2060", {"POWER": "ON", "Dimmer": 60})
    fetched.on("GET", "cmnd=State", lambda request: current["state"])
    _patch_transport(monkeypatch, fetched)
    ctx = _ctx(_services(tmp_path, devices=[DESK, STRIP]))
    power_cmd = _cli_handler(module, "iot power")
    brightness_cmd = _cli_handler(module, "iot brightness")
    color_cmd = _cli_handler(module, "iot color")

    result = power_cmd(ctx, {"device_id": "desk-lamp", "state": "on"})
    assert result.status == 0
    assert result.text.startswith("✓ desk-lamp power on · power ON · brightness 50%")

    result = power_cmd(ctx, {"device_id": "strip", "state": "on"})
    assert result.status == 0
    assert "✓ strip power on · power ON" in result.text

    result = brightness_cmd(ctx, {"device_id": "strip", "level": 25})
    assert result.status == 0
    assert "✓ strip brightness 25%" in result.text
    assert "brightness 25%" in result.text

    result = color_cmd(ctx, {"device_id": "strip", "r": 255, "g": 0, "b": 128, "effect": 2})
    assert result.status == 0
    assert result.text.startswith("✓ strip color #FF0080 effect 2")
    assert "color #FF0080 · effect 2 (Rainbow)" in result.text

    result = power_cmd(ctx, {"device_id": "nope", "state": "on"})
    assert result.status == 1 and result.text.startswith("✗ Unknown device 'nope'")

    result = brightness_cmd(ctx, {"device_id": "desk-lamp", "level": 150})
    assert result.status == 1 and result.text == "✗ brightness must be an integer from 0 to 100."

    result = color_cmd(ctx, {"device_id": "desk-lamp", "r": 1, "g": 2, "b": 3})
    assert result.status == 1 and result.text.startswith("✗ desk-lamp: iot_color is supported for WLED")

    result = color_cmd(ctx, {"device_id": "strip", "r": 300, "g": 0, "b": 0})
    assert result.status == 1 and result.text.startswith("✗ rgb values must be integers")


def test_cli_dry_run_and_root_help(tmp_path, monkeypatch):
    module = load_package()
    fetched = FakeFetcher()
    _patch_transport(monkeypatch, fetched)
    ctx = _ctx(_services(tmp_path, devices=[DESK, STRIP], dry_run=True))
    power_cmd = _cli_handler(module, "iot power")
    result = power_cmd(ctx, {"device_id": "desk-lamp", "state": "on"})
    assert result.status == 0
    assert result.text.startswith("Dry run: desk-lamp power {'on': True} — dry_run is enabled")
    payload = json.loads(power_cmd(ctx, {"device_id": "desk-lamp", "state": "on", "json": True}).text)
    assert payload["dry_run"] is True and payload["sent"] is False
    assert fetched.calls == []

    root = _cli_handler(module, "iot")
    result = root(ctx, {})
    assert result.status == 0
    assert "Usage: eva iot status [--json]" in result.text
