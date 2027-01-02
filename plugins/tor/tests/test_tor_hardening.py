"""Offline hardening tests for the Tor plugin (fakes only: fake runner + fake control socket).

Nothing here runs the real tor binary or service, touches a real torrc, or opens the
real control port (control tests use an in-memory fake socket; the only real sockets
are in the pre-existing suite).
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
PLUGIN_ID = "tor"
TOR_BIN = "/usr/pkg/bin/tor"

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
    """Fake command runner: records argv, answers tor --version/--verify-config."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.verify_rc = 0
        self.verify_stderr = ""
        self.version_stdout = "Tor 0.4.9.18 running on NetBSD\nTor library 0.4.9.18\n"
        self.failures: dict[tuple, tuple[int, str]] = {}
        # (path, callable) probed at verify time to observe install ordering
        self.verify_probe = None
        self.probe_snapshots: list[tuple[bool, str]] = []

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        for prefix, (rc, err) in self.failures.items():
            if tuple(argv[: len(prefix)]) == tuple(prefix):
                return subprocess.CompletedProcess(argv, rc, "", err)
        if "--verify-config" in argv:
            if self.verify_probe is not None:
                path = Path(self.verify_probe)
                self.probe_snapshots.append(
                    (path.is_file(), path.read_text() if path.is_file() else "")
                )
            return subprocess.CompletedProcess(argv, self.verify_rc, "", self.verify_stderr)
        if "--version" in argv:
            return subprocess.CompletedProcess(argv, 0, self.version_stdout, "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def verify_calls(self):
        return [c for c in self.calls if "--verify-config" in c]


class FakeStream:
    def __init__(self, lines):
        self.lines = list(lines)
        self.written: list[str] = []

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


def _services(tmp_path, *, write_torrc=True, **overrides):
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
    if write_torrc and not (confdir / "torrc").exists():
        (confdir / "torrc").write_text("# stock torrc\n")
    return FakeServices(settings=settings, profile_home=tmp_path)


def _setup(monkeypatch, tmp_path, **overrides):
    svc = _sub("tor_service")
    runner = FakeRunner()
    monkeypatch.setattr(svc, "run", runner)
    monkeypatch.setattr(svc, "have", lambda binary: True)
    monkeypatch.setattr(svc, "which", lambda binary: "/usr/pkg/bin/" + binary)
    monkeypatch.setattr(svc, "tor_binary", lambda: TOR_BIN)
    services = _services(tmp_path, **overrides)
    return svc, runner, services


def _confdir(services) -> Path:
    return Path(services.settings.get("config_dir"))


# ── settings validation: ports ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw,expected",
    [
        (0, 0),
        (1, 1),
        (9050, 9050),
        (65535, 65535),
        (-1, 0),
        (-100, 0),
        (65536, 65535),
        (999999, 65535),
        ("19050", 19050),
        ("junk", 9050),  # unparsable socks port falls back to the default
        (None, 9050),
    ],
)
def test_socks_port_bounds(monkeypatch, tmp_path, raw, expected):
    svc, _, _ = _setup(monkeypatch, tmp_path)
    services = _services(tmp_path, socks_port=raw)
    assert svc.read_config(services).socks_port == expected


@pytest.mark.parametrize(
    "raw,expected",
    [(0, 0), (65535, 65535), (65536, 65535), (-5, 0), ("junk", 9051), (None, 9051)],
)
def test_control_port_bounds(monkeypatch, tmp_path, raw, expected):
    svc, _, _ = _setup(monkeypatch, tmp_path)
    services = _services(tmp_path, control_port=raw)
    assert svc.read_config(services).control_port == expected


# ── settings validation: exit country + bridges ─────────────────────────────


@pytest.mark.parametrize(
    "raw,expected", [("", ""), ("nl", "NL"), (" NL ", "NL"), ("cA", "CA"), (None, "")]
)
def test_exit_country_normalisation(monkeypatch, tmp_path, raw, expected):
    svc, _, _ = _setup(monkeypatch, tmp_path)
    services = _services(tmp_path, exit_country=raw)
    assert svc.read_config(services).exit_country == expected


@pytest.mark.parametrize("raw", ["N", "NLD", "N1", "1N", "N L", "nl!", "n,l"])
def test_exit_country_rejected(monkeypatch, tmp_path, raw):
    svc, _, _ = _setup(monkeypatch, tmp_path)
    services = _services(tmp_path, exit_country=raw)
    with pytest.raises(svc.TorError, match="exit_country"):
        svc.read_config(services)


@pytest.mark.parametrize(
    "raw,expected",
    [
        (["obfs4 192.0.2.1:443 FP cert=x iat-mode=0"], ("obfs4 192.0.2.1:443 FP cert=x iat-mode=0",)),
        (["Bridge obfs4 192.0.2.2:443 FP"], ("obfs4 192.0.2.2:443 FP",)),
        (["bridge obfs4 192.0.2.3:443 FP"], ("obfs4 192.0.2.3:443 FP",)),
        (["# a comment", "", "   ", " obfs4 192.0.2.4:443 FP "], ("obfs4 192.0.2.4:443 FP",)),
        ("obfs4 192.0.2.5:443 FP\n# comment\nobfs4 192.0.2.6:443 FP\n",
         ("obfs4 192.0.2.5:443 FP", "obfs4 192.0.2.6:443 FP")),
        (None, ()),
        (12345, ()),
        ([443, "obfs4 192.0.2.7:443 FP"], ("443", "obfs4 192.0.2.7:443 FP")),
    ],
)
def test_bridge_normalisation(monkeypatch, tmp_path, raw, expected):
    svc, _, _ = _setup(monkeypatch, tmp_path)
    assert svc._norm_bridges(raw) == expected
    services = _services(tmp_path, bridges=raw)
    assert svc.read_config(services).bridges == expected


# ── fragment rendering ──────────────────────────────────────────────────────


def test_render_fragment_ports_disabled_omits_listeners(monkeypatch, tmp_path):
    svc, _, _ = _setup(monkeypatch, tmp_path)
    text = svc.render_fragment(svc.TorConfig(socks_port=0, control_port=0))
    lines = text.splitlines()
    assert "SocksPort 0" in lines
    assert not any(l.startswith("ControlPort") for l in lines)
    assert not any(l.startswith("CookieAuthentication") for l in lines)
    assert not any(l.startswith("ExitNodes") or l.startswith("StrictNodes") for l in lines)
    assert not any(l.startswith("Bridge ") or l.startswith("UseBridges") for l in lines)


def test_render_fragment_full_shape_and_loopback_only(monkeypatch, tmp_path):
    svc, _, _ = _setup(monkeypatch, tmp_path)
    cfg = svc.TorConfig(
        socks_port=19050, control_port=19051, exit_country="NL",
        bridges=("obfs4 192.0.2.1:443 FP cert=x iat-mode=0",),
    )
    lines = svc.render_fragment(cfg).splitlines()
    assert lines[1:] == [
        "SocksPort 127.0.0.1:19050",
        "SocksListenAddress 127.0.0.1",
        "ControlPort 127.0.0.1:19051",
        "CookieAuthentication 1",
        "ExitNodes {NL}",
        "StrictNodes 1",
        "Bridge obfs4 192.0.2.1:443 FP cert=x iat-mode=0",
        "UseBridges 1",
    ]
    # every listener is loopback-bound; no wildcard bind sneaks in
    assert not any("0.0.0.0" in l for l in lines)


def test_render_fragment_is_secret_free(monkeypatch, tmp_path):
    svc, _, services = _setup(monkeypatch, tmp_path, exit_country="ca")
    confdir = _confdir(services)
    cookie = b"\xde\xad\xbe\xef" * 4
    (confdir / "control_auth_cookie").write_bytes(cookie)
    text = svc.render_fragment(svc.read_config(services))
    assert cookie.hex() not in text
    assert "AUTHENTICATE" not in text
    assert "control_auth_cookie" not in text
    assert "CookieAuthentication 1" in text  # the setting, never the secret itself


# ── apply: verify gating (rejected render installs nothing) ─────────────────


def test_apply_verifies_before_installing_fragment(monkeypatch, tmp_path):
    svc, runner, services = _setup(monkeypatch, tmp_path, exit_country="nl")
    confdir = _confdir(services)
    fragment = confdir / "eva-tor.conf"
    fragment.write_text("# previous good fragment\n")
    runner.verify_probe = fragment
    row = svc.apply_config(services)
    assert row["verified"] is True
    # at verify time the previously installed fragment was still untouched
    assert runner.probe_snapshots == [(True, "# previous good fragment\n")]
    verify = runner.verify_calls()
    assert len(verify) == 1
    argv = verify[0]
    assert argv[0] == TOR_BIN
    assert argv[1:4] == ["--defaults-torrc", "/dev/null", "-f"]
    assert argv[5] == "--verify-config"
    assert Path(argv[4]) != fragment  # verification ran on a staging file
    assert Path(argv[4]).parent == fragment.parent
    # after a successful verify the new fragment is installed
    assert "ExitNodes {NL}" in fragment.read_text()


def test_apply_rejected_verify_leaves_fragment_and_torrc_untouched(monkeypatch, tmp_path):
    svc, runner, services = _setup(monkeypatch, tmp_path, exit_country="nl")
    confdir = _confdir(services)
    fragment = confdir / "eva-tor.conf"
    fragment.write_text("# previous good fragment\n")
    torrc = confdir / "torrc"
    torrc_before = torrc.read_text()
    runner.verify_rc = 1
    runner.verify_stderr = "bad option\n"
    with pytest.raises(svc.TorError, match="verify-config rejected.*bad option"):
        svc.apply_config(services)
    assert fragment.read_text() == "# previous good fragment\n"
    assert torrc.read_text() == torrc_before
    assert "%include" not in torrc.read_text()
    leftovers = [p.name for p in confdir.iterdir() if ".tmp-eva" in p.name or "verify" in p.name]
    assert leftovers == []


def test_apply_rejected_verify_without_previous_fragment_creates_none(monkeypatch, tmp_path):
    svc, runner, services = _setup(monkeypatch, tmp_path)
    confdir = _confdir(services)
    assert not (confdir / "eva-tor.conf").exists()
    runner.verify_rc = 1
    runner.verify_stderr = "unknown option\n"
    with pytest.raises(svc.TorError, match="verify-config rejected"):
        svc.apply_config(services)
    assert not (confdir / "eva-tor.conf").exists()
    assert (confdir / "torrc").read_text() == "# stock torrc\n"


def test_apply_without_tor_binary_installs_nothing(monkeypatch, tmp_path):
    svc, runner, services = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(svc, "tor_binary", lambda: None)
    confdir = _confdir(services)
    with pytest.raises(svc.TorError, match="tor is not installed"):
        svc.apply_config(services)
    assert runner.calls == []
    assert not (confdir / "eva-tor.conf").exists()
    assert (confdir / "torrc").read_text() == "# stock torrc\n"


def test_apply_missing_config_dir_installs_nothing(monkeypatch, tmp_path):
    svc, runner, _ = _setup(monkeypatch, tmp_path)
    missing = tmp_path / "no-such-dir"
    services = FakeServices(
        settings={"socks_port": 19050, "control_port": 19051, "exit_country": "",
                  "bridges": [], "config_dir": str(missing)},
        profile_home=tmp_path,
    )
    with pytest.raises(svc.TorError, match="does not exist"):
        svc.apply_config(services)
    assert runner.calls == []
    assert not missing.exists()


# ── apply: %include idempotence ─────────────────────────────────────────────


def test_apply_preseeded_include_not_duplicated(monkeypatch, tmp_path):
    svc, runner, services = _setup(monkeypatch, tmp_path, write_torrc=False)
    confdir = _confdir(services)
    fragment = confdir / "eva-tor.conf"
    torrc = confdir / "torrc"
    torrc.write_text(f"# mine\n%include {fragment}\nSocksPort 9050\n")
    row = svc.apply_config(services)
    assert row["include_added"] is False
    assert torrc.read_text().count("%include") == 1
    assert "SocksPort 9050" in torrc.read_text()


def test_apply_torrc_without_trailing_newline(monkeypatch, tmp_path):
    svc, runner, services = _setup(monkeypatch, tmp_path, write_torrc=False)
    confdir = _confdir(services)
    torrc = confdir / "torrc"
    torrc.write_text("# stock torrc")  # no trailing newline
    row = svc.apply_config(services)
    assert row["include_added"] is True
    assert torrc.read_text() == f"# stock torrc\n%include {confdir / 'eva-tor.conf'}\n"


def test_apply_creates_missing_torrc_and_rerender_is_stable(monkeypatch, tmp_path):
    svc, runner, services = _setup(monkeypatch, tmp_path, write_torrc=False)
    confdir = _confdir(services)
    torrc = confdir / "torrc"
    assert not torrc.exists()
    row1 = svc.apply_config(services)
    assert row1["include_added"] is True
    assert torrc.read_text() == f"%include {confdir / 'eva-tor.conf'}\n"
    fragment1 = (confdir / "eva-tor.conf").read_text()
    row2 = svc.apply_config(services)
    assert row2["include_added"] is False
    assert torrc.read_text().count("%include") == 1
    assert (confdir / "eva-tor.conf").read_text() == fragment1  # idempotent re-render


def test_apply_restart_verified_then_restarts(monkeypatch, tmp_path):
    svc, runner, services = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(svc, "service_argv", lambda action: ["/etc/rc.d/tor", {"start": "onestart", "stop": "onestop"}[action]])
    state = {"listening": False}
    monkeypatch.setattr(svc, "socks_listening", lambda cfg: state["listening"])

    def fake_wait(cfg, want, timeout=10.0):
        state["listening"] = want
        return True

    monkeypatch.setattr(svc, "_wait_listener", fake_wait)
    row = svc.apply_config(services, restart=True)
    assert row["restarted"] is True and row["verified"] is True
    kinds = ["verify" if "--verify-config" in c else c[1] for c in runner.calls]
    assert kinds.index("verify") < kinds.index("onestart")


# ── start/stop command construction + error surfacing ───────────────────────


def _service_setup(monkeypatch, tmp_path, *, listening=False, argv=("/etc/rc.d/tor", "onestart")):
    svc, runner, services = _setup(monkeypatch, tmp_path)
    state = {"listening": listening}
    monkeypatch.setattr(svc, "socks_listening", lambda cfg: state["listening"])
    monkeypatch.setattr(svc, "service_argv", lambda action: list(argv) if argv else None)
    return svc, runner, services, state


def test_start_no_service_found_refused(monkeypatch, tmp_path):
    svc, runner, services, _ = _service_setup(monkeypatch, tmp_path, argv=None)
    with pytest.raises(svc.TorError, match="no tor service found"):
        svc.start(services)
    assert runner.calls == []


def test_start_service_failure_surfaces_stderr(monkeypatch, tmp_path):
    svc, runner, services, state = _service_setup(monkeypatch, tmp_path)
    runner.failures[("/etc/rc.d/tor", "onestart")] = (1, "permission denied\n")
    monkeypatch.setattr(svc, "_wait_listener", lambda cfg, want, timeout=10.0: True)
    with pytest.raises(svc.TorError, match=r"starting tor failed: permission denied"):
        svc.start(services)
    assert state["listening"] is False


def test_start_socks_never_listens_raises(monkeypatch, tmp_path):
    svc, runner, services, _ = _service_setup(monkeypatch, tmp_path)
    monkeypatch.setattr(svc, "_wait_listener", lambda cfg, want, timeout=10.0: False)
    with pytest.raises(svc.TorError, match="nothing is listening"):
        svc.start(services)
    assert runner.calls[-1] == ["/etc/rc.d/tor", "onestart"]


def test_stop_not_running_is_noop(monkeypatch, tmp_path):
    svc, runner, services, _ = _service_setup(monkeypatch, tmp_path, argv=None, listening=False)
    row = svc.stop(services)
    assert row == {"stopped": False, "was_running": False}
    assert runner.calls == []


def test_stop_service_failure_surfaces(monkeypatch, tmp_path):
    svc, runner, services, _ = _service_setup(
        monkeypatch, tmp_path, listening=True, argv=("/etc/rc.d/tor", "onestop")
    )
    runner.failures[("/etc/rc.d/tor", "onestop")] = (1, "provider busy\n")
    with pytest.raises(svc.TorError, match=r"stopping tor failed: provider busy"):
        svc.stop(services)


def test_stop_still_listening_after_stop_raises(monkeypatch, tmp_path):
    svc, runner, services, _ = _service_setup(
        monkeypatch, tmp_path, listening=True, argv=("/etc/rc.d/tor", "onestop")
    )
    monkeypatch.setattr(svc, "_wait_listener", lambda cfg, want, timeout=10.0: False)
    with pytest.raises(svc.TorError, match="still listening"):
        svc.stop(services)


def test_service_argv_rcd_preferred(monkeypatch, tmp_path):
    svc, _, _ = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr("os.path.isfile", lambda p: p == "/etc/rc.d/tor")
    monkeypatch.setattr("os.access", lambda p, mode: True)
    assert svc.service_argv("start") == ["/etc/rc.d/tor", "onestart"]
    assert svc.service_argv("stop") == ["/etc/rc.d/tor", "onestop"]
    assert svc.service_argv("status") == ["/etc/rc.d/tor", "onestatus"]


def test_service_argv_service8_then_systemd_then_none(monkeypatch, tmp_path):
    svc, _, _ = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr("os.path.isfile", lambda p: False)
    which_map = {"service": "/usr/sbin/service", "systemctl": "/usr/bin/systemctl"}
    monkeypatch.setattr(svc, "which", lambda b: which_map.get(b))
    assert svc.service_argv("start") == ["/usr/sbin/service", "tor", "onestart"]
    assert svc.service_argv("stop") == ["/usr/sbin/service", "tor", "onestop"]
    which_map["service"] = None
    assert svc.service_argv("start") == ["/usr/bin/systemctl", "start", "tor"]
    assert svc.service_argv("stop") == ["/usr/bin/systemctl", "stop", "tor"]
    assert svc.service_argv("status") == ["/usr/bin/systemctl", "is-active", "tor"]
    which_map["systemctl"] = None
    assert svc.service_argv("start") is None


# ── control port: cookie, auth failure, GETINFO errors, parsing ─────────────


def test_cookie_hex_from_config_dir_and_empty_skipped(monkeypatch, tmp_path):
    svc, _, services = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(svc, "_COOKIE_CANDIDATES", ())
    confdir = _confdir(services)
    cfg = svc.read_config(services)
    cookie_file = confdir / "control_auth_cookie"
    cookie_file.write_bytes(b"")
    assert svc._cookie_hex(cfg) is None
    cookie_file.write_bytes(b"\xde\xad\xbe\xef")
    assert svc._cookie_hex(cfg) == "deadbeef"


def test_control_auth_failure_shaping(monkeypatch, tmp_path):
    svc, _, services = _setup(monkeypatch, tmp_path)
    (_confdir(services) / "control_auth_cookie").write_bytes(b"\x01\x02")
    fake = FakeSock(["515 Authentication failed"])
    monkeypatch.setattr(svc, "_open_control", lambda cfg: fake)
    cfg = svc.read_config(services)
    with pytest.raises(svc.TorError, match=r"control AUTHENTICATE rejected: 515"):
        svc._control_roundtrip(cfg, ["version"])
    # control_info swallows the failure and reports "unavailable", not a crash
    assert svc.control_info(cfg) is None


def test_control_missing_cookie_shaping(monkeypatch, tmp_path):
    svc, _, services = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(svc, "_COOKIE_CANDIDATES", ())
    monkeypatch.setattr(svc, "_open_control", lambda cfg: (_ for _ in ()).throw(AssertionError("must not connect")))
    cfg = svc.read_config(services)
    with pytest.raises(svc.TorError, match="control cookie not found"):
        svc._control_roundtrip(cfg, ["version"])
    assert svc.control_info(cfg) is None


def test_control_getinfo_error_and_closed_connection(monkeypatch, tmp_path):
    svc, _, services = _setup(monkeypatch, tmp_path)
    (_confdir(services) / "control_auth_cookie").write_bytes(b"\x01")
    cfg = svc.read_config(services)
    fake = FakeSock(["250 OK", "552 GETINFO status/bootstrap-phase failed"])
    monkeypatch.setattr(svc, "_open_control", lambda cfg: fake)
    with pytest.raises(svc.TorError, match="control GETINFO status/bootstrap-phase failed: 552"):
        svc._control_roundtrip(cfg, ["status/bootstrap-phase"])

    closed = FakeSock(["250 OK"])  # EOF right after AUTHENTICATE
    monkeypatch.setattr(svc, "_open_control", lambda cfg: closed)
    with pytest.raises(svc.TorError, match="control connection closed early"):
        svc._control_roundtrip(cfg, ["version"])


@pytest.mark.parametrize(
    "value,expected",
    [
        ("NOTICE BOOTSTRAP PROGRESS=0 TAG=starting", 0),
        ("NOTICE BOOTSTRAP PROGRESS=47 TAG=conn_done", 47),
        ("NOTICE BOOTSTRAP PROGRESS=100 TAG=done", 100),
        ("", None),
        ("BOOTSTRAP (no progress yet)", None),
        (None, None),
    ],
)
def test_parse_bootstrap_variants(value, expected):
    svc = _sub("tor_service")
    assert svc._parse_bootstrap(value) == expected


def test_control_info_multiline_version_reply(monkeypatch, tmp_path):
    svc, _, services = _setup(monkeypatch, tmp_path)
    (_confdir(services) / "control_auth_cookie").write_bytes(b"\x0a\x0b")
    lines = [
        "250 OK",
        "250-status/bootstrap-phase=NOTICE BOOTSTRAP PROGRESS=35 TAG=conn_done SUMMARY=\"Connecting\"",
        "250 OK",
        "250-version",          # key-only continuation line
        "250 0.4.8.10",         # value arrives on the final "250 " line
    ]
    fake = FakeSock(lines)
    monkeypatch.setattr(svc, "_open_control", lambda cfg: fake)
    info = svc.control_info(svc.read_config(services))
    assert info is not None
    assert info["bootstrap_progress"] == 35
    assert info["version"] == "0.4.8.10"
    assert any("AUTHENTICATE 0a0b" in w for w in fake.stream.written)
    assert any("GETINFO status/bootstrap-phase" in w for w in fake.stream.written)


def test_control_info_unreachable_and_disabled(monkeypatch, tmp_path):
    svc, _, services = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(svc, "_COOKIE_CANDIDATES", ())
    cfg = svc.read_config(services)
    # no cookie anywhere -> roundtrip raises -> control_info is None, never raises
    assert svc.control_info(cfg) is None
    # control port disabled -> None without touching the network
    disabled = svc.TorConfig(control_port=0)
    assert svc.control_info(disabled) is None


def test_wait_bootstrap_ready_and_timeout_zero(monkeypatch, tmp_path):
    svc, _, services = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(
        svc, "control_info",
        lambda cfg: {"bootstrap_progress": 100, "bootstrap_phase": "done", "version": "0.4.9.18"},
    )
    row = svc.wait_bootstrap(services, timeout=0)
    assert row == {"ready": True, "progress": 100, "phase": "done"}

    monkeypatch.setattr(
        svc, "control_info",
        lambda cfg: {"bootstrap_progress": 65, "bootstrap_phase": "conn_done", "version": ""},
    )
    row = svc.wait_bootstrap(services, timeout=0)
    assert row == {"ready": False, "progress": 65, "phase": "conn_done"}


def test_wait_bootstrap_control_disabled(monkeypatch, tmp_path):
    svc, _, services = _setup(monkeypatch, tmp_path, control_port=0)
    row = svc.wait_bootstrap(services, timeout=0)
    assert row == {"ready": False, "progress": None, "phase": ""}


# ── config-dir resolution, version, status ──────────────────────────────────


def test_config_dir_explicit_wins_and_trailing_slash(monkeypatch, tmp_path):
    svc, _, _ = _setup(monkeypatch, tmp_path)
    assert svc.config_dir(svc.TorConfig(config_dir="/some/where/")) == "/some/where"
    assert svc.config_dir(svc.TorConfig(config_dir="/")) == "/"
    assert svc.torrc_path(svc.TorConfig(config_dir="/some/where/")) == Path("/some/where/torrc")
    assert svc.fragment_path(svc.TorConfig(config_dir="/some/where")) == Path("/some/where/eva-tor.conf")


def test_config_dir_auto_detection(monkeypatch, tmp_path):
    svc, _, _ = _setup(monkeypatch, tmp_path)
    cfg = svc.TorConfig(config_dir="")
    monkeypatch.setattr("os.path.isfile", lambda p: p == "/usr/local/etc/tor/torrc")
    assert svc.config_dir(cfg) == "/usr/local/etc/tor"
    monkeypatch.setattr("os.path.isfile", lambda p: False)
    monkeypatch.setattr("os.path.isdir", lambda p: p == "/etc/tor")
    assert svc.config_dir(cfg) == "/etc/tor"
    monkeypatch.setattr("os.path.isdir", lambda p: False)
    assert svc.config_dir(cfg) == "/usr/local/etc/tor"  # documented default


def test_tor_version_first_line_only(monkeypatch, tmp_path):
    svc, runner, _ = _setup(monkeypatch, tmp_path)
    runner.version_stdout = "Tor 0.4.9.18\nsecond line ignored\n"
    assert svc.tor_version() == "Tor 0.4.9.18"
    runner.version_stdout = ""
    assert svc.tor_version() == ""


def test_status_not_installed(monkeypatch, tmp_path):
    svc, runner, services = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(svc, "tor_binary", lambda: None)
    info = svc.status(services)
    assert info["installed"] is False
    assert info["version"] == ""
    assert info["listening"] is False
    assert info["control"] is None
    assert runner.calls == []  # no --version probe when the binary is absent


# ── tools/CLI error mapping ─────────────────────────────────────────────────


def test_tools_error_mapping_returns_toolerror(monkeypatch, tmp_path):
    svc, runner, services = _setup(monkeypatch, tmp_path)
    runner.verify_rc = 1
    runner.verify_stderr = "nope\n"
    tools = _sub("tor_tools")
    # tools take the same services object the service layer uses in direct calls
    result = tools.apply_config(services, {})
    assert isinstance(result, ToolError)
    assert "verify-config rejected" in result.message
    ok = tools.status(services)
    assert isinstance(ok, dict) and ok["installed"] is True


def test_cli_apply_failure_and_bootstrap_ready(monkeypatch, tmp_path):
    svc, runner, services = _setup(monkeypatch, tmp_path)
    runner.verify_rc = 1
    runner.verify_stderr = "broken fragment\n"
    pkg = _plugin()
    host = TestHost(pkg.plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        failed = host.run_command("tor apply")
        assert failed.status == 1
        assert "✗" in failed.text and "verify-config rejected" in failed.text
        # rejected apply must not have installed a fragment
        assert not (_confdir(services) / "eva-tor.conf").exists()

        runner.verify_rc = 0
        monkeypatch.setattr(
            svc, "control_info",
            lambda cfg: {"bootstrap_progress": 100, "bootstrap_phase": "done", "version": "0.4.9.18"},
        )
        ready = host.run_command("tor bootstrap", {"timeout": 5})
        assert ready.status == 0 and "ready" in ready.text


def test_cli_status_json_shape(monkeypatch, tmp_path):
    svc, runner, services = _setup(monkeypatch, tmp_path, exit_country="nl",
                                   bridges=["obfs4 192.0.2.1:443 FP cert=x iat-mode=0"])
    monkeypatch.setattr(svc, "socks_listening", lambda cfg: False)
    pkg = _plugin()
    host = TestHost(pkg.plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        result = host.run_command("tor status", {"json": True})
        assert result.status == 0
        payload = json.loads(result.text)
        assert payload["socks_port"] == 19050
        assert payload["exit_country"] == "NL"
        assert payload["bridges"] == 1
        assert payload["fragment"].endswith("eva-tor.conf")
        assert payload["fragment_exists"] is False
