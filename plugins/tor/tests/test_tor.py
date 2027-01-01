"""Offline tests for the Tor plugin (fake service runner + fake control socket)."""

from __future__ import annotations

import importlib
import importlib.util
import json
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "tor"

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))


def _plugin():
    name = "eva_tor_plugin"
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
    return importlib.import_module(f"eva_tor_plugin.{name}")


class FakeRunner:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        base = Path(argv[0]).name
        if base == "tor" and "--version" in argv:
            return subprocess.CompletedProcess(argv, 0, "Tor 0.4.9.18 running on NetBSD\n", "")
        if base == "tor" and "--verify-config" in argv:
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")


class FakeStream:
    def __init__(self, lines):
        self.lines = list(lines)
        self.written = []

    def write(self, data):
        self.written.append(data.decode("utf-8", "replace"))

    def readline(self):
        if self.lines:
            return (self.lines.pop(0) + "\r\n").encode()
        return b""


class FakeSock:
    def __init__(self, lines):
        self.stream = FakeStream(lines)

    def makefile(self, mode, buffering=0):
        return self.stream

    def close(self):
        pass


def _services(tmp_path, **overrides):
    settings = {
        "socks_port": 19050,
        "control_port": 19051,
        "exit_country": "",
        "bridges": [],
        "config_dir": str(tmp_path / "toretc"),
    }
    settings.update(overrides)
    confdir = Path(settings["config_dir"])
    confdir.mkdir(parents=True, exist_ok=True)
    (confdir / "torrc").write_text("# stock torrc\n")
    return FakeServices(settings=settings, profile_home=tmp_path)


def _setup(monkeypatch, tmp_path, **overrides):
    svc = _sub("tor_service")
    runner = FakeRunner()
    monkeypatch.setattr(svc, "run", runner)
    monkeypatch.setattr(svc, "have", lambda binary: True)
    monkeypatch.setattr(svc, "which", lambda binary: "/usr/pkg/bin/" + binary)
    monkeypatch.setattr(svc, "tor_binary", lambda: "/usr/pkg/bin/tor")
    services = _services(tmp_path, **overrides)
    return svc, runner, services


def test_apply_renders_fragment_and_includes_once(monkeypatch, tmp_path):
    svc, runner, services = _setup(
        monkeypatch, tmp_path, exit_country="nl", bridges=["obfs4 192.0.2.1:443 AAAA cert=xyz iat-mode=0"]
    )
    row = svc.apply_config(services)
    assert row["verified"] is True and row["include_added"] is True
    fragment = Path(row["fragment"]).read_text()
    assert "SocksPort 127.0.0.1:19050" in fragment
    assert "ControlPort 127.0.0.1:19051" in fragment
    assert "CookieAuthentication 1" in fragment
    assert "ExitNodes {NL}" in fragment and "StrictNodes 1" in fragment
    assert "Bridge obfs4 192.0.2.1:443" in fragment and "UseBridges 1" in fragment
    torrc = Path(row["torrc"]).read_text()
    assert torrc.count("%include") == 1 and "# stock torrc" in torrc
    assert any("--verify-config" in c for c in runner.calls)
    # second apply: include not duplicated
    row2 = svc.apply_config(services)
    assert row2["include_added"] is False
    assert Path(row["torrc"]).read_text().count("%include") == 1


def test_apply_rejects_bad_verify_and_bad_country(monkeypatch, tmp_path):
    svc, runner, services = _setup(monkeypatch, tmp_path)
    def failing(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 1, "", "unknown option\n")
    monkeypatch.setattr(svc, "run", failing)
    with pytest.raises(svc.TorError):
        svc.apply_config(services)
    bad = _services(tmp_path, exit_country="NLD")
    with pytest.raises(svc.TorError):
        svc.read_config(bad)


def test_socks_listening_real_socket(monkeypatch, tmp_path):
    svc, runner, services = _setup(monkeypatch, tmp_path, socks_port=0)
    cfg = svc.read_config(services)
    assert svc.socks_listening(cfg) is False  # port 0 = disabled
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    try:
        cfg2 = svc.TorConfig(socks_port=port)
        assert svc.socks_listening(cfg2) is True
    finally:
        listener.close()


def test_start_stop_use_service(monkeypatch, tmp_path):
    svc, runner, services = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(svc, "service_argv", lambda action: ["/etc/rc.d/tor", {"start": "onestart", "stop": "onestop"}[action]])
    state = {"listening": False}
    monkeypatch.setattr(svc, "socks_listening", lambda cfg: state["listening"])
    monkeypatch.setattr(svc, "_wait_listener", lambda cfg, want, timeout=10.0: want == state["listening"] or (state.__setitem__("listening", want) or True))
    started = svc.start(services)
    assert started["started"] is True
    assert runner.calls[-1] == ["/etc/rc.d/tor", "onestart"]
    again = svc.start(services)
    assert again["already_running"] is True
    stopped = svc.stop(services)
    assert stopped["stopped"] is True
    assert runner.calls[-1] == ["/etc/rc.d/tor", "onestop"]


def test_control_bootstrap_parsing(monkeypatch, tmp_path):
    svc, runner, services = _setup(monkeypatch, tmp_path)
    confdir = Path(services.settings.get("config_dir"))
    (confdir / "control_auth_cookie").write_bytes(b"\x01\x02\x03")
    lines = [
        "250 OK",
        "250-status/bootstrap-phase=NOTICE BOOTSTRAP PROGRESS=80 TAG=conn_done SUMMARY=\"Connected to a relay\"",
        "250 OK",
        "250-version=0.4.9.18",
        "250 OK",
    ]
    fake = FakeSock(lines)
    monkeypatch.setattr(svc, "_open_control", lambda cfg: fake)
    cfg = svc.read_config(services)
    info = svc.control_info(cfg)
    assert info["bootstrap_progress"] == 80
    assert info["version"] == "0.4.9.18"
    assert any("AUTHENTICATE 010203" in w for w in fake.stream.written)


def test_status_and_cli_tools(monkeypatch, tmp_path):
    svc, runner, services = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(svc, "socks_listening", lambda cfg: False)
    pkg = _plugin()
    host = TestHost(pkg.plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        st = host.run_command("tor status")
        assert st.status == 0 and "19050" in st.text
        applied = host.run_command("tor apply", {"json": True})
        payload = json.loads(applied.text)
        assert payload["verified"] is True and payload["fragment"].endswith("eva-tor.conf")
        tool = host.call_tool("tor_status", {})
        assert tool["installed"] is True and tool["socks_port"] == 19050
