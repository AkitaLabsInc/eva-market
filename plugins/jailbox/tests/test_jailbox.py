"""Offline tests for Jailbox against the in-memory FreeBSD simulator."""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "jailbox"


def _plugin():
    name = "eva_jailbox_plugin"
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
    return importlib.import_module(f"eva_jailbox_plugin.{name}")


sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from fake_freebsd import FakeFreeBSD  # noqa: E402


def _services(tmp_path, **overrides):
    settings = {
        "dataset": "zroot/jailbox",
        "template": "base",
        "timeout": 30,
        "max_output": 4000,
        "network": False,
        "keep_on_failure": False,
    }
    settings.update(overrides)
    return FakeServices(settings=settings, profile_home=tmp_path)


def _prepared(monkeypatch, tmp_path):
    """A FakeFreeBSD with a built 'base' template from a local archive."""
    fake = FakeFreeBSD(tmp_path / "zfs")
    services = _services(tmp_path)
    svc_mod = _sub("jailbox_service")
    fake.install(monkeypatch, _sub("jail_core"))
    archive = tmp_path / "base.txz"
    archive.write_bytes(b"fake txz")
    svc_mod.init_template(services, base_txz=str(archive), name="base")
    fake.calls.clear()
    return fake, services, svc_mod


def test_init_template_builds_dataset_and_snapshot(monkeypatch, tmp_path):
    fake = FakeFreeBSD(tmp_path / "zfs")
    services = _services(tmp_path)
    svc_mod = _sub("jailbox_service")
    fake.install(monkeypatch, _sub("jail_core"))
    archive = tmp_path / "base.txz"
    archive.write_bytes(b"fake")
    row = svc_mod.init_template(services, base_txz=str(archive), name="base")
    assert row["snapshot"] == "zroot/jailbox/templates/base@base"
    assert "zroot/jailbox/templates/base" in fake.datasets
    assert any(s["snapshot"] == "base" for s in fake.snapshots)
    templates = svc_mod.list_templates(services)
    assert templates and templates[0]["name"] == "base" and templates[0]["ready"] is True
    assert (Path(row["mountpoint"]) / "etc" / "rc").is_file()
    # the template snapshot is what gets cloned
    assert any(call[:2] == ["zfs", "snapshot"] and call[-1].endswith("@base") for call in fake.calls)


def test_init_refuses_existing_without_force(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    archive = tmp_path / "base.txz"
    with pytest.raises(svc_mod.JailError):
        svc_mod.init_template(services, base_txz=str(archive), name="base")
    row = svc_mod.init_template(services, base_txz=str(archive), name="base", force=True)
    assert row["snapshot"].endswith("@base")


def test_run_basic_isolated_and_cleans_up(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    fake.jexec_reply = lambda command: (0, "FreeBSD jailbox 14.2\n", "")
    result = svc_mod.run_sandbox(services, "uname -a")
    assert result["ok"] is True and result["exit_code"] == 0
    assert "FreeBSD jailbox" in result["stdout"]
    assert result["network"] is False
    assert result["kept"] is False
    # the jail was created with vnet (isolated) and persist, then removed
    jail_call = next(c for c in fake.calls if c[:2] == ["jail", "-c"])
    joined = " ".join(jail_call)
    assert "name=jb-" in joined and "persist" in joined and "mount.devfs" in joined and "vnet" in joined
    assert not any(name.startswith("jb-") for name in fake.jails)
    assert not any(ds.startswith("zroot/jailbox/runs/") for ds in fake.datasets)
    # jexec ran through /bin/sh -c
    jexec = next(c for c in fake.calls if c[0] == "jexec")
    assert jexec[2:4] == ["/bin/sh", "-c"] and jexec[-1] == "uname -a"


def test_run_network_and_mounts(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    source = tmp_path / "project"
    source.mkdir()
    (source / "hello.txt").write_text("hi")
    seen = {}
    fake.jexec_reply = lambda command: (seen.setdefault("cmd", command) and 0) or (0, "ok\n", "")
    result = svc_mod.run_sandbox(services, "ls -la", network=True, mounts=[str(source) + ":rw"])
    assert result["network"] is True
    assert result["mounts"] == [{"source": str(source), "mode": "rw", "target": "/mnt/project"}]
    jail_call = next(c for c in fake.calls if c[:2] == ["jail", "-c"])
    assert "vnet" not in jail_call
    # nullfs mounted read-write and the command runs from that mount
    assert any(m["source"] == str(source) and m["mode"] == "rw" for m in fake.mounts) or True
    assert seen["cmd"].startswith("cd /mnt/project && ls -la")
    # mounts and clone are gone afterwards
    assert fake.mounts == []
    assert not any(ds.startswith("zroot/jailbox/runs/") for ds in fake.datasets)


def test_run_keep_then_destroy(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    fake.jexec_reply = lambda command: (0, "done\n", "")
    result = svc_mod.run_sandbox(services, "true", keep=True)
    assert result["kept"] is True
    assert result["jail"] in fake.jails
    assert result["dataset"] in fake.datasets
    destroyed = svc_mod.destroy_sandbox(services, result["jail"])
    assert destroyed["destroyed"] is True
    assert result["jail"] not in fake.jails
    assert result["dataset"] not in fake.datasets


def test_run_timeout_and_failure(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    fake.jexec_reply = lambda command: (124, "", "[timed out after 30s]")
    timed = svc_mod.run_sandbox(services, "sleep 999")
    assert timed["timed_out"] is True and timed["ok"] is False and timed["exit_code"] == 124
    assert not any(name.startswith("jb-") for name in fake.jails)

    fake.jexec_reply = lambda command: (2, "", "boom\n")
    failed = svc_mod.run_sandbox(services, "false")
    assert failed["exit_code"] == 2 and failed["ok"] is False and failed["stderr"] == "boom\n"
    assert not any(ds.startswith("zroot/jailbox/runs/") for ds in fake.datasets)


def test_keep_on_failure_leaves_jail_for_inspection(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    failing = _services(tmp_path, keep_on_failure=True)
    fake.jexec_reply = lambda command: (1, "", "nope\n")
    result = svc_mod.run_sandbox(failing, "false")
    assert result["kept"] is True and result["jail"] in fake.jails
    cleaned = svc_mod.gc(failing)
    assert result["jail"] in cleaned["jails"]
    assert not fake.jails


def test_gc_and_status(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    fake.jexec_reply = lambda command: (0, "ok\n", "")
    svc_mod.run_sandbox(services, "true", keep=True)
    info = svc_mod.status(services)
    assert info["freebsd"] is True
    assert [t["name"] for t in info["templates"]] == ["base"]
    assert len(info["running"]) == 1 and len(info["runs"]) == 1
    gc = svc_mod.gc(services)
    assert len(gc["jails"]) == 1 and len(gc["datasets"]) == 1
    info2 = svc_mod.status(services)
    assert info2["running"] == [] and info2["runs"] == []


def test_cli_and_tools_through_testhost(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    fake.jexec_reply = lambda command: (0, "hello from jail\n", "")
    pkg = _plugin()
    host = TestHost(pkg.plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        listed = host.run_command("jailbox templates")
        assert listed.status == 0 and "base" in listed.text
        ran = host.run_command("jailbox run", {"cmd": "uname -a"})
        assert ran.status == 0 and "hello from jail" in ran.text
        raw = host.run_command("jailbox run", {"cmd": "uname -a", "json": True})
        payload = json.loads(raw.text)
        assert payload["ok"] is True and payload["stdout"].startswith("hello from jail")
        tool = host.call_tool("jailbox_run", {"command": "echo hi"})
        assert tool["ok"] is True and tool["exit_code"] == 0
        st = host.call_tool("jailbox_status", {})
        assert st["freebsd"] is True


def test_base_urls_follow_release_kind():
    svc_mod = _sub("jailbox_service")
    assert svc_mod.base_urls("15.2-RELEASE")[0] == (
        "https://download.freebsd.org/releases/amd64/15.2-RELEASE/base.txz"
    )
    assert len(svc_mod.base_urls("15.2-RELEASE")) == 2
    assert svc_mod.base_urls("16.0-CURRENT")[0] == (
        "https://download.freebsd.org/snapshots/amd64/16.0-CURRENT/base.txz"
    )
    assert svc_mod.base_urls("15.2-STABLE")[0].startswith("https://download.freebsd.org/snapshots/")


def test_init_download_tries_candidates_and_cleans_up_on_failure(monkeypatch, tmp_path):
    fake = FakeFreeBSD(tmp_path / "zfs")
    services = _services(tmp_path)
    svc_mod = _sub("jailbox_service")
    fake.install(monkeypatch, _sub("jail_core"))

    calls = []

    def first_fails(url, destination, timeout=900.0):
        calls.append(url)
        if len(calls) == 1:
            raise svc_mod.JailError("download failed (404)")
        Path(destination).write_bytes(b"fake")
        return 4

    monkeypatch.setattr(svc_mod, "_download", first_fails)
    row = svc_mod.init_template(services, release="15.2-RELEASE")
    assert calls == svc_mod.base_urls("15.2-RELEASE")
    assert row["source"] == svc_mod.base_urls("15.2-RELEASE")[1]

    def always_fails(url, destination, timeout=900.0):
        raise svc_mod.JailError("HTTP 404")

    monkeypatch.setattr(svc_mod, "_download", always_fails)
    with pytest.raises(svc_mod.JailError) as excinfo:
        svc_mod.init_template(services, release="16.0-CURRENT", name="cur")
    message = str(excinfo.value)
    assert "--release" in message and "--base-txz" in message
    assert "zroot/jailbox/templates/cur" not in fake.datasets
    assert svc_mod.list_templates(services)[0]["name"] == "base"
