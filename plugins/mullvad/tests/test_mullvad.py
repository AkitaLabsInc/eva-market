"""Offline tests for the Mullvad plugin (fake HTTP + fake command runner)."""

from __future__ import annotations

import importlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "mullvad"

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

ACCOUNT = "1234567890123456"
TOKEN = "test-access-token-do-not-print"

RELAYS_V2 = {
    "locations": {
        "ca-tor": {"country": "Canada", "city": "Toronto"},
        "nl-ams": {"country": "Netherlands", "city": "Amsterdam"},
    },
    "wireguard": {
        "ipv4_gateway": "10.64.0.1",
        "port_ranges": [{"first": 51820, "last": 51820}],
        "relays": [
            {"hostname": "ca-tor-wg-101", "location": "ca-tor", "active": True,
             "ipv4_addr_in": "192.0.2.10", "ipv6_addr_in": "2001:db8::10",
             "public_key": "RELAYPUBKEY00000000000000000000000000000=", "include_in_country": True},
            {"hostname": "ca-tor-wg-102", "location": "ca-tor", "active": False,
             "ipv4_addr_in": "192.0.2.11", "ipv6_addr_in": "2001:db8::11",
             "public_key": "RELAYPUBKEY11111111111111111111111111111=", "include_in_country": True},
            {"hostname": "nl-ams-wg-201", "location": "nl-ams", "active": True,
             "ipv4_addr_in": "192.0.2.20", "ipv6_addr_in": "2001:db8::20",
             "public_key": "RELAYPUBKEY22222222222222222222222222222=", "include_in_country": True},
        ],
    },
}

RELAYS = RELAYS_V2


def _plugin():
    name = "eva_mullvad_plugin"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _sub(name: str):
    _plugin()
    return importlib.import_module(f"eva_mullvad_plugin.{name}")


class _Resp:
    def __init__(self, status, payload):
        self.status = status
        self.headers = {}
        self.body = json.dumps(payload).encode()

    def json(self):
        return json.loads(self.body)


class FakeHttp:
    def __init__(self):
        self.calls = []

    def request(self, method, url, *, headers=None, json=None, content=None, auth=None, timeout=30.0):
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "json": json})
        if url.endswith("/auth/v1/token"):
            if json and json.get("account_number") == ACCOUNT:
                return _Resp(200, {"access_token": TOKEN})
            return _Resp(400, {"detail": "bad account"})
        if url.endswith("/accounts/v1/devices"):
            if (headers or {}).get("Authorization") != f"Bearer {TOKEN}":
                return _Resp(401, {"detail": "bad token"})
            return _Resp(201, {
                "name": "tidy-otter", "pubkey": json["pubkey"],
                "ipv4_address": "10.64.0.2/32", "ipv6_address": "fc00:bbbb:bbbb:bb01::2/128",
                "hijack_dns": bool(json.get("hijack_dns")),
            })
        if "/relays/wireguard/v2" in url:
            if getattr(self, "v2_down", False):
                return _Resp(404, {})
            return _Resp(200, RELAYS_V2)
        if "/relays/wireguard/v1" in url:
            return _Resp(200, {"countries": [{"code": "ca", "name": "Canada", "cities": [
                {"code": "tor", "name": "Toronto", "relays": [
                    {"hostname": "ca-tor-wg-101", "active": True, "ipv4_addr_in": "192.0.2.10",
                     "ipv6_addr_in": "2001:db8::10",
                     "public_key": "RELAYPUBKEY00000000000000000000000000000="}]}]}]})
        return _Resp(404, {})


class FakeRunner:
    def __init__(self):
        self.calls = []
        self.wg_up = False

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        base = Path(argv[0]).name
        if base == "wg" and len(argv) > 1 and argv[1] == "genkey":
            return subprocess.CompletedProcess(argv, 0, "FAKEPRIVATEKEY=\n", "")
        if base == "wg" and len(argv) > 1 and argv[1] == "pubkey":
            return subprocess.CompletedProcess(argv, 0, "FAKEPUBLICKEY=\n", "")
        if base == "wg" and len(argv) > 2 and argv[1] == "show":
            if not self.wg_up:
                return subprocess.CompletedProcess(argv, 1, "", "Unable to access interface\n")
            return subprocess.CompletedProcess(argv, 0,
                "interface: mullvad\n  public key: FAKEPUBLICKEY=\n  listening port: 51820\n\n"
                "peer: RELAYPUBKEY00000000000000000000000000000=\n  endpoint: 192.0.2.10:51820\n"
                "  allowed ips: 0.0.0.0/0, ::/0\n  latest handshake: 1 minute, 2 seconds ago\n"
                "  transfer: 1.23 MiB received, 45.67 KiB sent\n", "")
        if base == "wg-quick" and len(argv) > 1 and argv[1] == "up":
            self.wg_up = True
            return subprocess.CompletedProcess(argv, 0, "", "")
        if base == "wg-quick" and len(argv) > 1 and argv[1] == "down":
            self.wg_up = False
            return subprocess.CompletedProcess(argv, 0, "", "")
        if base == "mullvad" and len(argv) > 1 and argv[1] == "status":
            if "-j" in argv:
                return subprocess.CompletedProcess(argv, 0, json.dumps({
                    "connection_state": "connected",
                    "tunnel_state": {"state": "connected",
                                     "endpoint": {"country": "Canada", "city": "Toronto",
                                                  "hostname": "ca-tor-wg-101", "address": "192.0.2.10:51820"}},
                }) + "\n", "")
            return subprocess.CompletedProcess(argv, 0, "Connected\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")


def _services(tmp_path, http, **overrides):
    settings = {
        "account_number": ACCOUNT,
        "country": "ca",
        "city": "",
        "hostname": "",
        "config_path": str(tmp_path / "wireguard" / "mullvad.conf"),
        "hijack_dns": False,
    }
    settings.update(overrides)
    services = FakeServices(settings=settings, profile_home=tmp_path, http=http)
    services.http = http  # FakeServices carries http only into its built Services; attach for direct calls
    return services


def _setup(monkeypatch, tmp_path, *, cli=False, **overrides):
    svc = _sub("mullvad_service")
    runner = FakeRunner()
    http = FakeHttp()
    have_map = {"mullvad": cli, "wg": True, "wg-quick": True}
    monkeypatch.setattr(svc, "run", runner)
    monkeypatch.setattr(svc, "which", lambda b: f"/usr/local/bin/{b}" if have_map.get(b) else None)
    monkeypatch.setattr(svc, "have", lambda b: bool(have_map.get(b)))
    services = _services(tmp_path, http, **overrides)
    return svc, runner, http, services


def test_wireguard_setup_registers_and_writes_config(monkeypatch, tmp_path):
    svc, runner, http, services = _setup(monkeypatch, tmp_path)
    row = svc.setup(services)
    assert row["backend"] == "wireguard"
    assert row["relay"] == "ca-tor-wg-101" and row["country"] == "ca" and row["city"] == "tor"
    config = Path(row["config"]).read_text()
    assert "PrivateKey = FAKEPRIVATEKEY=" in config
    assert "Address = 10.64.0.2/32, fc00:bbbb:bbbb:bb01::2/128" in config
    assert "PublicKey = RELAYPUBKEY0" in config
    assert "Endpoint = 192.0.2.10:51820" in config
    assert "DNS" not in config  # hijack_dns off
    key_file = tmp_path / "mullvad" / "wg.key"
    assert key_file.is_file() and key_file.read_text().strip() == "FAKEPRIVATEKEY="
    assert oct(key_file.stat().st_mode)[-3:] == "600"
    assert oct(Path(row["config"]).stat().st_mode)[-3:] == "600"
    # token flow happened, and the token never reaches results or state
    assert any(c["url"].endswith("/auth/v1/token") for c in http.calls)
    assert TOKEN not in json.dumps(row)
    assert TOKEN not in json.dumps(services.state.get("device"))
    assert services.state.get("device")["ipv4_address"] == "10.64.0.2/32"


def test_wireguard_setup_reuses_device_and_honours_overrides(monkeypatch, tmp_path):
    svc, runner, http, services = _setup(monkeypatch, tmp_path)
    svc.setup(services)
    calls_after_first = len(http.calls)
    row = svc.setup(services, hostname="nl-ams-wg-201")
    assert row["relay"] == "nl-ams-wg-201" and row["country"] == "nl"
    config = Path(row["config"]).read_text()
    assert "Endpoint = 192.0.2.20:51820" in config
    # second setup reuses the registered device: no new token/device calls
    new_calls = http.calls[calls_after_first:]
    assert not any("/devices" in c["url"] or "/token" in c["url"] for c in new_calls)


def test_setup_requires_account(monkeypatch, tmp_path):
    svc, runner, http, services = _setup(monkeypatch, tmp_path, account_number="")
    with pytest.raises(svc.MullvadError):
        svc.setup(services)
    bad = _services(tmp_path, http, account_number="12345")
    with pytest.raises(svc.MullvadError):
        svc.setup(bad)


def test_servers_summary_and_pick(monkeypatch, tmp_path):
    svc, runner, http, services = _setup(monkeypatch, tmp_path)
    rows = svc.servers(services)
    ca = next(r for r in rows if r["code"] == "ca")
    assert ca["cities"][0]["code"] == "tor" and ca["cities"][0]["relays"] == 1  # inactive excluded
    cfg = svc.read_config(services)
    picked = svc.pick_relay({"relays": svc._normalize_relays(RELAYS_V2)}, cfg)
    assert picked["relay"]["hostname"] == "ca-tor-wg-101"


def test_up_down_wireguard(monkeypatch, tmp_path):
    svc, runner, http, services = _setup(monkeypatch, tmp_path)
    with pytest.raises(svc.MullvadError):
        svc.up(services)  # no config yet
    svc.setup(services)
    row = svc.up(services)
    assert row["up"] is True and runner.wg_up is True
    assert ["wg-quick", "up", str(tmp_path / "wireguard" / "mullvad.conf")] in runner.calls
    st = svc.status(services)
    assert st["up"] is True and st["wg_show"]["endpoint"] == "192.0.2.10:51820"
    down = svc.down(services)
    assert down["up"] is False and runner.wg_up is False


def test_cli_backend_status_and_setup(monkeypatch, tmp_path):
    svc, runner, http, services = _setup(monkeypatch, tmp_path, cli=True)
    st = svc.status(services)
    assert st["backend"] == "cli" and st["state"] == "connected"
    assert st["location"]["hostname"] == "ca-tor-wg-101"
    row = svc.setup(services)
    assert row["backend"] == "cli"
    assert ["mullvad", "account", "set", ACCOUNT] in runner.calls
    assert ["mullvad", "relay", "set", "country", "ca"] in runner.calls
    up = svc.up(services)
    assert up["backend"] == "cli" and ["mullvad", "connect"] in runner.calls


def test_cli_and_tools(monkeypatch, tmp_path):
    svc, runner, http, services = _setup(monkeypatch, tmp_path)
    pkg = _plugin()
    host = TestHost(pkg.plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        listed = host.run_command("mullvad servers", {"country": "ca"})
        assert listed.status == 0 and "tor" in listed.text
        setup_row = host.run_command("mullvad setup", {"json": True})
        payload = json.loads(setup_row.text)
        assert payload["relay"] == "ca-tor-wg-101"
        tool = host.call_tool("mullvad_status", {})
        assert tool["backend"] == "wireguard" and tool["configured"] is True
        up_row = host.run_command("mullvad up", {"json": True})
        assert json.loads(up_row.text)["up"] is True


def test_relays_v1_fallback_when_v2_down(monkeypatch, tmp_path):
    svc, runner, http, services = _setup(monkeypatch, tmp_path)
    http.v2_down = True
    rows = svc.servers(services)
    ca = next(r for r in rows if r["code"] == "ca")
    assert ca["cities"][0]["code"] == "tor" and ca["cities"][0]["relays"] == 1
    assert services.state.get("relays")["data"]["api"] == "v1"
