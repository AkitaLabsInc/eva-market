"""Offline hardening tests for the Mullvad plugin (fake HTTP + fake command runner).

No network, no real ``mullvad``/``wg``/``wg-quick`` binaries. HTTP fakes return
byte bodies (as the SDK's HttpResponse does); account numbers/keys are invented
placeholders formatted like the real thing.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "mullvad"

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

ACCOUNT = "1234567890123456"  # invented, realistically formatted
TOKEN = "test-access-token-do-not-print"
PRIVATE = "FAKEPRIVATEKEY="
PUBLIC = "FAKEPUBLICKEY="

# Rich v2 fixture: an include_in_country=False relay first, an inactive relay,
# a keyless relay, and a non-dict entry (all must be handled by normalize/pick).
RELAYS_V2 = {
    "locations": {
        "ca-tor": {"country": "Canada", "city": "Toronto"},
        "ca-mtl": {"country": "Canada", "city": "Montreal"},
        "nl-ams": {"country": "Netherlands", "city": "Amsterdam"},
        "de-fra": {"country": "Germany", "city": "Frankfurt"},
    },
    "wireguard": {
        "ipv4_gateway": "10.64.0.1",
        "port_ranges": [{"first": 51820, "last": 51820}],
        "relays": [
            {"hostname": "ca-tor-wg-103", "location": "ca-tor", "active": True,
             "ipv4_addr_in": "192.0.2.12", "ipv6_addr_in": "2001:db8::12",
             "public_key": "RELAYPUBKEY22222222222222222222222222222=", "include_in_country": False},
            {"hostname": "ca-tor-wg-101", "location": "ca-tor", "active": True,
             "ipv4_addr_in": "192.0.2.10", "ipv6_addr_in": "2001:db8::10",
             "public_key": "RELAYPUBKEY00000000000000000000000000000=", "include_in_country": True},
            {"hostname": "ca-tor-wg-102", "location": "ca-tor", "active": False,
             "ipv4_addr_in": "192.0.2.11", "ipv6_addr_in": "2001:db8::11",
             "public_key": "RELAYPUBKEY11111111111111111111111111111=", "include_in_country": True},
            {"hostname": "ca-mtl-wg-301", "location": "ca-mtl", "active": True,
             "ipv4_addr_in": "192.0.2.30", "ipv6_addr_in": "2001:db8::30",
             "public_key": "RELAYPUBKEY33333333333333333333333333333=", "include_in_country": True},
            {"hostname": "nl-ams-wg-201", "location": "nl-ams", "active": True,
             "ipv4_addr_in": "192.0.2.20", "ipv6_addr_in": "2001:db8::20",
             "public_key": "RELAYPUBKEY44444444444444444444444444444=", "include_in_country": True},
            {"hostname": "de-fra-wg-401", "location": "de-fra", "active": True,
             "ipv4_addr_in": "192.0.2.40", "ipv6_addr_in": "2001:db8::40",
             "public_key": "RELAYPUBKEY55555555555555555555555555555=", "include_in_country": True},
            {"hostname": "ca-tor-wg-999", "location": "ca-tor", "active": True,
             "ipv4_addr_in": "192.0.2.99", "ipv6_addr_in": "2001:db8::99",
             "public_key": "", "include_in_country": True},
            "not-a-relay",
        ],
    },
}

# v1 shape, with upper-case codes (normalize must lowercase them)
RELAYS_V1 = {
    "countries": [
        {"code": "CA", "name": "Canada", "cities": [
            {"code": "TOR", "name": "Toronto", "relays": [
                {"hostname": "ca-tor-wg-101", "active": True, "ipv4_addr_in": "192.0.2.10",
                 "ipv6_addr_in": "2001:db8::10",
                 "public_key": "RELAYPUBKEY00000000000000000000000000000="},
                {"hostname": "ca-tor-wg-102", "active": False, "ipv4_addr_in": "192.0.2.11",
                 "ipv6_addr_in": "2001:db8::11",
                 "public_key": "RELAYPUBKEY11111111111111111111111111111="},
            ]},
            {"code": "MTL", "name": "Montreal", "relays": [
                {"hostname": "ca-mtl-wg-301", "ipv4_addr_in": "192.0.2.30",
                 "ipv6_addr_in": "2001:db8::30",
                 "public_key": "RELAYPUBKEY33333333333333333333333333333="},
            ]},
        ]},
        {"code": "NL", "name": "Netherlands", "cities": [
            {"code": "AMS", "name": "Amsterdam", "relays": [
                {"hostname": "nl-ams-wg-201", "active": True, "ipv4_addr_in": "192.0.2.20",
                 "ipv6_addr_in": "2001:db8::20",
                 "public_key": "RELAYPUBKEY44444444444444444444444444444="},
            ]},
        ]},
    ]
}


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


class Resp:
    """SDK-shaped response: status + headers + BYTES body."""

    def __init__(self, status, payload=None, *, body: bytes | None = None):
        self.status = status
        self.headers = {"content-type": "application/json"}
        if body is not None:
            self.body = body
        elif payload is not None:
            self.body = json.dumps(payload).encode()
        else:
            self.body = b""

    def json(self):
        return json.loads(self.body.decode())


class FakeHttp:
    def __init__(self):
        self.calls: list[dict] = []
        self.token_status = 200
        self.token_payload: dict | None = {"access_token": TOKEN}
        self.token_body: bytes | None = None
        self.device_status = 201
        self.device_payload: dict | None = None  # built from the request when None
        self.device_body: bytes | None = None
        self.v2_status = 200
        self.v2_payload = RELAYS_V2
        self.v2_body: bytes | None = None
        self.v1_status = 200
        self.v1_payload = RELAYS_V1
        self.v1_body: bytes | None = None
        self.raise_exc: Exception | None = None
        self.raise_on = ""

    def request(self, method, url, *, headers=None, json=None, content=None, auth=None, timeout=30.0):
        self.calls.append({"method": method, "url": url, "headers": dict(headers or {}), "json": json})
        if self.raise_exc is not None and self.raise_on in url:
            raise self.raise_exc
        if url.endswith("/auth/v1/token"):
            if self.token_body is not None:
                return Resp(self.token_status, body=self.token_body)
            if self.token_status == 200:
                return Resp(200, self.token_payload or {})
            return Resp(self.token_status, {"detail": "bad account"})
        if url.endswith("/accounts/v1/devices"):
            if (headers or {}).get("Authorization") != f"Bearer {TOKEN}":
                return Resp(401, {"detail": "bad token"})
            if self.device_body is not None:
                return Resp(self.device_status, body=self.device_body)
            if self.device_status == 201:
                payload = self.device_payload or {
                    "name": "tidy-otter",
                    "pubkey": (json or {}).get("pubkey"),
                    "ipv4_address": "10.64.0.2/32",
                    "ipv6_address": "fc00:bbbb:bbbb:bb01::2/128",
                    "hijack_dns": bool((json or {}).get("hijack_dns")),
                }
                return Resp(201, payload)
            return Resp(self.device_status, {"detail": "device rejected"})
        if "/relays/wireguard/v2" in url:
            if self.v2_body is not None:
                return Resp(self.v2_status, body=self.v2_body)
            return Resp(self.v2_status, self.v2_payload if self.v2_status == 200 else {"detail": "nope"})
        if "/relays/wireguard/v1" in url:
            if self.v1_body is not None:
                return Resp(self.v1_status, body=self.v1_body)
            return Resp(self.v1_status, self.v1_payload if self.v1_status == 200 else {"detail": "nope"})
        return Resp(404, {"detail": "unmatched url"})

    def urls(self):
        return [c["url"] for c in self.calls]


class FakeRunner:
    def __init__(self):
        self.calls: list[list[str]] = []
        self.wg_up = False
        self.failures: dict[tuple, tuple[int, str]] = {}
        self.status_j_rc = 0
        self.status_json: dict | None = {
            "connection_state": "connected",
            "tunnel_state": {"state": "connected",
                             "endpoint": {"country": "Canada", "city": "Toronto",
                                          "hostname": "ca-tor-wg-101", "address": "192.0.2.10:51820"}},
        }
        self.status_json_raw: str | None = None
        self.status_plain = "Mullvad is not running\n"
        self.pubkey_stdout = PUBLIC + "\n"

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        for prefix, (rc, err) in self.failures.items():
            if tuple(argv[: len(prefix)]) == tuple(prefix):
                return subprocess.CompletedProcess(argv, rc, "", err)
        base = Path(argv[0]).name
        if base == "wg" and len(argv) > 1 and argv[1] == "genkey":
            return subprocess.CompletedProcess(argv, 0, PRIVATE + "\n", "")
        if base == "wg" and len(argv) > 1 and argv[1] == "pubkey":
            return subprocess.CompletedProcess(argv, 0, self.pubkey_stdout, "")
        if base == "wg" and len(argv) > 1 and argv[1] == "show":
            if not self.wg_up:
                return subprocess.CompletedProcess(argv, 1, "", "Unable to access interface\n")
            return subprocess.CompletedProcess(argv, 0,
                f"interface: {argv[2]}\n  public key: {PUBLIC}\n  listening port: 51820\n\n"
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
                if self.status_j_rc != 0:
                    return subprocess.CompletedProcess(argv, self.status_j_rc, "", "json unavailable\n")
                text = self.status_json_raw if self.status_json_raw is not None else json.dumps(self.status_json)
                return subprocess.CompletedProcess(argv, 0, text + "\n", "")
            return subprocess.CompletedProcess(argv, 0, self.status_plain, "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def count(self, *prefix):
        return sum(1 for c in self.calls if tuple(c[: len(prefix)]) == prefix)


def _services(tmp_path, http, **overrides):
    settings = {
        "account_number": ACCOUNT,
        "country": "",
        "city": "",
        "hostname": "",
        "config_path": str(tmp_path / "wireguard" / "mullvad.conf"),
        "relay_port": 51820,
        "hijack_dns": False,
    }
    settings.update(overrides)
    services = FakeServices(settings=settings, profile_home=tmp_path, http=http)
    services.http = http  # FakeServices carries http only into its built Services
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
    return svc, runner, http, services, have_map


# ── relays parsing: v2 and v1 shapes ────────────────────────────────────────


def test_normalize_v2_structure(monkeypatch, tmp_path):
    svc, *_ = _setup(monkeypatch, tmp_path)
    relays = svc._normalize_relays(RELAYS_V2)
    hostnames = [r["hostname"] for r in relays]
    # keyless relay and the non-dict entry are dropped; order preserved otherwise
    assert hostnames == [
        "ca-tor-wg-103", "ca-tor-wg-101", "ca-tor-wg-102",
        "ca-mtl-wg-301", "nl-ams-wg-201", "de-fra-wg-401",
    ]
    first = relays[0]
    assert first["country_code"] == "ca" and first["city_code"] == "tor"
    assert first["country_name"] == "Canada" and first["city_name"] == "Toronto"
    assert first["active"] is True and first["include_in_country"] is False
    assert relays[2]["active"] is False  # inactive kept at normalize stage
    assert relays[1]["ipv4_addr_in"] == "192.0.2.10"
    assert relays[1]["ipv6_addr_in"] == "2001:db8::10"


def test_normalize_v2_unknown_location_names_blank(monkeypatch, tmp_path):
    svc, *_ = _setup(monkeypatch, tmp_path)
    data = {"locations": {}, "wireguard": {"relays": [
        {"hostname": "se-sto-wg-1", "location": "se-sto", "active": True,
         "ipv4_addr_in": "192.0.2.50", "ipv6_addr_in": "2001:db8::50", "public_key": "K="}]}}
    (relay,) = svc._normalize_relays(data)
    assert relay["country_code"] == "se" and relay["city_code"] == "sto"
    assert relay["country_name"] == "" and relay["city_name"] == ""
    assert relay["include_in_country"] is True  # default when absent


def test_normalize_v1_structure_and_lowercase(monkeypatch, tmp_path):
    svc, *_ = _setup(monkeypatch, tmp_path)
    relays = svc._normalize_relays(RELAYS_V1)
    assert [r["hostname"] for r in relays] == [
        "ca-tor-wg-101", "ca-tor-wg-102", "ca-mtl-wg-301", "nl-ams-wg-201"]
    assert relays[0]["country_code"] == "ca" and relays[0]["city_code"] == "tor"
    assert relays[0]["country_name"] == "Canada" and relays[0]["city_name"] == "Toronto"
    assert relays[0]["include_in_country"] is True
    assert relays[2]["active"] is True  # missing "active" defaults to True


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        "junk",
        {},
        {"wireguard": {"relays": "not-a-list"}},
        {"wireguard": "not-a-dict"},
        {"countries": "not-a-list"},
        {"countries": [{"code": "ca", "cities": "not-a-list"}]},
        {"countries": [{"code": "ca", "cities": [{"code": "tor", "relays": [{"hostname": "x"}]}]}]},
    ],
)
def test_normalize_malformed_shapes(monkeypatch, tmp_path, data):
    svc, *_ = _setup(monkeypatch, tmp_path)
    assert svc._normalize_relays(data) == []


# ── fetch / cache / summary ─────────────────────────────────────────────────


def test_fetch_relays_v2_cached_then_refresh(monkeypatch, tmp_path):
    svc, _, http, services, _ = _setup(monkeypatch, tmp_path)
    rows1 = svc.servers(services)
    assert services.state.get("relays")["data"]["api"] == "v2"
    relay_calls = [u for u in http.urls() if "/relays/" in u]
    assert len(relay_calls) == 1 and relay_calls[0].endswith("/v2")
    rows2 = svc.servers(services)  # served from cache
    assert rows2 == rows1
    assert len([u for u in http.urls() if "/relays/" in u]) == 1
    svc.servers(services, refresh=True)
    assert len([u for u in http.urls() if "/relays/" in u]) == 2


def test_fetch_relays_v2_empty_falls_back_to_v1(monkeypatch, tmp_path):
    svc, _, http, services, _ = _setup(monkeypatch, tmp_path)
    http.v2_payload = {"locations": {}, "wireguard": {"relays": []}}
    rows = svc.servers(services)
    assert services.state.get("relays")["data"]["api"] == "v1"
    ca = next(r for r in rows if r["code"] == "ca")
    assert [c["code"] for c in ca["cities"]] == ["mtl", "tor"]
    assert ca["cities"][1]["relays"] == 1  # tor: only the active relay counts


def test_fetch_relays_both_http_errors_listed(monkeypatch, tmp_path):
    svc, _, http, services, _ = _setup(monkeypatch, tmp_path)
    http.v2_status = 500
    http.v1_status = 503
    with pytest.raises(svc.MullvadError, match=r"v2 HTTP 500, v1 HTTP 503"):
        svc.servers(services)


def test_fetch_relays_nonjson_v2_body_falls_back(monkeypatch, tmp_path):
    svc, _, http, services, _ = _setup(monkeypatch, tmp_path)
    http.v2_body = b"<html>gateway error</html>"
    rows = svc.servers(services)
    assert services.state.get("relays")["data"]["api"] == "v1"
    assert any(r["code"] == "nl" for r in rows)


def test_server_summary_sorted_active_only(monkeypatch, tmp_path):
    svc, _, _, services, _ = _setup(monkeypatch, tmp_path)
    rows = svc.servers(services)
    assert [r["code"] for r in rows] == ["ca", "de", "nl"]
    ca = rows[0]
    assert ca["name"] == "Canada"
    assert [c["code"] for c in ca["cities"]] == ["mtl", "tor"]  # sorted
    tor = ca["cities"][1]
    assert tor["relays"] == 2  # wg-103 + wg-101 active; wg-102 inactive excluded


# ── relay selection ─────────────────────────────────────────────────────────


def _picked(svc, cfg):
    return svc.pick_relay({"relays": svc._normalize_relays(RELAYS_V2)}, cfg)["relay"]["hostname"]


def test_pick_no_filter_first_active(monkeypatch, tmp_path):
    svc, *_ = _setup(monkeypatch, tmp_path)
    assert _picked(svc, svc.MullvadConfig()) == "ca-tor-wg-103"


def test_pick_country_honours_include_in_country(monkeypatch, tmp_path):
    svc, *_ = _setup(monkeypatch, tmp_path)
    # wg-103 is in ca-tor but include_in_country=False: country pick skips it
    assert _picked(svc, svc.MullvadConfig(country="ca")) == "ca-tor-wg-101"
    assert _picked(svc, svc.MullvadConfig(country="de")) == "de-fra-wg-401"


def test_pick_city_filter(monkeypatch, tmp_path):
    svc, *_ = _setup(monkeypatch, tmp_path)
    assert _picked(svc, svc.MullvadConfig(city="mtl")) == "ca-mtl-wg-301"
    # city branch does not consult include_in_country
    assert _picked(svc, svc.MullvadConfig(country="ca", city="tor")) == "ca-tor-wg-103"
    with pytest.raises(svc.MullvadError, match="no active relay matches"):
        svc.pick_relay({"relays": svc._normalize_relays(RELAYS_V2)},
                       svc.MullvadConfig(country="nl", city="tor"))


def test_pick_hostname_wins_over_country_city(monkeypatch, tmp_path):
    svc, *_ = _setup(monkeypatch, tmp_path)
    cfg = svc.MullvadConfig(country="ca", city="tor", hostname="de-fra-wg-401")
    assert _picked(svc, cfg) == "de-fra-wg-401"
    cfg2 = svc.MullvadConfig(hostname="CA-TOR-WG-101".lower())
    assert _picked(svc, cfg2) == "ca-tor-wg-101"


def test_pick_no_match_and_inactive_hostname_raise(monkeypatch, tmp_path):
    svc, *_ = _setup(monkeypatch, tmp_path)
    data = {"relays": svc._normalize_relays(RELAYS_V2)}
    for cfg in (svc.MullvadConfig(country="zz"),
                svc.MullvadConfig(hostname="ca-tor-wg-102"),   # inactive
                svc.MullvadConfig(hostname="xx- nowhere".replace(" ", ""))):
        with pytest.raises(svc.MullvadError, match="no active relay matches"):
            svc.pick_relay(data, cfg)


def test_pick_skips_keyless_and_inactive_entries(monkeypatch, tmp_path):
    svc, *_ = _setup(monkeypatch, tmp_path)
    base = {"country_code": "ca", "city_code": "tor", "country_name": "Canada",
            "city_name": "Toronto", "ipv4_addr_in": "192.0.2.1", "ipv6_addr_in": "2001:db8::1",
            "include_in_country": True}
    data = {"relays": [
        {**base, "hostname": "keyless", "active": True, "public_key": ""},
        {**base, "hostname": "inactive", "active": False, "public_key": "K="},
        {**base, "hostname": "good", "active": True, "public_key": "K="},
    ]}
    picked = svc.pick_relay(data, svc.MullvadConfig())
    assert picked["relay"]["hostname"] == "good"
    assert picked["country_code"] == "ca" and picked["city_code"] == "tor"


# ── config reading + account validation ─────────────────────────────────────


def test_read_config_normalisation(monkeypatch, tmp_path):
    svc, _, http, services, _ = _setup(
        monkeypatch, tmp_path,
        account_number="1234 5678 9012 3456",
        country=" CA ", city="TOR", hostname="CA-Tor-WG-101",
        config_path=str(tmp_path / "wg" / "custom-iface.conf"),
        relay_port="51821",
    )
    cfg = svc.read_config(services)
    assert cfg.account_number == ACCOUNT  # spaces stripped
    assert cfg.country == "ca" and cfg.city == "tor"
    assert cfg.hostname == "ca-tor-wg-101"
    assert cfg.relay_port == 51821
    assert cfg.interface == "custom-iface"


@pytest.mark.parametrize("raw,expected", [(0, 1), (-3, 1), (65536, 65535), (51820, 51820), ("junk", 51820), (None, 51820)])
def test_relay_port_bounds(monkeypatch, tmp_path, raw, expected):
    svc, _, _, services, _ = _setup(monkeypatch, tmp_path, relay_port=raw)
    assert svc.read_config(services).relay_port == expected


@pytest.mark.parametrize(
    "raw,needle",
    [
        ("", "no Mullvad account number set"),
        ("12345", "16-digit"),
        ("12345678901234567", "16-digit"),
        ("abcdefghijklmnop", "16-digit"),
        ("123456789012345a", "16-digit"),
        ("1234-5678-9012-3456", "16-digit"),
    ],
)
def test_require_account_unset_and_malformed(monkeypatch, tmp_path, raw, needle):
    svc, *_ = _setup(monkeypatch, tmp_path)
    cfg = svc.MullvadConfig(account_number=raw)
    with pytest.raises(svc.MullvadError, match=needle):
        svc._require_account(cfg)
    if raw == "":
        # the unset message tells the user exactly how to set it
        try:
            svc._require_account(cfg)
        except svc.MullvadError as exc:
            assert "plugins.entries.mullvad.settings.account_number" in str(exc)


def test_wireguard_setup_missing_account_no_http_no_runner(monkeypatch, tmp_path):
    svc, runner, http, services, _ = _setup(monkeypatch, tmp_path, account_number="")
    with pytest.raises(svc.MullvadError, match="no Mullvad account number set"):
        svc.setup(services)
    assert http.calls == []
    assert runner.calls == []


# ── WireGuard generation from fake token exchange ───────────────────────────


def test_wireguard_config_structure_hijack_and_custom_port(monkeypatch, tmp_path):
    svc, runner, http, services, _ = _setup(
        monkeypatch, tmp_path, country="ca", city="tor", hijack_dns=True, relay_port=51821)
    row = svc.setup(services)
    config = Path(row["config"]).read_text()
    lines = config.splitlines()
    assert lines[0] == "[Interface]"
    assert f"PrivateKey = {PRIVATE}" in lines
    assert "Address = 10.64.0.2/32, fc00:bbbb:bbbb:bb01::2/128" in lines
    assert "DNS = 10.64.0.1" in lines
    peer_start = lines.index("[Peer]")
    peer = lines[peer_start:]
    assert "PublicKey = RELAYPUBKEY22222222222222222222222222222=" in peer  # city pick: wg-103
    assert "AllowedIPs = 0.0.0.0/0, ::/0" in peer
    assert "Endpoint = 192.0.2.12:51821" in peer
    assert "PersistentKeepalive = 25" in peer
    assert row["endpoint"] == "192.0.2.12:51821"
    assert row["relay"] == "ca-tor-wg-103"
    # token exchange + device registration happened exactly as the API expects
    token_call = next(c for c in http.calls if c["url"].endswith("/auth/v1/token"))
    assert token_call["method"] == "POST"
    assert token_call["json"] == {"account_number": ACCOUNT}
    device_call = next(c for c in http.calls if c["url"].endswith("/accounts/v1/devices"))
    assert device_call["method"] == "POST"
    assert device_call["json"] == {"pubkey": PUBLIC, "hijack_dns": True}
    assert device_call["headers"]["Authorization"] == f"Bearer {TOKEN}"
    # the token is never persisted or printed
    assert TOKEN not in config
    assert TOKEN not in json.dumps(row)
    assert TOKEN not in json.dumps(services.state.get("device"))


def test_wireguard_http_error_mapping(monkeypatch, tmp_path):
    svc, runner, http, services, _ = _setup(monkeypatch, tmp_path, country="ca")
    config_path = Path(services.settings.get("config_path"))

    # 1) token endpoint rejects the account
    http.token_status = 400
    with pytest.raises(svc.MullvadError, match=r"token exchange failed \(HTTP 400\)") as ei:
        svc.setup(services)
    assert TOKEN not in str(ei.value)
    assert not config_path.exists()
    assert services.state.get("device") is None

    # 2) device endpoint rejects (detail surfaced, token value never leaked)
    http.token_status = 200
    http.device_status = 401
    with pytest.raises(svc.MullvadError, match=r"device registration failed \(HTTP 401\): device rejected") as ei:
        svc.setup(services)
    assert TOKEN not in str(ei.value)
    assert not config_path.exists()

    # 3) token endpoint answers non-JSON bytes with a 200
    http.device_status = 201
    http.token_body = b"not json at all"
    with pytest.raises(svc.MullvadError, match=r"token exchange failed \(HTTP 200\)"):
        svc.setup(services)

    # 4) token endpoint answers JSON without access_token
    http.token_body = None
    http.token_payload = {"expires_in": 3600}
    with pytest.raises(svc.MullvadError, match=r"token exchange failed \(HTTP 200\)"):
        svc.setup(services)


def test_http_exception_and_missing_http_mapping(monkeypatch, tmp_path):
    svc, runner, http, services, _ = _setup(monkeypatch, tmp_path, country="ca")
    http.raise_exc = RuntimeError(f"connection reset while presenting {TOKEN}")
    http.raise_on = "/auth/v1/token"
    with pytest.raises(svc.MullvadError, match=r"POST .*\/auth\/v1\/token failed: RuntimeError") as ei:
        svc.setup(services)
    assert TOKEN not in str(ei.value)  # only the exception type name is surfaced

    services.http = None
    with pytest.raises(svc.MullvadError, match="http service is unavailable"):
        svc.fetch_relays(services)


def test_request_parses_bytes_bodies(monkeypatch, tmp_path):
    svc, _, http, services, _ = _setup(monkeypatch, tmp_path)
    cfg = svc.read_config(services)
    status, data = svc._request(services, cfg, "GET", svc.RELAYS_V2_URL)
    assert status == 200 and isinstance(data, dict) and "wireguard" in data
    http.v2_body = b"\xff\xfe not json"
    status, data = svc._request(services, cfg, "GET", svc.RELAYS_V2_URL)
    assert status == 200 and data is None


def test_keypair_generated_once_and_device_reregisters_on_pubkey_change(monkeypatch, tmp_path):
    svc, runner, http, services, _ = _setup(monkeypatch, tmp_path, country="ca")
    svc.setup(services)
    assert runner.count("wg", "genkey") == 1
    token_calls = [c for c in http.calls if c["url"].endswith("/auth/v1/token")]
    assert len(token_calls) == 1
    # same key -> device reused, no new token/device calls, key not regenerated
    svc.setup(services)
    assert runner.count("wg", "genkey") == 1
    assert len([c for c in http.calls if c["url"].endswith("/auth/v1/token")]) == 1

    # a different public key (e.g. key file replaced) must re-register the device
    runner.pubkey_stdout = "OTHERPUBLICKEY=\n"
    svc.setup(services)
    assert len([c for c in http.calls if c["url"].endswith("/auth/v1/token")]) == 2
    assert services.state.get("device")["pubkey"] == "OTHERPUBLICKEY="


def test_wireguard_setup_no_matching_relay_writes_no_config(monkeypatch, tmp_path):
    svc, runner, http, services, _ = _setup(monkeypatch, tmp_path, country="zz")
    with pytest.raises(svc.MullvadError, match="no active relay matches"):
        svc.setup(services)
    assert not Path(services.settings.get("config_path")).exists()


def test_wireguard_missing_tools_errors(monkeypatch, tmp_path):
    svc, runner, http, services, have_map = _setup(monkeypatch, tmp_path, country="ca")
    have_map["wg-quick"] = False
    with pytest.raises(svc.MullvadError, match="wg-quick not found"):
        svc.setup(services)
    assert http.calls == []  # refused before any API traffic

    have_map["wg-quick"] = True
    have_map["wg"] = False
    with pytest.raises(svc.MullvadError, match=r"wg \(wireguard-tools\) not found"):
        svc.setup(services)

    # up/down refuse cleanly too (config file created by hand for the up path)
    cfg_path = Path(services.settings.get("config_path"))
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text("[Interface]\n")
    have_map["wg"] = True
    have_map["wg-quick"] = False
    with pytest.raises(svc.MullvadError, match="wg-quick not found"):
        svc.up(services)
    with pytest.raises(svc.MullvadError, match="wg-quick not found"):
        svc.down(services)


# ── CLI backend: detection + command construction ───────────────────────────


def test_backend_detection(monkeypatch, tmp_path):
    svc, _, _, _, have_map = _setup(monkeypatch, tmp_path)
    assert svc.backend_name() == "wireguard"
    have_map["mullvad"] = True
    assert svc.backend_name() == "cli"


def test_cli_status_parsing_variants(monkeypatch, tmp_path):
    svc, runner, _, services, _ = _setup(monkeypatch, tmp_path, cli=True)
    st = svc.status(services)
    assert st["backend"] == "cli" and st["state"] == "connected"
    assert st["location"] == {"country": "Canada", "city": "Toronto",
                              "hostname": "ca-tor-wg-101", "address": "192.0.2.10:51820"}
    assert st["account_set"] is True

    # JSON preceded by banner noise is still found
    runner.status_json_raw = "Mullvad daemon banner\n" + json.dumps(
        {"connection_state": "disconnected", "tunnel_state": {"state": "disconnected", "endpoint": {}}})
    st = svc.status(services)
    assert st["state"] == "disconnected"
    assert st["location"]["hostname"] == ""


def test_cli_status_fallback_to_plain_text(monkeypatch, tmp_path):
    svc, runner, _, services, _ = _setup(monkeypatch, tmp_path, cli=True, account_number="")
    runner.status_j_rc = 1
    runner.status_plain = "Mullvad is not running\n"
    st = svc.status(services)
    assert st["state"] == "unknown"
    assert st["detail"] == "Mullvad is not running"
    assert st["account_set"] is False


def test_cli_status_malformed_json_raises(monkeypatch, tmp_path):
    svc, runner, _, _, _ = _setup(monkeypatch, tmp_path, cli=True)
    runner.status_json_raw = "no json object here"
    with pytest.raises(svc.MullvadError, match="could not read the Mullvad CLI's JSON output"):
        svc._cli_status()


def test_cli_setup_command_construction_and_override_case(monkeypatch, tmp_path):
    svc, runner, _, services, _ = _setup(monkeypatch, tmp_path, cli=True, country="ca")
    row = svc.setup(services, country="NL", city="AMS", hostname="NL-AMS-WG-201")
    mullvad_calls = [c for c in runner.calls if c[0] == "mullvad"]
    assert mullvad_calls == [
        ["mullvad", "account", "set", ACCOUNT],
        ["mullvad", "relay", "set", "country", "nl"],
        ["mullvad", "relay", "set", "city", "ams"],
        ["mullvad", "relay", "set", "hostname", "nl-ams-wg-201"],
    ]
    assert row["actions"] == ["account set", "country nl", "city ams", "hostname nl-ams-wg-201"]


def test_cli_setup_without_account_sets_only_relay(monkeypatch, tmp_path):
    svc, runner, _, services, _ = _setup(
        monkeypatch, tmp_path, cli=True, account_number="", country="ca")
    row = svc.setup(services)
    assert runner.calls == [["mullvad", "relay", "set", "country", "ca"]]
    assert row["actions"] == ["country ca"]


def test_cli_setup_bad_account_refused_before_runner(monkeypatch, tmp_path):
    svc, runner, _, services, _ = _setup(monkeypatch, tmp_path, cli=True, account_number="123")
    with pytest.raises(svc.MullvadError, match="16-digit"):
        svc.setup(services)
    assert runner.calls == []


def test_cli_setup_runner_failure_surfaces(monkeypatch, tmp_path):
    svc, runner, _, services, _ = _setup(monkeypatch, tmp_path, cli=True, country="ca")
    runner.failures[("mullvad", "relay", "set", "country")] = (1, "daemon unreachable\n")
    with pytest.raises(svc.MullvadError, match="mullvad relay set country failed: daemon unreachable"):
        svc.setup(services)
    assert ["mullvad", "account", "set", ACCOUNT] in runner.calls  # ran first, then failed


def test_cli_up_down_commands_and_failures(monkeypatch, tmp_path):
    svc, runner, _, services, _ = _setup(monkeypatch, tmp_path, cli=True)
    up = svc.up(services)
    assert up == {"backend": "cli", "up": True}
    assert runner.calls[-1] == ["mullvad", "connect"]
    runner.failures[("mullvad", "connect")] = (1, "locked\n")
    with pytest.raises(svc.MullvadError, match="mullvad connect failed: locked"):
        svc.up(services)
    del runner.failures[("mullvad", "connect")]
    down = svc.down(services)
    assert down == {"backend": "cli", "up": False}
    assert runner.calls[-1] == ["mullvad", "disconnect"]


# ── WireGuard up/down/status ────────────────────────────────────────────────


def test_wg_up_without_config_and_failure_surfaces(monkeypatch, tmp_path):
    svc, runner, _, services, _ = _setup(monkeypatch, tmp_path, country="ca")
    with pytest.raises(svc.MullvadError, match="no WireGuard config"):
        svc.up(services)
    svc.setup(services)
    runner.failures[("wg-quick", "up")] = (1, "permission denied\n")
    with pytest.raises(svc.MullvadError, match="wg-quick up failed: permission denied"):
        svc.up(services)
    assert runner.wg_up is False


def test_wg_down_tolerates_missing_and_surfaces_other_errors(monkeypatch, tmp_path):
    svc, runner, _, services, _ = _setup(monkeypatch, tmp_path, country="ca")
    svc.setup(services)
    svc.up(services)
    runner.failures[("wg-quick", "down")] = (1, "wg-quick: `/x/mullvad.conf' does not exist\n")
    row = svc.down(services)  # already-gone interface is not an error
    assert row["up"] is False
    runner.failures[("wg-quick", "down")] = (1, "device busy\n")
    with pytest.raises(svc.MullvadError, match="wg-quick down failed: device busy"):
        svc.down(services)


def test_wg_status_show_parsing_and_custom_interface(monkeypatch, tmp_path):
    svc, runner, _, services, _ = _setup(
        monkeypatch, tmp_path, country="ca",
        config_path=str(tmp_path / "wireguard" / "custom.conf"))
    svc.setup(services)
    st = svc.status(services)
    assert st["configured"] is True and st["interface"] == "custom"
    assert st["up"] is False and st["wg_show"] is None
    assert st["device_name"] == "tidy-otter"
    svc.up(services)
    st = svc.status(services)
    assert st["up"] is True
    assert ["wg", "show", "custom"] in runner.calls
    shown = st["wg_show"]
    assert shown["endpoint"] == "192.0.2.10:51820"
    assert shown["peer"].startswith("RELAYPUBKEY0")
    assert shown["latest_handshake"] == "1 minute, 2 seconds ago"
    assert "received" in shown["transfer"]


# ── tools/CLI error mapping ─────────────────────────────────────────────────


def test_tools_error_mapping_returns_toolerror(monkeypatch, tmp_path):
    svc, _, _, services, _ = _setup(monkeypatch, tmp_path, account_number="")
    tools = _sub("mullvad_tools")
    result = tools.setup(services, {})
    assert isinstance(result, ToolError)
    assert "account number" in result.message

    svc2, _, _, services2, _ = _setup(monkeypatch, tmp_path, country="ca")
    ok = tools.servers(services2, {})
    assert isinstance(ok, dict) and any(r["code"] == "ca" for r in ok["servers"])


def test_cli_error_status_and_country_filter(monkeypatch, tmp_path):
    svc, runner, _, services, _ = _setup(monkeypatch, tmp_path, country="ca")
    pkg = _plugin()
    host = TestHost(pkg.plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        failed = host.run_command("mullvad up")  # no config yet
        assert failed.status == 1
        assert "✗" in failed.text and "no WireGuard config" in failed.text

        listed = host.run_command("mullvad servers", {"country": "zz", "json": True})
        assert listed.status == 0
        assert json.loads(listed.text) == []

        listed_ca = host.run_command("mullvad servers", {"country": "CA", "json": True})
        payload = json.loads(listed_ca.text)
        assert [r["code"] for r in payload] == ["ca"]

        setup_row = host.run_command("mullvad setup", {"json": True})
        assert json.loads(setup_row.text)["relay"] == "ca-tor-wg-101"
        down_row = host.run_command("mullvad down", {"json": True})
        assert json.loads(down_row.text)["up"] is False
