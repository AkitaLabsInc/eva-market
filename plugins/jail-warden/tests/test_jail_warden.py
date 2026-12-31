"""Offline tests for Jail Warden against the in-memory FreeBSD simulator."""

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
PLUGIN_ID = "jail-warden"

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from fake_freebsd import FakeFreeBSD  # noqa: E402


def _plugin():
    name = "eva_jail_warden_plugin"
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
    return importlib.import_module(f"eva_jail_warden_plugin.{name}")


def _setup(monkeypatch, tmp_path, **overrides):
    fake = FakeFreeBSD(tmp_path / "zfs")
    jc_mod = _sub("jail_core")
    fake.install(monkeypatch, jc_mod)
    fake.conf_jails = {"web": {"path": "/jails/web"}, "db": {"path": "/jails/db"}}
    fake.datasets["zroot/jails/web"] = {
        "mountpoint": "/jails/web", "mounted": True, "used": "512M", "avail": "3.5G",
    }
    settings = {"jail_conf": "/etc/jail.conf", "jail_conf_d": "/etc/jail.conf.d", "snapshot_before_stop": False}
    settings.update(overrides)
    services = FakeServices(settings=settings, profile_home=tmp_path)
    svc_mod = _sub("jail_warden_service")
    return fake, services, svc_mod, jc_mod


# ── jail.conf parsing (jail_core) ───────────────────────────────────────────


def test_parse_jail_conf_defaults_wildcards_and_expansion(tmp_path, monkeypatch):
    fake = FakeFreeBSD(tmp_path / "zfs")
    jc_mod = _sub("jail_core")
    fake.install(monkeypatch, jc_mod)
    text = """
# comment
$parentdir = "/var/jail";
path = "$parentdir/$name";
exec.clean;
mount.devfs;

webserver {
    host.hostname = "web.example";
    ip4.addr = 10.0.0.5, 10.0.0.6;
    exec.start = "/bin/sh /etc/rc";
}

* {
    exec.start = "/bin/sh /etc/rc";
    exec.stop = "/bin/sh /etc/rc.shutdown";
}

db {
    path = "/jails/db";
}

worker.* {
    meta = "role=worker";
}
"""
    conf = jc_mod.parse_jail_conf(text)
    assert conf.names() == ["db", "webserver"]
    web = conf.params_for("webserver")
    assert web["path"] == "/var/jail/webserver"
    assert web["host.hostname"] == "web.example"
    assert web["ip4.addr"] == "10.0.0.5, 10.0.0.6"
    assert "exec.clean" in web and "mount.devfs" in web
    assert web["exec.stop"] == "/bin/sh /etc/rc.shutdown"
    db = conf.params_for("db")
    assert db["path"] == "/jails/db"
    worker = conf.params_for("worker.alpha")
    assert worker.get("meta") == "role=worker"
    # defaults never turn into fake jails
    assert "*" not in conf.names() and all("*" not in n for n in conf.names())


def test_load_jail_conf_reads_conf_d(tmp_path, monkeypatch):
    fake = FakeFreeBSD(tmp_path / "zfs")
    jc_mod = _sub("jail_core")
    fake.install(monkeypatch, jc_mod)
    main = tmp_path / "jail.conf"
    main.write_text('path = "/jails/$name";\n.include "/etc/jail.conf.d/*.conf";\n')
    conf_d = tmp_path / "jail.conf.d"
    conf_d.mkdir()
    (conf_d / "alpha.conf").write_text('alpha {\n  host.hostname = "alpha.lan";\n}\n')
    parsed = jc_mod.load_jail_conf(str(main), str(conf_d))
    assert parsed.names() == ["alpha"]
    params = parsed.params_for("alpha")
    assert params["path"] == "/jails/alpha" and params["host.hostname"] == "alpha.lan"


# ── listing / status ────────────────────────────────────────────────────────


def test_list_merges_running_and_configured(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    # make jail.conf list them: write real files for the service to read
    conf = tmp_path / "jail.conf"
    conf.write_text('web {\n path = "/jails/web";\n}\ndb {\n path = "/jails/db";\n}\n')
    services.settings.set("jail_conf", str(conf))
    services.settings.set("jail_conf_d", str(tmp_path / "none"))
    rows = svc_mod.list_all(services)
    by_name = {row["name"]: row for row in rows}
    assert set(by_name) == {"web", "db"}
    assert by_name["web"]["running"] is True and by_name["web"]["jid"] == "4" and by_name["web"]["configured"] is True
    assert by_name["db"]["running"] is False and by_name["db"]["path"] == "/jails/db"


def test_status_adds_dataset_usage(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    row = svc_mod.status(services, "web")
    assert row["running"] is True
    assert row["dataset"] == "zroot/jails/web"
    assert row["used"] == "512M"
    with pytest.raises(svc_mod.JailError):
        svc_mod.status(services, "ghost")


# ── start / stop / restart ──────────────────────────────────────────────────


def test_start_stop_restart(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    started = svc_mod.start(services, "web")
    assert started["started"] is True and "web" in fake.jails
    again = svc_mod.start(services, "web")
    assert again["already_running"] is True
    stopped = svc_mod.stop(services, "web")
    assert stopped["stopped"] is True and "web" not in fake.jails
    nothing = svc_mod.stop(services, "web")
    assert nothing["was_running"] is False
    restarted = svc_mod.restart(services, "db")
    assert restarted["restarted"] is True and "db" in fake.jails


def test_start_falls_back_to_jail_c_when_service_fails(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    original = fake._cmd_service
    fake._cmd_service = lambda argv: subprocess.CompletedProcess(argv, 1, "", "service: trouble\n")
    try:
        row = svc_mod.start(services, "web")
    finally:
        fake._cmd_service = original
    assert row["started"] is True and "web" in fake.jails
    assert any(call[:3] == ["jail", "-c", "web"] for call in fake.calls)


def test_stop_snapshot_before_stop(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path, snapshot_before_stop=True)
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    row = svc_mod.stop(services, "web")
    assert row["stopped"] is True
    assert row["snapshot"].startswith("zroot/jails/web@rewind-")
    assert any(s["snapshot"].startswith("rewind-") for s in fake.snapshots)


def test_exec_in_running_and_missing_jail(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    fake.jexec_reply = lambda command: (0, "hello\n", "")
    row = svc_mod.exec_in(services, "web", "echo hello")
    assert row["exit_code"] == 0 and row["stdout"] == "hello\n"
    with pytest.raises(svc_mod.JailError):
        svc_mod.exec_in(services, "db", "true")
    fake.jexec_reply = lambda command: (124, "", "[timed out]")
    timed = svc_mod.exec_in(services, "web", "sleep 999", timeout=5)
    assert timed["timed_out"] is True and timed["exit_code"] == 124


def test_doctor_reports_checks(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    report = svc_mod.doctor(services)
    assert report["ok"] is True
    names = [c["name"] for c in report["checks"]]
    assert "FreeBSD host" in names and any("jail config parsed" in n for n in names)


# ── CLI + tools ─────────────────────────────────────────────────────────────


def test_cli_and_tools(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    fake.jexec_reply = lambda command: (0, "webjail\n", "")
    pkg = _plugin()
    host = TestHost(pkg.plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        listed = host.run_command("jail-warden list")
        assert listed.status == 0 and "web" in listed.text and "running" in listed.text
        st = host.run_command("jail-warden status", {"jail": "web"})
        assert st.status == 0 and "zroot/jails/web" in st.text
        ran = host.run_command("jail-warden exec", {"jail": "web", "cmd": "uname"})
        assert ran.status == 0 and "webjail" in ran.text
        started = host.run_command("jail-warden start", {"jail": "db"})
        assert started.status == 0 and "db" in fake.jails
        stopped = host.run_command("jail-warden stop", {"jail": "db"})
        assert stopped.status == 0 and "db" not in fake.jails
        docs = host.run_command("jail-warden doctor", {"json": True})
        assert json.loads(docs.text)["ok"] is True
        tool_list = host.call_tool("jail_list", {})
        assert any(r["name"] == "web" for r in tool_list["jails"])
        out = host.call_tool("jail_exec", {"jail": "web", "command": "uname"})
        assert out["exit_code"] == 0 and out["stdout"] == "webjail\n"


# ── Adamantium: desktopctl + onestart / onestop ─────────────────────────────


def test_start_prefers_desktopctl_when_jail_conf_d_entry_exists(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    conf_d = tmp_path / "jail.conf.d"
    conf_d.mkdir()
    (conf_d / "web.conf").write_text('web {\n  path = "/jails/web";\n}\n')
    services.settings.set("jail_conf_d", str(conf_d))
    row = svc_mod.start(services, "web")
    assert row["started"] is True and row["method"] == "desktopctl"
    assert "web" in fake.jails
    assert ["desktopctl", "jail", "start", "web"] in fake.calls
    # stop goes through desktopctl with the jail's jid
    jid = fake.jails["web"]["jid"]
    stopped = svc_mod.stop(services, "web")
    assert stopped["method"] == "desktopctl" and "web" not in fake.jails
    assert ["desktopctl", "jail", "stop", "web", jid] in fake.calls


def test_start_uses_onestart_when_service_start_is_disabled(monkeypatch, tmp_path):
    """Adamantium's rc.conf leaves jail_enable NO; `service jail start` refuses, onestart works."""
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    original = fake._cmd_service

    def refusing_start(argv):
        if len(argv) >= 3 and argv[2] == "start":
            return subprocess.CompletedProcess(
                argv, 1, "",
                "Cannot 'start' jail. Set jail_enable to YES in /etc/rc.conf or use 'onestart' instead of 'start'.\n",
            )
        return original(argv)

    fake._cmd_service = refusing_start
    try:
        row = svc_mod.start(services, "web")
    finally:
        fake._cmd_service = original
    assert row["method"] == "onestart" and "web" in fake.jails
    assert ["service", "jail", "onestart", "web"] in fake.calls
