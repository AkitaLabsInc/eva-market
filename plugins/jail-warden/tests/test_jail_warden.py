"""Offline tests for Jail Warden against the in-memory FreeBSD simulator."""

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


# ── jls parsing variants (jail_core.parse_jls) ──────────────────────────────


def test_parse_jls_address_and_dash_variants():
    jc_mod = _sub("jail_core")
    assert jc_mod.parse_jls("") == []
    assert jc_mod.parse_jls("\n\n  \n") == []
    out = (
        "name=web jid=4 host.hostname=web.example path=/jails/web "
        "ip4.addr=10.0.0.5,10.0.0.6 ip6.addr=fd00::1,fd00::2\n"
        "name=db jid=5 host.hostname=- path=/jails/db ip4.addr=- ip6.addr=-\n"
    )
    jails = jc_mod.parse_jls(out)
    assert [j.name for j in jails] == ["web", "db"]
    assert jails[0].ip4 == ["10.0.0.5", "10.0.0.6"]
    assert jails[0].ip6 == ["fd00::1", "fd00::2"]
    assert jails[1].ip4 == [] and jails[1].ip6 == []
    assert jails[1].hostname == "-"


def test_parse_jls_quoting_jid_only_junk_and_equals_in_value():
    jc_mod = _sub("jail_core")
    out = (
        "garbage line without tokens\n"
        'name=web jid=4 host.hostname=web=1 path="/jails/my jail" ip4.addr=- ip6.addr=-\n'
        "name=- jid=7 host.hostname=x path=/jails/x ip4.addr=- ip6.addr=-\n"
        "ip4.addr=10.0.0.9\n"
    )
    jails = jc_mod.parse_jls(out)
    assert len(jails) == 2
    assert jails[0].path == "/jails/my jail"
    assert jails[0].hostname == "web=1"
    assert jails[1].name == "" and jails[1].jid == "7" and jails[1].label == "7"


# ── name validation ─────────────────────────────────────────────────────────


def test_valid_jail_name_edges():
    jc_mod = _sub("jail_core")
    assert jc_mod.valid_jail_name("web-1.example_2") == "web-1.example_2"
    assert jc_mod.valid_jail_name("a" * 64) == "a" * 64
    for bad in ("", "  ", "bad name", "-evil", "a/b", "bad;rm -rf", "a" * 65, "x$(id)"):
        with pytest.raises(jc_mod.JailError, match="invalid jail name"):
            jc_mod.valid_jail_name(bad)


def test_start_stop_exec_reject_bad_names_before_any_command(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    for bad in ("bad name", "-evil", "a/b"):
        with pytest.raises(svc_mod.JailError, match="invalid jail name"):
            svc_mod.start(services, bad)
        with pytest.raises(svc_mod.JailError, match="invalid jail name"):
            svc_mod.stop(services, bad)
        with pytest.raises(svc_mod.JailError, match="invalid jail name"):
            svc_mod.exec_in(services, bad, "true")
    assert fake.calls == []


# ── jail.conf parsing extras ────────────────────────────────────────────────


def test_parse_jail_conf_one_line_brace_expansion_and_quoted_semicolon():
    jc_mod = _sub("jail_core")
    conf = jc_mod.parse_jail_conf(
        'web { path = "/jails/${name}"; exec.start = "/bin/sh /etc/rc; echo hi"; } '
        'db { path = "/jails/db"; }\n'
    )
    assert conf.names() == ["db", "web"]
    web = conf.params_for("web")
    assert web["path"] == "/jails/web"
    assert web["exec.start"] == "/bin/sh /etc/rc; echo hi"


def test_load_jail_conf_merges_conf_d_over_main(tmp_path, monkeypatch):
    fake = FakeFreeBSD(tmp_path / "zfs")
    jc_mod = _sub("jail_core")
    fake.install(monkeypatch, jc_mod)
    main = tmp_path / "jail.conf"
    main.write_text('path = "/main/$name";\nweb {\n  host.hostname = "main.example";\n}\n')
    conf_d = tmp_path / "jail.conf.d"
    conf_d.mkdir()
    (conf_d / "web.conf").write_text('web {\n  host.hostname = "confd.example";\n}\n')
    (conf_d / "db.conf").write_text('db {\n  path = "/jails/db";\n}\n')
    parsed = jc_mod.load_jail_conf(str(main), str(conf_d))
    assert parsed.names() == ["db", "web"]
    web = parsed.params_for("web")
    assert web["path"] == "/main/web"  # main default fills, conf.d only overrides its own key
    assert web["host.hostname"] == "confd.example"  # later file wins per-key
    assert parsed.params_for("db")["path"] == "/jails/db"


def test_load_jail_conf_missing_files_is_empty(tmp_path, monkeypatch):
    fake = FakeFreeBSD(tmp_path / "zfs")
    jc_mod = _sub("jail_core")
    fake.install(monkeypatch, jc_mod)
    parsed = jc_mod.load_jail_conf(str(tmp_path / "absent.conf"), str(tmp_path / "absent.d"))
    assert parsed.names() == []
    assert jc_mod.jail_path_from_conf("web", parsed) == ""


# ── listing / status extras ─────────────────────────────────────────────────


def test_list_running_foreign_and_jid_only_jails(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    fake.jails["other"] = {"name": "other", "jid": "8", "hostname": "other", "path": "/jails/other"}
    fake.jls_output = (
        "name=other jid=8 host.hostname=other path=/jails/other ip4.addr=- ip6.addr=-\n"
        "name=- jid=7 host.hostname=x path=/jails/x ip4.addr=10.0.0.7 ip6.addr=-\n"
    )
    rows = svc_mod.list_all(services)
    by_name = {r["name"]: r for r in rows}
    assert by_name["other"]["configured"] is False and by_name["other"]["running"] is True
    assert by_name["7"]["running"] is True and by_name["7"]["ip4"] == ["10.0.0.7"]


def test_list_configured_jail_addresses_from_conf(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    conf = tmp_path / "jail.conf"
    conf.write_text(
        'db {\n  path = "/jails/db";\n  host.hostname = "db.example";\n'
        '  ip4.addr = 10.0.0.5, 10.0.0.6;\n  ip6.addr = fd00::5;\n}\n'
    )
    services.settings.set("jail_conf", str(conf))
    services.settings.set("jail_conf_d", str(tmp_path / "none"))
    rows = svc_mod.list_all(services)
    db = next(r for r in rows if r["name"] == "db")
    assert db["running"] is False and db["configured"] is True
    assert db["hostname"] == "db.example"
    assert db["ip4"] == ["10.0.0.5", "10.0.0.6"] and db["ip6"] == ["fd00::5"]


def test_status_by_jid_and_stopped_configured_without_dataset(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    by_jid = svc_mod.status(services, "4")
    assert by_jid["name"] == "web" and by_jid["running"] is True
    conf = tmp_path / "jail.conf"
    conf.write_text('db {\n  path = "/jails/db";\n}\n')
    services.settings.set("jail_conf", str(conf))
    services.settings.set("jail_conf_d", str(tmp_path / "none"))
    stopped = svc_mod.status(services, "db")
    assert stopped["running"] is False
    assert stopped["dataset"] == "" and "used" not in stopped
    with pytest.raises(svc_mod.JailError, match="name a jail"):
        svc_mod.status(services, "  ")


# ── start construction / failures ───────────────────────────────────────────


def test_start_unknown_jail_lists_all_attempts(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    with pytest.raises(svc_mod.JailError) as excinfo:
        svc_mod.start(services, "ghost")
    message = str(excinfo.value)
    assert "could not start ghost" in message
    assert "service:" in message and "onestart:" in message and "jail:" in message
    assert ["service", "jail", "start", "ghost"] in fake.calls
    assert ["service", "jail", "onestart", "ghost"] in fake.calls
    assert ["jail", "-c", "ghost"] in fake.calls
    assert "ghost" not in fake.jails


def test_start_service_argv_exact_and_method(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    row = svc_mod.start(services, "web")
    assert row["method"] == "service"
    first_mutating = next(c for c in fake.calls if c[0] == "service")
    assert first_mutating == ["service", "jail", "start", "web"]


def test_start_desktopctl_failure_falls_back_to_service(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    conf_d = tmp_path / "jail.conf.d"
    conf_d.mkdir()
    (conf_d / "web.conf").write_text('web {\n  path = "/jails/web";\n}\n')
    services.settings.set("jail_conf_d", str(conf_d))
    fake._cmd_desktopctl = lambda argv: subprocess.CompletedProcess(argv, 1, "", "desktopctl: no\n")
    row = svc_mod.start(services, "web")
    assert row["method"] == "service" and "web" in fake.jails
    assert ["desktopctl", "jail", "start", "web"] in fake.calls
    assert ["service", "jail", "start", "web"] in fake.calls


# ── stop / snapshot-before-stop ─────────────────────────────────────────────


def test_snapshot_before_stop_taken_before_stop_command(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path, snapshot_before_stop=True)
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    row = svc_mod.stop(services, "web")
    assert row["snapshot"].startswith("zroot/jails/web@rewind-")
    snap_idx = next(i for i, c in enumerate(fake.calls) if c[:2] == ["zfs", "snapshot"])
    stop_idx = next(i for i, c in enumerate(fake.calls) if c[:3] == ["service", "jail", "stop"])
    assert snap_idx < stop_idx


def test_snapshot_before_stop_skipped_when_not_running_non_zfs_or_no_zfs(monkeypatch, tmp_path):
    fake, services, svc_mod, jc_mod = _setup(monkeypatch, tmp_path, snapshot_before_stop=True)
    # not running: no snapshot, no snapshot key
    idle = svc_mod.stop(services, "web")
    assert idle["was_running"] is False and "snapshot" not in idle
    assert not any(c[:2] == ["zfs", "snapshot"] for c in fake.calls)
    # running but path is not on ZFS: stop still succeeds, no snapshot
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/usr/jails/web"}
    row = svc_mod.stop(services, "web")
    assert row["stopped"] is True and "snapshot" not in row
    assert not any(c[:2] == ["zfs", "snapshot"] for c in fake.calls)
    # zfs binary missing: snapshot skipped silently
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    monkeypatch.setattr(jc_mod, "have", lambda binary: False)
    row2 = svc_mod.stop(services, "web")
    assert row2["stopped"] is True and "snapshot" not in row2


def test_stop_all_methods_fail_raises_and_jail_survives(monkeypatch, tmp_path):
    fake, services, svc_mod, jc_mod = _setup(monkeypatch, tmp_path)
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    monkeypatch.setattr(jc_mod, "wait_for_jail", lambda *a, **k: False)
    fake._cmd_service = lambda argv: subprocess.CompletedProcess(argv, 1, "", "service: stuck\n")
    original_jail = fake._cmd_jail
    def jailfail(argv):
        if argv[1:2] == ["-r"]:
            return subprocess.CompletedProcess(argv, 1, "", "jail: stuck\n")
        return original_jail(argv)
    fake._cmd_jail = jailfail
    with pytest.raises(svc_mod.JailError, match="could not stop web"):
        svc_mod.stop(services, "web")
    assert "web" in fake.jails


def test_restart_propagates_snapshot_and_stopped_restart_starts(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path, snapshot_before_stop=True)
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    row = svc_mod.restart(services, "web")
    assert row["restarted"] is True and row["was_running"] is True
    assert row["snapshot"] and row["snapshot"].startswith("zroot/jails/web@rewind-")
    assert "web" in fake.jails
    svc_mod.stop(services, "web")
    again = svc_mod.restart(services, "db")
    assert again["was_running"] is False and again["snapshot"] is None
    assert "db" in fake.jails


# ── exec ────────────────────────────────────────────────────────────────────


def test_exec_validation_empty_command(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    with pytest.raises(svc_mod.JailError, match="a command is required"):
        svc_mod.exec_in(services, "web", "  ")
    assert not any(c[0] == "jexec" for c in fake.calls)


def test_exec_argv_exact_truncation_and_nonzero(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    fake.jexec_reply = lambda command: (3, "x" * 5000, "bad\n")
    row = svc_mod.exec_in(services, "web", "echo hi; exit 3", max_output=1000)
    assert row["exit_code"] == 3 and row["stderr"] == "bad\n" and row["timed_out"] is False
    assert len(row["stdout"]) == 1000
    jexec = next(c for c in fake.calls if c[0] == "jexec")
    assert jexec == ["jexec", "web", "/bin/sh", "-c", "echo hi; exit 3"]


# ── doctor ──────────────────────────────────────────────────────────────────


def test_doctor_missing_binary_fails(monkeypatch, tmp_path):
    fake, services, svc_mod, jc_mod = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(jc_mod, "have", lambda binary: binary != "jail")
    report = svc_mod.doctor(services)
    assert report["ok"] is False
    jail_check = next(c for c in report["checks"] if c["name"] == "jail available")
    assert jail_check["ok"] is False and jail_check["optional"] is False
    # desktopctl (probe via which) still reported as an optional extra
    assert any("desktopctl" in c["name"] for c in report["checks"])


def test_doctor_jls_failure_reported(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    fake.jls_output = ""
    fake.jls_rc = 1
    fake.jls_stderr = "jls: permission denied\n"
    report = svc_mod.doctor(services)
    assert report["ok"] is False
    jls_check = next(c for c in report["checks"] if c["name"] == "jls")
    assert jls_check["ok"] is False and "permission denied" in jls_check["detail"]


# ── CLI / tool error paths ──────────────────────────────────────────────────


def test_tool_errors_are_returned_not_raised(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(monkeypatch, tmp_path)
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    host = TestHost(_plugin().plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        bad_start = host.call_tool("jail_start", {"jail": "bad name"})
        assert isinstance(bad_start, ToolError) and "invalid jail name" in bad_start.message
        missing_exec = host.call_tool("jail_exec", {"jail": "db", "command": "true"})
        assert isinstance(missing_exec, ToolError) and "not running" in missing_exec.message
        ghost = host.call_tool("jail_status", {"jail": "ghost"})
        assert isinstance(ghost, ToolError) and "no jail named" in ghost.message
        bad_stop = host.call_tool("jail_stop", {"jail": "a/b"})
        assert isinstance(bad_stop, ToolError) and "invalid jail name" in bad_stop.message


def test_cli_edges_empty_list_and_missing_jail(monkeypatch, tmp_path):
    fake, services, svc_mod, _jc = _setup(
        monkeypatch, tmp_path,
        jail_conf=str(tmp_path / "empty.conf"), jail_conf_d=str(tmp_path / "none"),
    )
    (tmp_path / "empty.conf").write_text("")
    host = TestHost(_plugin().plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        listed = host.run_command("jail-warden list")
        assert listed.status == 0 and "No jails running or configured." in listed.text
        st = host.run_command("jail-warden status", {"jail": "ghost"})
        assert st.status == 1 and "no jail named" in st.text
        ran = host.run_command("jail-warden exec", {"jail": "ghost", "cmd": "true"})
        assert ran.status == 1 and "not running" in ran.text


# ── simulator shapes ────────────────────────────────────────────────────────


def test_simulator_jls_shapes_and_unknown_command(monkeypatch, tmp_path):
    fake, services, svc_mod, jc_mod = _setup(monkeypatch, tmp_path)
    fake.jails["web"] = {
        "name": "web", "jid": "4", "hostname": "web",
        "path": "/jails/my jail", "ip4": ["10.0.0.5", "10.0.0.6"], "ip6": ["fd00::1"],
    }
    proc = fake.run(["jls", "-nq", *jc_mod.JLS_FIELDS])
    assert proc.returncode == 0
    assert "ip4.addr=10.0.0.5,10.0.0.6" in proc.stdout
    assert "ip6.addr=fd00::1" in proc.stdout
    listed = jc_mod.list_jails()
    assert listed[0].path == "/jails/my jail"
    assert listed[0].ip4 == ["10.0.0.5", "10.0.0.6"]
    with pytest.raises(AssertionError, match="unknown command"):
        fake.run(["frobnicate", "--x"])
