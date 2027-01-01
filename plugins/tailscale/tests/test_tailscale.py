"""Offline tests for the Tailscale plugin (strict fake tailscale CLI, no subprocesses)."""

from __future__ import annotations

import copy
import importlib
import importlib.util
import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError, ToolError

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "tailscale"

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

SECRET = "tskey-secret-do-not-print-123"

SELF_NODE = {
    "ID": "nSELF123CNTRL",
    "HostName": "eva-node",
    "DNSName": "eva-node.tailnet.ts.net.",
    "OS": "netbsd",
    "TailscaleIPs": ["100.64.0.2", "fd7a:115c:a1e0::2"],
    "Online": True,
    "Active": True,
    "Relay": "tor",
    "CurAddr": "192.0.2.10:41641",
    "Tags": ["tag:server"],
    "ExitNode": False,
    "ExitNodeOption": False,
}

PEERS = {
    "nodekey:aaa": {
        "ID": "nPEER1CNTRL",
        "HostName": "nas",
        "DNSName": "nas.tailnet.ts.net.",
        "OS": "netbsd",
        "TailscaleIPs": ["100.64.0.3"],
        "Online": True,
        "Active": True,
        "Relay": "tor",
        "CurAddr": "192.0.2.11:41641",
        "Tags": ["tag:storage"],
        "ExitNode": False,
        "ExitNodeOption": False,
    },
    "nodekey:bbb": {
        "ID": "nPEER2CNTRL",
        "HostName": "nyc-exit",
        "DNSName": "nyc-exit.tailnet.ts.net.",
        "OS": "linux",
        "TailscaleIPs": ["100.64.0.9"],
        "Online": True,
        "Active": False,
        "Relay": "nyc",
        "Tags": [],
        "ExitNode": False,
        "ExitNodeOption": True,
    },
    "nodekey:ccc": {
        "ID": "nPEER3CNTRL",
        "HostName": "laptop",
        "DNSName": "laptop.tailnet.ts.net.",
        "OS": "windows",
        "TailscaleIPs": ["100.64.0.10"],
        "Online": False,
        "Active": False,
        "LastSeen": "2027-01-01T10:00:00Z",
        "Tags": ["tag:mobile"],
        "ExitNode": False,
        "ExitNodeOption": False,
    },
}


def _plugin():
    name = "eva_tailscale_plugin"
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
    return importlib.import_module(f"eva_tailscale_plugin.{name}")


class FakeTailscale:
    """Strict simulator for the tailscale CLI; unknown argv raises AssertionError."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.daemon_up = True
        self.backend_state = "Running"
        self.auth_url = ""
        self.self_node = copy.deepcopy(SELF_NODE)
        self.peers = copy.deepcopy(PEERS)
        self.exit_node_status = None
        self.health: list[str] = []
        self.serve_config: dict = {}
        self.ping_mode = "direct"
        self.up_failure: str | None = None
        self.up_stdout = "Success.\n"
        self.down_failure: str | None = None
        self.set_failure: str | None = None
        self.serve_failure: str | None = None
        self.file_failure: str | None = None
        self.status_failure: str | None = None
        self.last_up_args: list[str] = []
        self.last_ping_args: list[str] = []
        self.last_serve_args: list[str] = []
        self.last_send_args: list[str] = []
        self.auth_key_path: str = ""
        self.auth_key_content: str = ""
        self.auth_key_mode: int = 0

    # ── helpers ────────────────────────────────────────────────────────────
    def _daemon_error(self, argv, path="/localapi/v0/status"):
        return subprocess.CompletedProcess(
            argv,
            1,
            "",
            "Failed to connect to local Tailscale daemon for "
            f"{path}; not running? Error: dial unix /var/run/tailscale/tailscaled.sock: "
            "connect: no such file or directory\n",
        )

    def _payload(self) -> dict:
        return {
            "Version": "1.106.7-t123",
            "BackendState": self.backend_state,
            "AuthURL": self.auth_url,
            "Self": copy.deepcopy(self.self_node),
            "Peer": copy.deepcopy(self.peers),
            "ExitNodeStatus": copy.deepcopy(self.exit_node_status),
            "Health": list(self.health),
            "MagicDNSSuffix": "tailnet.ts.net",
            "CurrentTailnet": {"MagicDNSSuffix": "tailnet.ts.net"},
        }

    def _capture_auth_key(self, argv, rest) -> str:
        for token in rest:
            if token.startswith("--auth-key=file:"):
                path = Path(token.split("file:", 1)[1])
                self.auth_key_path = str(path)
                self.auth_key_content = path.read_text(encoding="utf-8") if path.exists() else ""
                self.auth_key_mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0
                return self.auth_key_content
        return ""

    def _exit_node_by_target(self, target: str):
        for peer in self.peers.values():
            if target in (
                peer.get("HostName"),
                str(peer.get("DNSName") or "").rstrip("."),
                peer.get("ID"),
                *peer.get("TailscaleIPs", []),
            ):
                return peer
        return None

    # ── runner ─────────────────────────────────────────────────────────────
    def __call__(self, argv, *, timeout: float = 60.0, input_text=None):
        argv = [str(part) for part in argv]
        self.calls.append(argv)
        index = 0
        if Path(argv[0]).name == "sudo":
            assert argv[1] == "-n", f"sudo prefix must be non-interactive: {argv}"
            index = 2
        program = Path(argv[index]).name
        if program in ("service", "systemctl"):
            assert argv[index + 1:] == ["tailscaled", "start"], f"unexpected service argv: {argv}"
            self.daemon_up = True
            return subprocess.CompletedProcess(argv, 0, "", "")
        assert program == "tailscale", f"unexpected program: {argv}"
        args = argv[index + 1:]
        if args and args[0].startswith("--socket="):
            self.last_socket = args[0]
            args = args[1:]
        assert args, f"tailscale called without a subcommand: {argv}"
        command, rest = args[0], args[1:]

        if command == "version":
            return subprocess.CompletedProcess(
                argv, 0, "1.106.7\n  long version: 1.106.7\n  go version: go1.27.5\n", ""
            )

        if command == "status":
            assert "--json" in rest, f"status must ask for JSON: {argv}"
            if self.status_failure is not None:
                return subprocess.CompletedProcess(argv, 1, "", self.status_failure)
            if not self.daemon_up:
                return self._daemon_error(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps(self._payload()) + "\n", "")

        if command == "up":
            self.last_up_args = list(rest)
            key = self._capture_auth_key(argv, rest)
            if self.up_failure is not None:
                return subprocess.CompletedProcess(argv, 1, "", self.up_failure.replace("{KEY}", key))
            if not self.daemon_up:
                return self._daemon_error(argv)
            for token in rest:
                if token.startswith("--hostname="):
                    self.self_node["HostName"] = token.split("=", 1)[1]
                if token.startswith("--exit-node="):
                    self._select_exit_node(token.split("=", 1)[1])
            self.backend_state = "Running"
            self.self_node["Online"] = True
            return subprocess.CompletedProcess(argv, 0, self.up_stdout, "")

        if command == "down":
            if self.down_failure is not None:
                return subprocess.CompletedProcess(argv, 1, "", self.down_failure)
            if not self.daemon_up:
                return self._daemon_error(argv)
            self.backend_state = "Stopped"
            self.self_node["Online"] = False
            return subprocess.CompletedProcess(argv, 0, "", "")

        if command == "ping":
            self.last_ping_args = list(rest)
            if not self.daemon_up:
                return self._daemon_error(argv)
            tries = 2
            if "--c" in rest:
                tries = int(rest[rest.index("--c") + 1])
            if self.ping_mode == "derp":
                return subprocess.CompletedProcess(
                    argv, 0, "pong from nas (100.64.0.3) via DERP(tor) in 55ms\n", ""
                )
            if self.ping_mode == "noreply":
                return subprocess.CompletedProcess(argv, 1, "no reply (timeout)\n", "")
            latencies = [23, 21, 25, 22, 24]
            out = "".join(
                f"pong from nas (100.64.0.3) via 192.0.2.11:41641 in {latencies[i % len(latencies)]}ms\n"
                for i in range(tries)
            )
            return subprocess.CompletedProcess(argv, 0, out, "")

        if command == "serve":
            assert rest, f"serve called without an action: {argv}"
            if rest[0] == "status":
                assert "--json" in rest, f"serve status must ask for JSON: {argv}"
                if self.serve_failure is not None:
                    return subprocess.CompletedProcess(argv, 1, "", self.serve_failure)
                if not self.daemon_up:
                    return self._daemon_error(argv, "/localapi/v0/serve-config")
                return subprocess.CompletedProcess(argv, 0, json.dumps(self.serve_config) + "\n", "")
            if rest[0] == "reset":
                assert rest == ["reset"], f"unexpected serve reset argv: {argv}"
                if self.serve_failure is not None:
                    return subprocess.CompletedProcess(argv, 1, "", self.serve_failure)
                self.serve_config = {}
                return subprocess.CompletedProcess(argv, 0, "", "")
            self.last_serve_args = list(rest)
            if self.serve_failure is not None:
                return subprocess.CompletedProcess(argv, 1, "", self.serve_failure)
            if not self.daemon_up:
                return self._daemon_error(argv, "/localapi/v0/serve-config")
            assert "--bg" in rest and "--yes" in rest, f"serve must be background+yes: {argv}"
            target = rest[-1]
            port = ""
            proto = ""
            for token in rest[:-1]:
                if token.startswith("--https="):
                    port, proto = token.split("=", 1)[1], "HTTPS"
                elif token.startswith("--http="):
                    port, proto = token.split("=", 1)[1], "HTTP"
            assert port, f"serve argv missing --https/--http: {argv}"
            mount = next(
                (t.split("=", 1)[1] for t in rest if t.startswith("--set-path=")), "/"
            )
            proxy = f"http://127.0.0.1:{target}" if target.isdigit() else target
            self.serve_config = {
                "TCP": {port: {proto: True}},
                "Web": {
                    f"eva-node.tailnet.ts.net:{port}": {
                        "Handlers": {mount: {"Proxy": proxy}}
                    }
                },
            }
            return subprocess.CompletedProcess(
                argv, 0, "Available within your tailnet:\n", ""
            )

        if command == "set":
            if self.set_failure is not None:
                return subprocess.CompletedProcess(argv, 1, "", self.set_failure)
            if not self.daemon_up:
                return self._daemon_error(argv)
            for token in rest:
                if token.startswith("--exit-node="):
                    self._select_exit_node(token.split("=", 1)[1])
            return subprocess.CompletedProcess(argv, 0, "", "")

        if command == "file":
            assert rest and rest[0] == "cp", f"unexpected file argv: {argv}"
            self.last_send_args = list(rest[1:])
            if self.file_failure is not None:
                return subprocess.CompletedProcess(argv, 1, "", self.file_failure)
            if not self.daemon_up:
                return self._daemon_error(argv, "/localapi/v0/file")
            assert len(rest) == 3 and rest[2].endswith(":"), f"bad file cp argv: {argv}"
            assert Path(rest[1]).is_file(), f"file cp source missing: {rest[1]}"
            return subprocess.CompletedProcess(argv, 0, "", "")

        raise AssertionError(f"unhandled tailscale command: {argv}")

    def _select_exit_node(self, target: str) -> None:
        for peer in self.peers.values():
            peer["ExitNode"] = False
        self.exit_node_status = None
        if not target:
            return
        peer = self._exit_node_by_target(target)
        if peer is None:
            return
        peer["ExitNode"] = True
        self.exit_node_status = {
            "ID": peer["ID"],
            "Online": peer["Online"],
            "TailscaleIPs": [f"{ip}/32" for ip in peer["TailscaleIPs"]],
        }


def _setup(monkeypatch, tmp_path, **overrides):
    svc = _sub("tailscale_service")
    sim = FakeTailscale()
    monkeypatch.setattr(svc, "run", sim)
    monkeypatch.setattr(
        svc,
        "which",
        lambda binary: f"/usr/pkg/bin/{binary}"
        if binary in ("tailscale", "service", "systemctl", "sudo")
        else None,
    )
    monkeypatch.setattr(svc, "have", lambda binary: binary == "tailscale")
    for name in ("TAILSCALE_AUTHKEY", "TS_AUTHKEY"):
        monkeypatch.delenv(name, raising=False)
    settings = {
        "hostname": "",
        "accept_routes": False,
        "exit_node": "",
        "exit_node_allow_lan_access": False,
        "advertise_exit_node": False,
        "advertise_routes": "",
        "advertise_tags": "",
        "ssh": False,
        "shields_up": False,
        "up_timeout_seconds": 30,
        "ping_count": 4,
        "ping_timeout_seconds": 5.0,
        "socket_path": "",
    }
    settings.update(overrides.pop("settings", {}))
    secrets = overrides.pop("secrets", {})
    services = FakeServices(settings=settings, profile_home=tmp_path, secrets=secrets)
    return svc, sim, services


def _host(services):
    pkg = _plugin()
    return TestHost(pkg.plugin, services=services, plugin_id=PLUGIN_ID)


# ── status ──────────────────────────────────────────────────────────────────


def test_status_summary_cli_and_tool(monkeypatch, tmp_path):
    svc, sim, services = _setup(monkeypatch, tmp_path)
    info = svc.status(services)
    assert info["installed"] is True
    assert info["version"] == "1.106.7"
    assert info["backend_state"] == "Running" and info["online"] is True
    assert info["hostname"] == "eva-node"
    assert info["dns_name"] == "eva-node.tailnet.ts.net"
    assert info["ips"] == ["100.64.0.2", "fd7a:115c:a1e0::2"]
    assert info["tailnet"] == "tailnet.ts.net"
    assert info["peer_count"] == 3 and info["peers_online"] == 2
    assert info["exit_node"] is None and info["health"] == []
    assert info["error"] == "" and info["healthy"] is True
    assert ["tailscale", "version"] in sim.calls
    assert ["tailscale", "status", "--json"] in sim.calls

    with _host(services) as host:
        text = host.run_command("tailscale status", [])
        assert text.status == 0 and "Running" in text.text and "eva-node" in text.text
        assert "peers:    3 (2 online)" in text.text
        payload = json.loads(host.run_command("tailscale status", ["--json"]).text)
        assert payload["backend_state"] == "Running" and payload["peer_count"] == 3
        tool = host.call_tool("tailscale_status", {})
        assert tool["hostname"] == "eva-node" and tool["online"] is True


def test_status_missing_binary_and_daemon_down(monkeypatch, tmp_path):
    svc, sim, services = _setup(monkeypatch, tmp_path)
    sim.daemon_up = False
    info = svc.status(services)
    assert info["backend_state"] == "stopped"
    assert "Failed to connect to local Tailscale daemon" in info["error"]
    assert info["version"] == "1.106.7"  # version works without the daemon
    assert info["installed"] is True

    with _host(services) as host:
        result = host.run_command("tailscale status", ["--json"])
        assert result.status == 1
        assert json.loads(result.text)["backend_state"] == "stopped"

    monkeypatch.setattr(svc, "have", lambda binary: False)
    monkeypatch.setattr(svc, "which", lambda binary: None)
    missing_services = FakeServices(
        settings={"ping_count": 4, "ping_timeout_seconds": 5.0, "up_timeout_seconds": 30},
        profile_home=tmp_path,
    )
    missing = svc.status(missing_services)
    assert missing["installed"] is False
    assert missing["backend_state"] == "unavailable"
    assert missing["error"] == "tailscale is not installed"
    with _host(missing_services) as host:
        result = host.run_command("tailscale status", [])
        assert result.status == 1 and "not installed" in result.text
        assert host.call_tool("tailscale_status", {})["installed"] is False


# ── devices ─────────────────────────────────────────────────────────────────


def test_devices_filters_cli_and_tool(monkeypatch, tmp_path):
    svc, sim, services = _setup(monkeypatch, tmp_path)
    row = svc.devices(services)
    assert row["count"] == 4 and row["total"] == 4
    assert row["devices"][0]["is_self"] is True and row["devices"][0]["hostname"] == "eva-node"
    nas = next(d for d in row["devices"] if d["hostname"] == "nas")
    assert nas["ipv4"] == "100.64.0.3" and nas["ipv6"] == ""
    assert nas["tags"] == ["tag:storage"] and nas["online"] is True
    laptop = next(d for d in row["devices"] if d["hostname"] == "laptop")
    assert laptop["online"] is False and laptop["last_seen"] == "2027-01-01T10:00:00Z"
    exit_peer = next(d for d in row["devices"] if d["hostname"] == "nyc-exit")
    assert exit_peer["exit_node_option"] is True and exit_peer["exit_node"] is False

    online = svc.devices(services, online_only=True, include_self=False)
    assert {d["hostname"] for d in online["devices"]} == {"nas", "nyc-exit"}
    assert online["total"] == 4
    tagged = svc.devices(services, tag="storage", include_self=False)
    assert [d["hostname"] for d in tagged["devices"]] == ["nas"]
    tagged_prefixed = svc.devices(services, tag="tag:mobile")
    assert [d["hostname"] for d in tagged_prefixed["devices"]] == ["laptop"]
    queried = svc.devices(services, query="100.64.0.9")
    assert [d["hostname"] for d in queried["devices"]] == ["nyc-exit"]

    with _host(services) as host:
        listed = json.loads(host.run_command("tailscale devices", ["--online", "--no-self", "--json"]).text)
        assert {d["hostname"] for d in listed["devices"]} == {"nas", "nyc-exit"}
        text = host.run_command("tailscale devices", ["--tag", "tag:storage"])
        assert "nas" in text.text and "eva-node" not in text.text
        tool = host.call_tool("tailscale_devices", {"online_only": True, "include_self": False})
        assert tool["count"] == 2 and tool["total"] == 4


# ── ping ────────────────────────────────────────────────────────────────────


def test_ping_direct_derp_noreply_cli_and_tool(monkeypatch, tmp_path):
    svc, sim, services = _setup(monkeypatch, tmp_path, settings={"ping_count": 2, "ping_timeout_seconds": 3.0})
    row = svc.ping(services, "nas")
    assert row["ok"] is True and row["pongs"] == 2
    assert row["direct"] is True and row["latency_ms"] == 21.0 and row["best_latency_ms"] == 21.0
    assert row["results"][0] == {
        "node": "nas", "ip": "100.64.0.3", "via": "192.0.2.11:41641",
        "direct": True, "latency_ms": 23.0,
    }
    assert sim.last_ping_args == ["--c", "2", "--timeout=3s", "nas"]

    sim.ping_mode = "derp"
    derp = svc.ping(services, "nas", count=1, timeout_seconds=8, until_direct=False)
    assert derp["ok"] is True and derp["direct"] is False
    assert derp["via"] == "DERP(tor)" and derp["latency_ms"] == 55.0
    assert sim.last_ping_args == [
        "--c", "1", "--timeout=8s", "--until-direct=false", "nas"
    ]

    sim.ping_mode = "noreply"
    none = svc.ping(services, "nas")
    assert none["ok"] is False and none["pongs"] == 0 and none["error"] == "no reply (timeout)"
    assert none["latency_ms"] is None

    with _host(services) as host:
        failed = host.run_command("tailscale ping", ["nas"])
        assert failed.status == 1 and "no reply" in failed.text
        sim.ping_mode = "direct"
        ok = json.loads(host.run_command("tailscale ping", ["nas", "--count", "1", "--json"]).text)
        assert ok["ok"] is True and ok["pongs"] == 1
        tool = host.call_tool("tailscale_ping", {"target": "nas", "count": 1})
        assert tool["ok"] is True and tool["direct"] is True


def test_ping_rejects_bad_targets_and_schema(monkeypatch, tmp_path):
    svc, sim, services = _setup(monkeypatch, tmp_path)
    with pytest.raises(svc.TailscaleError):
        svc.ping(services, "--evil")
    with pytest.raises(svc.TailscaleError):
        svc.ping(services, "has space")
    with pytest.raises(svc.TailscaleError):
        svc.ping(services, "nas", count=0)
    with _host(services) as host:
        assert isinstance(host.call_tool("tailscale_ping", {"target": ""}), ToolError)
        assert isinstance(host.call_tool("tailscale_ping", {"target": "-x"}), ToolError)
        with pytest.raises(ArgumentError):
            host.call_tool("tailscale_ping", {"target": "nas", "bogus": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("tailscale_ping", {})


# ── serve ───────────────────────────────────────────────────────────────────


def test_serve_lifecycle_cli_and_tool(monkeypatch, tmp_path):
    svc, sim, services = _setup(monkeypatch, tmp_path)
    empty = svc.serve(services)
    assert empty["action"] == "status" and empty["configured"] is False
    assert empty["entries"] == [] and empty["tcp"] == []

    served = svc.serve(services, action="serve", target="3000", port=8443, set_path="/app")
    assert served["served"] is True and served["mode"] == "https" and served["port"] == 8443
    assert sim.last_serve_args == ["--bg", "--yes", "--https=8443", "--set-path=/app", "3000"]

    http_row = svc.serve(services, action="serve", target="http://localhost:8080", mode="http")
    assert http_row["mode"] == "http" and http_row["port"] == 80
    assert sim.last_serve_args == ["--bg", "--yes", "--http=80", "http://localhost:8080"]

    status = svc.serve(services, action="status")
    assert status["configured"] is True
    assert status["entries"] == [{
        "host": "eva-node.tailnet.ts.net:80", "mount": "/",
        "proxy": "http://localhost:8080", "path": "", "text": False, "redirect": "",
    }]
    assert status["tcp"] == [{"port": "80", "https": False, "http": True, "tcp_forward": ""}]

    reset = svc.serve(services, action="reset")
    assert reset["reset"] is True
    assert sim.serve_config == {}

    with _host(services) as host:
        add = json.loads(host.run_command(
            "tailscale serve", ["3000", "--https", "8443", "--set-path", "/app", "--json"]
        ).text)
        assert add["served"] is True and add["port"] == 8443
        text = host.run_command("tailscale serve", [])
        assert "/app on eva-node.tailnet.ts.net:8443 -> http://127.0.0.1:3000" in text.text
        reset_row = json.loads(host.run_command("tailscale serve", ["reset", "--json"]).text)
        assert reset_row["reset"] is True
        tool = host.call_tool("tailscale_serve", {"action": "status"})
        assert tool["configured"] is False


def test_serve_validation(monkeypatch, tmp_path):
    svc, sim, services = _setup(monkeypatch, tmp_path)
    with pytest.raises(svc.TailscaleError):
        svc.serve(services, action="serve", target="")
    with pytest.raises(svc.TailscaleError):
        svc.serve(services, action="serve", target="--https=443")
    with pytest.raises(svc.TailscaleError):
        svc.serve(services, action="serve", target="3000", port=0)
    with pytest.raises(svc.TailscaleError):
        svc.serve(services, action="serve", target="3000", port=70000)
    with pytest.raises(svc.TailscaleError):
        svc.serve(services, action="serve", target="3000", set_path="relative")
    with pytest.raises(svc.TailscaleError):
        svc.serve(services, action="bogus")
    assert sim.last_serve_args == []
    with _host(services) as host:
        assert isinstance(host.call_tool("tailscale_serve", {"action": "serve", "target": "-bad"}), ToolError)
        result = host.run_command("tailscale serve", ["3000", "--https", "8443", "--http", "8080"])
        assert result.status == 1 and "either --https or --http" in result.text
        with pytest.raises(ArgumentError):
            host.call_tool("tailscale_serve", {"action": "funnel", "target": "3000"})


# ── up / down ───────────────────────────────────────────────────────────────


def test_up_flags_settings_args_and_readback(monkeypatch, tmp_path):
    svc, sim, services = _setup(
        monkeypatch,
        tmp_path,
        settings={
            "hostname": "eva-node",
            "accept_routes": True,
            "advertise_exit_node": True,
            "advertise_routes": "10.0.0.0/8",
            "advertise_tags": "tag:server",
            "ssh": True,
            "up_timeout_seconds": 45,
        },
    )
    row = svc.up(services)
    assert row["up"] is True and row["daemon_started"] is False
    assert row["backend_state"] == "Running" and row["online"] is True
    assert row["auth_key_used"] is False
    assert sim.last_up_args == [
        "--hostname=eva-node",
        "--accept-routes",
        "--advertise-exit-node",
        "--ssh",
        "--advertise-routes=10.0.0.0/8",
        "--advertise-tags=tag:server",
        "--timeout=45s",
    ]
    assert ["tailscale", "status", "--json"] in sim.calls  # daemon probe
    assert ["tailscale", "up", *sim.last_up_args] in sim.calls
    # read back after up
    assert sim.calls[-1] == ["tailscale", "status", "--json"]

    # explicit arguments override settings; explicit False sends --flag=false
    row = svc.up(
        services,
        hostname="box-2",
        accept_routes=False,
        exit_node="nyc-exit",
        exit_node_allow_lan_access=True,
        advertise_routes="",
        reset=True,
        timeout_seconds=10,
    )
    assert row["hostname"] == "box-2"
    assert sim.last_up_args == [
        "--hostname=box-2",
        "--accept-routes=false",
        "--advertise-exit-node",
        "--ssh",
        "--exit-node=nyc-exit",
        "--exit-node-allow-lan-access",
        "--advertise-routes=",
        "--advertise-tags=tag:server",
        "--reset",
        "--timeout=10s",
    ]
    assert row["exit_node"]["hostname"] == "nyc-exit"

    with pytest.raises(svc.TailscaleError):
        svc.up(services, hostname="-bad")
    with pytest.raises(svc.TailscaleError):
        svc.up(services, advertise_routes="not-a-cidr")
    with pytest.raises(svc.TailscaleError):
        svc.up(services, advertise_tags="bad tag")
    with pytest.raises(svc.TailscaleError):
        svc.up(services, timeout_seconds=0)


def test_up_auth_key_temp_file_and_secret_scrubbing(monkeypatch, tmp_path):
    svc, sim, services = _setup(
        monkeypatch, tmp_path, secrets={"EVA_TAILSCALE_AUTHKEY": SECRET}
    )
    row = svc.up(services)
    assert row["auth_key_used"] is True
    assert sim.auth_key_content == SECRET
    assert sim.auth_key_mode == 0o600
    assert sim.auth_key_path and not Path(sim.auth_key_path).exists()  # deleted after the call
    assert any(token.startswith("--auth-key=file:") for token in sim.last_up_args)
    assert SECRET not in json.dumps(row)
    assert SECRET not in " ".join(sim.last_up_args)

    # failure message is scrubbed of the secret
    sim.up_failure = "auth failed for key {KEY}; check the key"
    with pytest.raises(svc.TailscaleError) as excinfo:
        svc.up(services)
    assert SECRET not in str(excinfo.value)
    assert "[redacted]" in str(excinfo.value)
    assert sim.auth_key_path and not Path(sim.auth_key_path).exists()

    # legacy environment variable fallback when the Eva secret is absent
    monkeypatch.setattr(svc, "have", lambda binary: binary == "tailscale")
    plain = FakeServices(settings={}, profile_home=tmp_path, secrets={})
    sim.up_failure = None
    monkeypatch.setenv("TS_AUTHKEY", SECRET)
    row = svc.up(plain)
    assert row["auth_key_used"] is True and sim.auth_key_content == SECRET
    assert SECRET not in json.dumps(row)

    # undeclared secret lookups that raise are tolerated
    class DenyingSecrets:
        def get(self, name):
            raise ValueError("not declared")

    plain.secrets = DenyingSecrets()
    monkeypatch.delenv("TS_AUTHKEY")
    row = svc.up(plain)
    assert row["auth_key_used"] is False


def test_up_starts_daemon_when_unreachable(monkeypatch, tmp_path):
    svc, sim, services = _setup(monkeypatch, tmp_path)
    sim.daemon_up = False
    row = svc.up(services)
    assert row["up"] is True and row["daemon_started"] is True
    assert ["service", "tailscaled", "start"] in sim.calls
    assert row["backend_state"] == "Running"

    sim.daemon_up = False
    monkeypatch.setattr(svc, "_service_start_argv", lambda: None)
    with pytest.raises(svc.TailscaleError) as excinfo:
        svc.up(services)
    assert "tailscaled is not running" in str(excinfo.value)

    # service start returns success but the socket never comes up
    sim.daemon_up = False
    monkeypatch.setattr(svc, "_service_start_argv", lambda: ["service", "tailscaled", "start"])
    calls = []

    def fake_start(argv, *, timeout=60.0, input_text=None):
        calls.append([str(a) for a in argv])
        if Path(str(argv[0])).name == "service":
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(
            argv, 1, "", "Failed to connect to local Tailscale daemon; dial unix /var/run/tailscale/tailscaled.sock"
        )

    monkeypatch.setattr(svc, "run", fake_start)
    monkeypatch.setattr(svc.time, "sleep", lambda _seconds: None)
    with pytest.raises(svc.TailscaleError) as excinfo:
        svc.up(services)
    assert "not reachable yet" in str(excinfo.value)
    assert calls.count(["service", "tailscaled", "start"]) == 1
    assert len(calls) == 12  # 1 probe + service start + 10 status retries


def test_down_cli_and_tool(monkeypatch, tmp_path):
    svc, sim, services = _setup(monkeypatch, tmp_path)
    row = svc.down(services)
    assert row["down"] is True and row["backend_state"] == "Stopped" and row["online"] is False
    assert ["tailscale", "down"] in sim.calls
    assert sim.calls[-1] == ["tailscale", "status", "--json"]

    with _host(services) as host:
        result = json.loads(host.run_command("tailscale down", ["--json"]).text)
        assert result["down"] is True and result["backend_state"] == "Stopped"
        tool = host.call_tool("tailscale_down", {})
        assert tool["down"] is True

    sim.down_failure = "permission denied"
    with pytest.raises(svc.TailscaleError) as excinfo:
        svc.down(services)
    assert "permission denied" in str(excinfo.value)


# ── exit node ───────────────────────────────────────────────────────────────


def test_exit_node_list_use_clear(monkeypatch, tmp_path):
    svc, sim, services = _setup(monkeypatch, tmp_path)
    listed = svc.exit_node(services, action="list")
    assert listed["current"] is None and listed["count"] == 1
    assert listed["exit_nodes"][0]["hostname"] == "nyc-exit"
    assert listed["exit_nodes"][0]["selected"] is False
    assert listed["exit_nodes"][0]["online"] is True

    used = svc.exit_node(services, action="use", target="nyc-exit", allow_lan_access=True)
    assert used["changed"] is True and used["verified"] is True
    assert used["current"]["hostname"] == "nyc-exit" and used["current"]["online"] is True
    assert ["tailscale", "set", "--exit-node=nyc-exit", "--exit-node-allow-lan-access"] in sim.calls

    svc.exit_node(services, action="use", target="nyc-exit", allow_lan_access=False)
    assert [
        "tailscale", "set", "--exit-node=nyc-exit", "--exit-node-allow-lan-access=false"
    ] in sim.calls

    after = svc.exit_node(services, action="list")
    assert after["current"]["id"] == "nPEER2CNTRL"
    assert after["exit_nodes"][0]["selected"] is True

    cleared = svc.exit_node(services, action="clear")
    assert cleared["verified"] is True and cleared["current"] is None
    assert ["tailscale", "set", "--exit-node="] in sim.calls

    with pytest.raises(svc.TailscaleError):
        svc.exit_node(services, action="use", target="-bad")
    with _host(services) as host:
        use = json.loads(host.run_command(
            "tailscale exit-node", ["use", "100.64.0.9", "--allow-lan-access", "--json"]
        ).text)
        assert use["verified"] is True and use["exit_node"] == "100.64.0.9"
        assert ["tailscale", "set", "--exit-node=100.64.0.9", "--exit-node-allow-lan-access"] in sim.calls
        text = host.run_command("tailscale exit-node", ["list"])
        assert "Current exit node: nyc-exit" in text.text
        clear_tool = host.call_tool("tailscale_exit_node", {"action": "clear"})
        assert clear_tool["verified"] is True
        with pytest.raises(ArgumentError):
            host.call_tool("tailscale_exit_node", {"action": "drop"})


# ── send ────────────────────────────────────────────────────────────────────


def test_send_file_cli_and_tool(monkeypatch, tmp_path):
    svc, sim, services = _setup(monkeypatch, tmp_path)
    payload = tmp_path / "report.txt"
    payload.write_text("hello tailnet\n", encoding="utf-8")

    row = svc.send(services, str(payload), "nas")
    assert row["sent"] is True and row["device"] == "nas"
    assert row["path"] == str(payload.resolve()) and row["size_bytes"] == 14
    assert sim.last_send_args == [str(payload.resolve()), "nas:"]

    missing = tmp_path / "nope.txt"
    with pytest.raises(svc.TailscaleError):
        svc.send(services, str(missing), "nas")
    with pytest.raises(svc.TailscaleError):
        svc.send(services, str(tmp_path), "nas")
    with pytest.raises(svc.TailscaleError):
        svc.send(services, str(payload), "nas; rm -rf /")
    with pytest.raises(svc.TailscaleError):
        svc.send(services, "", "nas")

    sim.file_failure = "taildrop is not enabled on nas"
    with pytest.raises(svc.TailscaleError) as excinfo:
        svc.send(services, str(payload), "nas")
    assert "taildrop is not enabled" in str(excinfo.value)
    sim.file_failure = None

    with _host(services) as host:
        sent = json.loads(host.run_command("tailscale send", [str(payload), "nas", "--json"]).text)
        assert sent["sent"] is True and sent["size_bytes"] == 14
        text = host.run_command("tailscale send", [str(payload), "nas"])
        assert "report.txt" in text.text and "nas" in text.text
        tool = host.call_tool("tailscale_send", {"path": str(payload), "device": "nas"})
        assert tool["sent"] is True
        assert isinstance(host.call_tool("tailscale_send", {"path": str(missing), "device": "nas"}), ToolError)


# ── permissions / argv construction ─────────────────────────────────────────


def test_privilege_prefix_and_socket_flag(monkeypatch, tmp_path):
    svc, sim, services = _setup(monkeypatch, tmp_path, settings={"socket_path": "/var/run/ts-alt.sock"})
    assert svc.status(services)["backend_state"] == "Running"
    assert sim.calls[0] == ["tailscale", "--socket=/var/run/ts-alt.sock", "version"]
    assert ["tailscale", "--socket=/var/run/ts-alt.sock", "status", "--json"] in sim.calls

    monkeypatch.setattr(svc, "_priv_prefix", lambda: ("sudo", "-n"))
    svc.status(services)
    assert [
        "sudo", "-n", "tailscale", "--socket=/var/run/ts-alt.sock", "status", "--json"
    ] in sim.calls

    monkeypatch.setattr(svc, "_priv_prefix", lambda: None)
    info = svc.status(services)
    assert info["backend_state"] == "stopped"
    assert "root or passwordless sudo" in info["error"]
    with pytest.raises(svc.TailscaleError):
        svc.devices(services)


def test_service_start_argv_per_platform(monkeypatch):
    svc = _sub("tailscale_service")
    monkeypatch.setattr(svc.sys, "platform", "linux")
    monkeypatch.setattr(svc, "which", lambda binary: f"/usr/bin/{binary}" if binary == "systemctl" else None)
    assert svc._service_start_argv() == ["systemctl", "start", "tailscaled"]

    monkeypatch.setattr(svc.sys, "platform", "netbsd11.1")
    monkeypatch.setattr(svc, "which", lambda binary: "/usr/sbin/service" if binary == "service" else None)
    assert svc._service_start_argv() == ["service", "tailscaled", "start"]

    monkeypatch.setattr(svc, "which", lambda binary: None)
    monkeypatch.setattr(svc.os.path, "exists", lambda path: False)
    assert svc._service_start_argv() is None


def test_service_start_argv_uses_rc_script_without_service(monkeypatch):
    svc = _sub("tailscale_service")
    monkeypatch.setattr(svc.sys, "platform", "freebsd14.0")
    monkeypatch.setattr(svc, "which", lambda binary: None)
    monkeypatch.setattr(svc.os.path, "exists", lambda path: path == "/etc/rc.d/tailscaled")
    assert svc._service_start_argv() == ["/etc/rc.d/tailscaled", "start"]


# ── plugin surface ──────────────────────────────────────────────────────────


def test_plugin_registers_eight_tools_and_expected_cli(monkeypatch, tmp_path):
    pkg = _plugin()
    names = {tool.name for tool in pkg.plugin.tools}
    assert names == {
        "tailscale_status",
        "tailscale_devices",
        "tailscale_ping",
        "tailscale_serve",
        "tailscale_up",
        "tailscale_down",
        "tailscale_exit_node",
        "tailscale_send",
    }
    assert {tool.toolset for tool in pkg.plugin.tools} == {"tailscale"}

    svc, sim, services = _setup(monkeypatch, tmp_path)
    with _host(services) as host:
        for command, argv in (
            ("tailscale status", ["--json"]),
            ("tailscale devices", ["--json"]),
            ("tailscale ping", ["nas", "--json"]),
            ("tailscale serve", ["--json"]),
            ("tailscale up", ["--json"]),
            ("tailscale down", ["--json"]),
            ("tailscale exit-node", ["--json"]),
        ):
            result = host.run_command(command, argv)
            assert result.status == 0, f"{command} failed: {result.text}"
        root = host.run_command("tailscale", [])
        assert "eva tailscale status" in root.text
        # tool-call smoke for all eight tools
        assert host.call_tool("tailscale_status", {})["installed"] is True
        assert host.call_tool("tailscale_devices", {})["count"] == 4
        assert host.call_tool("tailscale_ping", {"target": "nas"})["ok"] is True
        assert host.call_tool("tailscale_serve", {"action": "status"})["action"] == "status"
        assert host.call_tool("tailscale_up", {})["up"] is True
        assert host.call_tool("tailscale_down", {})["down"] is True
        assert host.call_tool("tailscale_exit_node", {"action": "list"})["count"] == 1
        payload = tmp_path / "f.bin"
        payload.write_bytes(b"abc")
        assert host.call_tool("tailscale_send", {"path": str(payload), "device": "nas"})["sent"] is True


def test_up_tool_schema_strict_and_blank_values(monkeypatch, tmp_path):
    svc, sim, services = _setup(monkeypatch, tmp_path)
    with _host(services) as host:
        with pytest.raises(ArgumentError):
            host.call_tool("tailscale_up", {"bogus": True})
        with pytest.raises(ArgumentError):
            host.call_tool("tailscale_ping", {"target": "nas", "count": "many"})
        assert isinstance(host.call_tool("tailscale_send", {"path": "", "device": "nas"}), ToolError)
        assert isinstance(host.call_tool("tailscale_exit_node", {"action": "use", "target": ""}), ToolError)
