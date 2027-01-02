"""Roku Remote hardening: guard edges, XML quirks, transport, errors, CLI edges (offline)."""
from __future__ import annotations

import errno
import json
import socket
import types
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import TestHost

from roku_remote_test_support import load_package, submodule
from test_roku_remote import (
    APPS_XML,
    BEDROOM,
    DEVICE_INFO_XML,
    ROKU,
    FakeFetcher,
    FakeResponse,
    _cli_handler,
    _ctx,
    _fake_services,
    _http_error,
    _patch_transport,
    _services,
    _store,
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
        ("roku.local..", "roku.local"),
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
        "roku..local",
        "roku.local-",
        "roku.-local",
        "a" * 64 + ".local",
        "a" * 300,
        "roku.local/path",
        "roku.local:8060",
        "Roku.Local?",
        "\u00e9.local",
    ],
)
def test_host_shapes_rejected(raw):
    store_mod = submodule("store")
    with pytest.raises(store_mod.RokuError) as excinfo:
        store_mod.validate_host(raw)
    assert excinfo.value.reason == "unsafe_host"


# ── registry edges ───────────────────────────────────────────────────────────


def test_registry_accepts_raw_list_and_id_boundaries():
    store_mod = submodule("store")
    ok_id = "a" + "b" * 62 + "1"  # 64 chars
    registry = store_mod.parse_registry([
        {"id": ok_id, "host": "192.168.1.60", "port": " 8060 "},
        {"id": "bad/id", "host": "192.168.1.60"},
        {"id": "-leading", "host": "192.168.1.60"},
        {"id": "has space", "host": "192.168.1.60"},
        {"id": "x" * 65, "host": "192.168.1.60"},
        {"id": "empty-name", "host": "192.168.1.60", "name": "   "},
        {"id": "float-port", "host": "192.168.1.60", "port": 8060.0},
        {"id": "bool-port", "host": "192.168.1.60", "port": True},
        {"id": "neg-port", "host": "192.168.1.60", "port": "-1"},
        {"id": "blank-port", "host": "192.168.1.60", "port": ""},
        {"id": "none-port", "host": "192.168.1.60", "port": None},
    ])
    assert [d.id for d in registry.devices] == [ok_id, "empty-name", "blank-port", "none-port"]
    devices = {d.id: d for d in registry.devices}
    assert devices[ok_id].port == 8060
    assert devices["empty-name"].name == "empty-name"
    assert devices["blank-port"].port is None and devices["none-port"].port is None
    assert len(registry.errors) == 7


def test_registry_max_devices_boundary():
    store_mod = submodule("store")
    at_limit = [{"id": f"r{i}", "host": "192.168.1.60"} for i in range(store_mod.MAX_DEVICES)]
    registry = store_mod.parse_registry(json.dumps(at_limit))
    assert registry.config_error is None and len(registry.devices) == store_mod.MAX_DEVICES
    over = at_limit + [{"id": "one-too-many", "host": "192.168.1.60"}]
    assert "at most" in (store_mod.parse_registry(json.dumps(over)).config_error or "")


def test_registry_error_entries_keep_bounded_ids():
    store_mod = submodule("store")
    registry = store_mod.parse_registry([
        {"id": "x" * 100, "host": "8.8.8.8"},
        {"host": "192.168.1.60"},
    ])
    assert registry.errors[0]["id"] == "x" * 64
    assert "id" not in registry.errors[1]


def test_settings_without_services_settings_uses_defaults():
    store_mod = submodule("store")
    store = store_mod.RokuStore(types.SimpleNamespace())
    status = store.status()
    assert status["device_count"] == 0
    assert status["settings"] == {"request_timeout_seconds": 10, "default_port": 8060}


def test_settings_get_errors_and_non_finite_values_fall_back():
    store_mod = submodule("store")

    class BadSettings:
        def get(self, key, default=None):
            raise RuntimeError("nope")

    assert store_mod.RokuStore(types.SimpleNamespace(settings=BadSettings())).status()[
        "settings"
    ]["request_timeout_seconds"] == 10
    for raw in (float("nan"), float("inf"), float("-inf"), "nan", object()):
        services = types.SimpleNamespace(settings={"request_timeout_seconds": raw})
        assert store_mod.RokuStore(services).status()["settings"][
            "request_timeout_seconds"
        ] == 10
    services = types.SimpleNamespace(settings={"request_timeout_seconds": " 12 "})
    assert store_mod.RokuStore(services).status()["settings"][
        "request_timeout_seconds"
    ] == 12


# ── XML parsing edges ────────────────────────────────────────────────────────


def test_device_info_field_truncation_and_empty_element_fallback(tmp_path):
    xml = (
        "<device-info>"
        "<friendly-device-name>   </friendly-device-name>"
        "<user-device-name>Fallback Name</user-device-name>"
        f"<model-name>{'M' * 300}</model-name>"
        "<is-tv>1</is-tv>"
        "<power-mode/>"
        "</device-info>"
    )
    info = _store(tmp_path, FakeFetcher().on("GET", "/query/device-info", xml)).device_info(
        "living-room"
    )
    assert info["friendly_name"] == "Fallback Name"
    assert len(info["model_name"]) == 80 and info["model_name"] == "M" * 80
    assert info["is_tv"] is True
    assert info["power_mode"] is None


def test_device_info_boolean_variants(tmp_path):
    cases = [
        ("true", True), ("TRUE", True), ("1", True), ("yes", True),
        ("false", False), ("FALSE", False), ("0", False), ("no", False),
        ("maybe", None), ("", None),
    ]
    for raw, expected in cases:
        xml = f"<device-info><is-tv>{raw}</is-tv></device-info>"
        info = _store(
            tmp_path, FakeFetcher().on("GET", "/query/device-info", xml)
        ).device_info("living-room")
        assert info["is_tv"] is expected, raw


def test_trailing_garbage_and_uppercase_doctype_rejected(tmp_path):
    store_mod = submodule("store")
    for body in (
        b"<device-info></device-info>garbage",
        b"<!doctype foo><device-info/>",
    ):
        fetched = FakeFetcher().on("GET", "/query/device-info", FakeResponse(raw=body))
        with pytest.raises(store_mod.RokuError) as excinfo:
            _store(tmp_path, fetched).device_info("living-room")
        assert excinfo.value.reason == "protocol"


def test_escaped_entity_text_is_not_treated_as_doctype(tmp_path):
    xml = "<device-info><friendly-device-name>&lt;!DOCTYPE harmless&gt;</friendly-device-name></device-info>"
    info = _store(tmp_path, FakeFetcher().on("GET", "/query/device-info", xml)).device_info(
        "living-room"
    )
    assert info["friendly_name"] == "<!DOCTYPE harmless>"


# ── apps edges ────────────────────────────────────────────────────────────────


def test_apps_truncates_and_skips_edge_entries(tmp_path):
    xml = (
        "<apps>"
        f"<app id='123' type='{'t' * 50}' version='{'v' * 50}'>{'N' * 100}</app>"
        "<app id='dup' type='appl' version='1'>First</app>"
        "<app id='dup' type='appl' version='2'>Second</app>"
        "<app id='nested'>Outer<inner/></app>"
        "</apps>"
    )
    result = _store(tmp_path, FakeFetcher().on("GET", "/query/apps", xml)).apps("living-room")
    assert result["count"] == 4
    first = result["apps"][0]
    assert first["name"] == "N" * 80
    assert len(first["type"]) == 40 and len(first["version"]) == 40
    assert [a["name"] for a in result["apps"] if a["id"] == "dup"] == ["First", "Second"]
    # Element text is direct text only; nested children do not break parsing.
    assert result["apps"][3]["name"] == "Outer"


def test_apps_finds_nested_app_elements_under_namespace(tmp_path):
    xml = (
        "<ns:apps xmlns:ns='http://example.invalid/ecp'>"
        "<ns:app id='7' type='appl' version='1.2'>Browser</ns:app>"
        "</ns:apps>"
    )
    result = _store(tmp_path, FakeFetcher().on("GET", "/query/apps", xml)).apps("living-room")
    assert result["apps"] == [{"id": "7", "name": "Browser", "version": "1.2", "type": "appl"}]


# ── launch and key edges ─────────────────────────────────────────────────────


def test_launch_name_matching_unicode_and_duplicates(tmp_path):
    xml = (
        "<apps>"
        "<app id='1' type='appl' version='1'>Café</app>"
        "<app id='2' type='appl' version='1'>CAFÉ</app>"
        "<app id='3' type='appl' version='1'>Netflix</app>"
        "</apps>"
    )
    fetched = FakeFetcher()
    fetched.on("GET", "/query/apps", xml)
    fetched.on("POST", "/launch/", FakeResponse(raw=b""))
    result = _store(tmp_path, fetched).launch("living-room", app_name="  café ")
    assert result["app_id"] == "1" and result["app_name"] == "Café"


def test_launch_app_id_dotted_and_dev_allowed(tmp_path):
    for app_id in ("dev", "tvinput.hdmi1"):
        fetched = FakeFetcher().on("POST", f"/launch/{app_id}", FakeResponse(raw=b""))
        result = _store(tmp_path, fetched).launch("living-room", app_id=app_id)
        assert result["app_id"] == app_id
        assert fetched.calls[0]["url"] == f"http://192.168.1.60:8060/launch/{app_id}"


def test_launch_suggestions_are_capped(tmp_path):
    xml = "<apps>" + "".join(
        f"<app id='{i}' type='appl' version='1'>Netflix{i}</app>" for i in range(7)
    ) + "</apps>"
    store_mod = submodule("store")
    fetched = FakeFetcher().on("GET", "/query/apps", xml)
    with pytest.raises(store_mod.RokuError) as excinfo:
        _store(tmp_path, fetched).launch("living-room", app_name="Netflx")
    assert excinfo.value.details["suggestions"].count("(") <= 5
    assert "Netflix" in excinfo.value.details["suggestions"]
    # Casefold-only match must not be reported as missing.
    assert excinfo.value.reason == "app_not_found"


def test_every_allowlisted_key_can_be_sent(tmp_path):
    store_mod = submodule("store")
    assert len(store_mod.ALLOWED_KEYS) == 21
    for key in store_mod.ALLOWED_KEYS:
        fetched = FakeFetcher().on("POST", f"/keypress/{key}", FakeResponse(raw=b""))
        result = _store(tmp_path, fetched).key("living-room", key.lower())
        assert result["key"] == key
        assert fetched.calls[0]["url"].endswith(f"/keypress/{key}")


def test_invalid_key_messages_strip_control_characters(tmp_path):
    store_mod = submodule("store")
    with pytest.raises(store_mod.RokuError) as excinfo:
        _store(tmp_path, FakeFetcher()).key("living-room", "Li\nt_a")
    assert "\n" not in str(excinfo.value)
    assert excinfo.value.reason == "invalid_key"


# ── search edges ─────────────────────────────────────────────────────────────


def test_search_roundtrips_reserved_and_unicode_query(tmp_path):
    raw_query = 'a?b=c&d#e + f%20 "quoted" café'
    fetched = FakeFetcher().on("POST", "/search?", FakeResponse(raw=b""))
    result = _store(tmp_path, fetched).search("living-room", raw_query, "channel")
    assert result["query"] == raw_query and result["search_type"] == "channel"
    query = urllib.parse.urlsplit(fetched.calls[0]["url"]).query
    assert urllib.parse.parse_qs(query, keep_blank_values=True) == {
        "title": [raw_query],
        "type": ["channel"],
    }


def test_search_normalizes_whitespace_in_query(tmp_path):
    fetched = FakeFetcher().on("POST", "/search?", FakeResponse(raw=b""))
    result = _store(tmp_path, fetched).search("living-room", "  Star \n  Wars\t ")
    assert result["query"] == "Star Wars"
    query = urllib.parse.urlsplit(fetched.calls[0]["url"]).query
    assert urllib.parse.parse_qs(query)["title"] == ["Star Wars"]


# ── HTTP and response edges ──────────────────────────────────────────────────


def test_response_with_only_code_attribute_and_string_status(tmp_path):
    class CodeOnly:
        code = "204"

        def read(self, size=-1):
            return DEVICE_INFO_XML.encode("utf-8")

        def close(self):
            self.closed = True

    fetched = FakeFetcher().on("GET", "/query/device-info", lambda request: CodeOnly())
    info = _store(tmp_path, fetched).device_info("living-room")
    assert info["friendly_name"] == "Living Room Roku"


def test_exact_body_cap_is_allowed_and_one_over_is_rejected(tmp_path):
    store_mod = submodule("store")
    payload = b"x" * store_mod.MAX_BODY_BYTES
    fetched = FakeFetcher().on("GET", "/query/apps", FakeResponse(raw=payload))
    with pytest.raises(store_mod.RokuError) as excinfo:
        _store(tmp_path, fetched).apps("living-room")
    # A body of exactly the cap that is not XML fails as malformed XML, not size.
    assert excinfo.value.reason == "protocol"
    assert "malformed XML" in str(excinfo.value)

    over = b"x" * (store_mod.MAX_BODY_BYTES + 1)
    fetched = FakeFetcher().on("GET", "/query/apps", FakeResponse(raw=over))
    with pytest.raises(store_mod.RokuError) as excinfo:
        _store(tmp_path, fetched).apps("living-room")
    assert "exceeds" in str(excinfo.value)


def test_http_error_other_codes_and_etimedout():
    store_mod = submodule("store")
    assert store_mod._net_detail(urllib.error.URLError(OSError(0, "x"))) == "network error"
    assert store_mod._net_detail(urllib.error.URLError(OSError(errno.ETIMEDOUT, "slow"))) == "timed out"
    assert store_mod._net_detail(socket.timeout("x")) == "timed out"
    api = store_mod.RokuStore.__new__(store_mod.RokuStore)
    device = store_mod.Device(id="living-room", host="192.168.1.60", port=None, name="Living Room TV")
    mapped = api._http_error(device, 418)
    assert mapped.reason == "http" and "HTTP 418" in str(mapped)


# ── tool and CLI edges ───────────────────────────────────────────────────────


def test_tool_unknown_app_suggestions_in_details(tmp_path, monkeypatch):
    module = load_package()
    fetched = FakeFetcher()
    fetched.on("GET", "/query/apps", APPS_XML)
    fetched.on("POST", "/search?", FakeResponse(raw=b"", status=404))
    _patch_transport(monkeypatch, fetched)
    with TestHost(
        module.plugin, services=_fake_services(tmp_path), plugin_id="roku-remote"
    ) as host:
        error = host.call_tool(
            "roku_launch", {"device_id": "living-room", "app_name": "Netflx"}
        )
        assert isinstance(error, ToolError)
        assert error.details["reason"] == "app_not_found"
        assert "Netflix (12)" in error.details["suggestions"]
        assert error.details["suggestions"].__class__ is str

        error = host.call_tool(
            "roku_search", {"device_id": "living-room", "query": "Star Wars", "search_type": "movie"}
        )
        assert isinstance(error, ToolError)
        assert error.details["reason"] == "unsupported"
        assert "Roku OS 12.0" in error.message


def test_cli_launch_dev_and_unknown_name(tmp_path, monkeypatch):
    module = load_package()
    fetched = FakeFetcher()
    fetched.on("POST", "/launch/dev", FakeResponse(raw=b""))
    fetched.on("GET", "/query/apps", APPS_XML)
    _patch_transport(monkeypatch, fetched)
    ctx = _ctx(_services(tmp_path))
    launch_cmd = _cli_handler(module, "roku launch")

    result = launch_cmd(ctx, {"device_id": "living-room", "app": "dev"})
    assert result.status == 0 and result.text == "✓ living-room launch sent (app dev)"

    result = launch_cmd(ctx, {"device_id": "living-room", "app": "Netflx"})
    assert result.status == 1
    assert result.text.startswith("✗ living-room: no installed app named 'Netflx'")
    assert "Netflix (12)" in result.text


def test_cli_devices_probe_json_and_invalid_registry_entries(tmp_path, monkeypatch):
    module = load_package()
    fetched = FakeFetcher().on("GET", "/query/device-info", DEVICE_INFO_XML)
    _patch_transport(monkeypatch, fetched)
    services = _services(tmp_path, devices=[ROKU, {"id": "bad", "host": "10.0.0.0/8"}])
    ctx = _ctx(services)
    devices_cmd = _cli_handler(module, "roku devices")
    result = devices_cmd(ctx, {"probe": True})
    assert result.status == 0
    assert "invalid bad: device host must be a private/local IPv4 address" in result.text
    payload = json.loads(devices_cmd(ctx, {"probe": True, "json": True}).text)
    assert payload["devices"][0]["info"]["friendly_name"] == "Living Room Roku"
    assert payload["invalid"][0]["id"] == "bad"


def test_cli_search_defaults_and_json(tmp_path, monkeypatch):
    module = load_package()
    fetched = FakeFetcher().on("POST", "/search?", FakeResponse(raw=b""))
    _patch_transport(monkeypatch, fetched)
    ctx = _ctx(_services(tmp_path))
    search_cmd = _cli_handler(module, "roku search")
    result = search_cmd(ctx, {"device_id": "living-room", "query": "Dune"})
    assert result.status == 0
    assert "type movie" in result.text
    result = search_cmd(ctx, {"device_id": "living-room", "query": "Dune", "type": "game"})
    assert "type game" in result.text
    payload = json.loads(
        search_cmd(ctx, {"device_id": "living-room", "query": "Dune", "json": True}).text
    )
    assert payload["search_type"] == "movie" and payload["state_changing"] is True


def test_cli_status_json_has_no_device_urls(tmp_path):
    module = load_package()
    ctx = _ctx(_services(tmp_path))
    status_cmd = _cli_handler(module, "roku status")
    payload = json.loads(status_cmd(ctx, {"json": True}).text)
    raw = json.dumps(payload)
    assert "192.168.1.60" not in raw and "192.168.1.61" not in raw
    assert payload["policy"]["hosts_from_tools"] is False
