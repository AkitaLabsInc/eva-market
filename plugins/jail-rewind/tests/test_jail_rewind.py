"""Offline tests for Jail Time Machine against the in-memory FreeBSD simulator."""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "jail-rewind"

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from fake_freebsd import FakeFreeBSD  # noqa: E402


def _plugin():
    name = "eva_jail_rewind_plugin"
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
    return importlib.import_module(f"eva_jail_rewind_plugin.{name}")


def _setup(monkeypatch, tmp_path, **overrides):
    fake = FakeFreeBSD(tmp_path / "zfs")
    jc_mod = _sub("jail_core")
    fake.install(monkeypatch, jc_mod)
    fake.datasets["zroot/jails/web"] = {
        "mountpoint": "/jails/web", "mounted": True, "used": "512M", "avail": "3.5G",
    }
    fake.conf_jails = {"web": {"path": "/jails/web"}}
    conf = tmp_path / "jail.conf"
    conf.write_text('web {\n  path = "/jails/web";\n}\n')
    settings = {"jail_conf": str(conf), "jail_conf_d": str(tmp_path / "none"), "keep": 3}
    settings.update(overrides)
    services = FakeServices(settings=settings, profile_home=tmp_path)
    svc_mod = _sub("jail_rewind_service")
    return fake, services, svc_mod


def test_snapshot_creates_rewind_snapshot_with_note(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    row = svc_mod.snapshot(services, "web", "before upgrade")
    assert row["dataset"] == "zroot/jails/web"
    assert row["snapshot"].startswith("rewind-")
    assert row["name"] == "zroot/jails/web@" + row["snapshot"]
    listed = svc_mod.snapshots(services, "web")
    assert len(listed) == 1
    assert listed[0]["ours"] is True and listed[0]["note"] == "before upgrade"
    second = svc_mod.snapshot(services, "web")
    assert second["snapshot"] != row["snapshot"]
    assert len(svc_mod.snapshots(services, "web")) == 2


def test_restore_rolls_back_running_jail_and_restarts(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    first = svc_mod.snapshot(services, "web")
    # a snapshot that must be destroyed by the rollback
    fake.snapshots.append(
        {"dataset": "zroot/jails/web", "snapshot": "later", "creation": "Thu Dec 31 20:00:00 2026", "used": "0B"}
    )
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    row = svc_mod.restore(services, "web", first["snapshot"])
    assert row["rolled_back"] is True and row["was_running"] is True and row["restarted"] is True
    names = [s["snapshot"] for s in fake.snapshots if s["dataset"] == "zroot/jails/web"]
    assert names == [first["snapshot"]]
    assert "web" in fake.jails
    rollback_call = next(c for c in fake.calls if c[:2] == ["zfs", "rollback"])
    assert rollback_call[-1] == f"zroot/jails/web@{first['snapshot']}"


def test_restore_stopped_jail_does_not_start_it(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    first = svc_mod.snapshot(services, "web")
    row = svc_mod.restore(services, "web", first["name"])  # full dataset@snapshot also accepted
    assert row["rolled_back"] is True and row["was_running"] is False and row["restarted"] is False
    assert "web" not in fake.jails


def test_restore_rejects_unknown_or_ambiguous_snapshot(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    svc_mod.snapshot(services, "web")
    with pytest.raises(svc_mod.JailError):
        svc_mod.restore(services, "web", "rewind-doesnotexist")
    for name in ("rewind-20260101-000000", "rewind-20260101-000001"):
        fake.snapshots.append(
            {"dataset": "zroot/jails/web", "snapshot": name, "creation": "x", "used": "0B"}
        )
    with pytest.raises(svc_mod.JailError):
        svc_mod.restore(services, "web", "rewind-20260101")
    # a unique prefix is fine
    row = svc_mod.restore(services, "web", "rewind-20260101-000001")
    assert row["snapshot"] == "rewind-20260101-000001"


def test_prune_keeps_newest_rewind_snapshots(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path, keep=2)
    for i in range(5):
        fake.snapshots.append(
            {"dataset": "zroot/jails/web", "snapshot": f"rewind-2026010{i}-000000", "creation": f"c{i}", "used": "0B"}
        )
    # a manual snapshot that prune must never touch
    fake.snapshots.append({"dataset": "zroot/jails/web", "snapshot": "manual-keep", "creation": "c9", "used": "0B"})
    row = svc_mod.prune(services, "web")
    assert row["removed"] == ["rewind-20260100-000000", "rewind-20260101-000000", "rewind-20260102-000000"]
    assert row["kept"] == ["rewind-20260103-000000", "rewind-20260104-000000"]
    remaining = [s["snapshot"] for s in fake.snapshots if s["dataset"] == "zroot/jails/web"]
    assert "manual-keep" in remaining


def test_dataset_resolution_errors(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    with pytest.raises(svc_mod.JailError):
        svc_mod.snapshots(services, "ghost")
    # configured path outside ZFS
    conf = tmp_path / "jail.conf"
    conf.write_text('other {\n  path = "/usr/jails/other";\n}\n')
    with pytest.raises(svc_mod.JailError):
        svc_mod.snapshot(services, "other")


def test_cli_and_tools(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    pkg = _plugin()
    host = TestHost(pkg.plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        snap = host.run_command("jail-rewind snapshot", {"jail": "web", "note": "checkpoint"})
        assert snap.status == 0 and "rewind-" in snap.text
        listed = host.run_command("jail-rewind snapshots", {"jail": "web", "json": True})
        payload = json.loads(listed.text)
        assert payload and payload[0]["note"] == "checkpoint"
        no_yes = host.run_command("jail-rewind restore", {"jail": "web", "snapshot": payload[0]["snapshot"]})
        assert no_yes.status == 1 and "--yes" in no_yes.text
        yes = host.run_command(
            "jail-rewind restore", {"jail": "web", "snapshot": payload[0]["snapshot"], "yes": True}
        )
        assert yes.status == 0 and "Rolled" in yes.text
        via_tool = host.call_tool("jail_snapshot", {"jail": "web"})
        assert via_tool["created"] is True
        snaps_tool = host.call_tool("jail_snapshots", {"jail": "web"})
        assert snaps_tool["count"] >= 2
