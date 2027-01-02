"""Offline tests for Jail Time Machine against the in-memory FreeBSD simulator."""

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


def _seed_snap(fake, snap, creation="c", used="0B", dataset="zroot/jails/web"):
    fake.snapshots.append({"dataset": dataset, "snapshot": snap, "creation": creation, "used": used})


# ── timeline listing ────────────────────────────────────────────────────────


def test_snapshots_timeline_order_flags_and_notes(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    _seed_snap(fake, "manual-a", "Thu Dec 31 10:00:00 2026", "1K")
    _seed_snap(fake, "rewind-20260101-000000", "Thu Dec 31 11:00:00 2026", "2K")
    _seed_snap(fake, "manual-b", "Thu Dec 31 12:00:00 2026", "3K")
    services.state.set("notes", {"zroot/jails/web@manual-a": "keep me"})
    rows = svc_mod.snapshots(services, "web")
    assert [r["snapshot"] for r in rows] == ["manual-a", "rewind-20260101-000000", "manual-b"]
    assert [r["ours"] for r in rows] == [False, True, False]
    assert rows[0]["note"] == "keep me" and rows[1]["note"] == "" and rows[2]["note"] == ""
    assert rows[1]["creation"] == "Thu Dec 31 11:00:00 2026" and rows[1]["used"] == "2K"
    assert rows[1]["name"] == "zroot/jails/web@rewind-20260101-000000"


def test_dataset_resolution_running_path_wins_and_jls_failure_falls_back(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    conf = tmp_path / "jail.conf"
    conf.write_text('web {\n  path = "/usr/jails/web";\n}\n')  # conf path is NOT on ZFS
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    assert svc_mod.jail_dataset(services, "web") == "zroot/jails/web"
    # jls failing -> running path unknown -> conf path (non-ZFS) -> honest error
    fake.jls_output = ""
    fake.jls_rc = 1
    fake.jls_stderr = "jls: boom\n"
    with pytest.raises(svc_mod.JailError, match="not on a ZFS"):
        svc_mod.jail_dataset(services, "web")
    # ...and when the conf path IS the ZFS one, the fallback resolves again
    conf.write_text('web {\n  path = "/jails/web";\n}\n')
    assert svc_mod.jail_dataset(services, "web") == "zroot/jails/web"


# ── snapshot creation ───────────────────────────────────────────────────────


def test_snapshot_same_second_collision_gets_numeric_suffix(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(svc_mod.time, "strftime", lambda fmt: "20260101-120000")
    _seed_snap(fake, "rewind-20260101-120000")
    second = svc_mod.snapshot(services, "web")
    assert second["snapshot"] == "rewind-20260101-120000-2"
    third = svc_mod.snapshot(services, "web", "third")
    assert third["snapshot"] == "rewind-20260101-120000-3"
    assert third["note"] == "third"
    assert len(svc_mod.snapshots(services, "web")) == 3


def test_snapshot_unknown_and_invalid_jail_rejected(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    with pytest.raises(svc_mod.JailError, match="not found"):
        svc_mod.snapshot(services, "ghost")
    with pytest.raises(svc_mod.JailError, match="invalid jail name"):
        svc_mod.snapshot(services, "bad name")
    assert fake.snapshots == []


def test_notes_are_capped(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    for i in range(205):
        svc_mod._remember_note(services, f"zroot/jails/web@snap-{i}", f"n{i}")
    notes = svc_mod._notes(services)
    assert len(notes) == 200
    assert notes["zroot/jails/web@snap-204"] == "n204"
    assert "zroot/jails/web@snap-0" not in notes


# ── restore refusals (nothing stopped, nothing rolled back) ─────────────────


def test_restore_missing_snapshot_leaves_running_jail_alone(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    svc_mod.snapshot(services, "web")
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    fake.calls.clear()
    with pytest.raises(svc_mod.JailError, match="no snapshot"):
        svc_mod.restore(services, "web", "rewind-absent")
    assert "web" in fake.jails
    assert not any(c[:2] == ["zfs", "rollback"] for c in fake.calls)
    assert not any(c[:3] == ["service", "jail", "stop"] for c in fake.calls)


def test_restore_ambiguous_and_empty_ref_leave_running_jail_alone(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    _seed_snap(fake, "rewind-20260101-000000")
    _seed_snap(fake, "rewind-20260101-000001")
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    fake.calls.clear()
    with pytest.raises(svc_mod.JailError, match="ambiguous"):
        svc_mod.restore(services, "web", "rewind-20260101")
    with pytest.raises(svc_mod.JailError, match="name a snapshot"):
        svc_mod.restore(services, "web", "  ")
    assert "web" in fake.jails
    assert not any(c[:2] == ["zfs", "rollback"] for c in fake.calls)
    assert len(fake.snapshots) == 2


def test_restore_unique_prefix_resolves(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    _seed_snap(fake, "rewind-20260101-000001")
    _seed_snap(fake, "rewind-20260202-000000")
    row = svc_mod.restore(services, "web", "rewind-20260101")
    assert row["snapshot"] == "rewind-20260101-000001"
    assert row["rolled_back"] is True and row["was_running"] is False


# ── restore command sequence ────────────────────────────────────────────────


def test_restore_sequence_stop_then_rollback_then_start(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    first = svc_mod.snapshot(services, "web")
    _seed_snap(fake, "later")
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    fake.calls.clear()
    row = svc_mod.restore(services, "web", first["snapshot"])
    assert row["restarted"] is True
    stop_idx = next(i for i, c in enumerate(fake.calls) if c[:3] == ["service", "jail", "stop"])
    rollback_idx = next(i for i, c in enumerate(fake.calls) if c[:2] == ["zfs", "rollback"])
    start_idx = next(i for i, c in enumerate(fake.calls) if c[:3] == ["service", "jail", "start"])
    assert stop_idx < rollback_idx < start_idx
    assert fake.calls[rollback_idx] == ["zfs", "rollback", "-r", f"zroot/jails/web@{first['snapshot']}"]


def test_restore_rollback_failure_restarts_jail_then_raises(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    first = svc_mod.snapshot(services, "web")
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    original_zfs = fake._cmd_zfs
    def failing_rollback(argv):
        if len(argv) > 1 and argv[1] == "rollback":
            return subprocess.CompletedProcess(argv, 1, "", "cannot rollback: boom\n")
        return original_zfs(argv)
    fake._cmd_zfs = failing_rollback
    with pytest.raises(svc_mod.JailError, match="zfs rollback failed"):
        svc_mod.restore(services, "web", first["snapshot"])
    # the jail was stopped for the attempt and restarted after the failure
    assert "web" in fake.jails
    assert any(c[:3] == ["service", "jail", "start"] for c in fake.calls)


def test_restore_restart_failure_reports_warning(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    first = svc_mod.snapshot(services, "web")
    _seed_snap(fake, "later")
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    fake.conf_jails.clear()  # jail can be stopped but never started again
    row = svc_mod.restore(services, "web", first["snapshot"])
    assert row["rolled_back"] is True and row["restarted"] is False
    assert "did not restart" in row["warning"]
    assert "web" not in fake.jails
    assert [s["snapshot"] for s in fake.snapshots] == [first["snapshot"]]


def test_restore_stop_failure_refuses_rollback(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    jc_mod = _sub("jail_core")
    first = svc_mod.snapshot(services, "web")
    fake.jails["web"] = {"name": "web", "jid": "4", "hostname": "web", "path": "/jails/web"}
    monkeypatch.setattr(jc_mod, "wait_for_jail", lambda *a, **k: False)
    original_service = fake._cmd_service
    def stuck_service(argv):
        if len(argv) > 2 and argv[2] in ("stop", "onestop"):
            return subprocess.CompletedProcess(argv, 1, "", "service: stuck\n")
        return original_service(argv)
    fake._cmd_service = stuck_service
    original_jail = fake._cmd_jail
    def stuck_jail(argv):
        if argv[1:2] == ["-r"]:
            return subprocess.CompletedProcess(argv, 1, "", "jail: stuck\n")
        return original_jail(argv)
    fake._cmd_jail = stuck_jail
    fake.calls.clear()
    with pytest.raises(svc_mod.JailError, match="could not stop web"):
        svc_mod.restore(services, "web", first["snapshot"])
    assert not any(c[:2] == ["zfs", "rollback"] for c in fake.calls)
    assert [s["snapshot"] for s in fake.snapshots] == [first["snapshot"]]
    assert "web" in fake.jails


# ── prune retention safety ──────────────────────────────────────────────────


def test_prune_keep_at_or_above_count_removes_nothing(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path, keep=3)
    _seed_snap(fake, "rewind-20260101-000000")
    _seed_snap(fake, "rewind-20260102-000000")
    _seed_snap(fake, "manual")
    row = svc_mod.prune(services, "web", keep=5)
    assert row["removed"] == []
    assert row["kept"] == ["rewind-20260101-000000", "rewind-20260102-000000"]
    assert len(fake.snapshots) == 3


def test_prune_keep_one_explicit_overrides_config(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path, keep=3)
    for day in ("01", "02", "03", "04"):
        _seed_snap(fake, f"rewind-202601{day}-000000")
    row = svc_mod.prune(services, "web", keep=1)
    assert row["removed"] == [
        "rewind-20260101-000000", "rewind-20260102-000000", "rewind-20260103-000000",
    ]
    assert row["kept"] == ["rewind-20260104-000000"]
    assert [s["snapshot"] for s in fake.snapshots] == ["rewind-20260104-000000"]


def test_prune_without_rewind_snapshots_is_noop(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    _seed_snap(fake, "manual-a")
    _seed_snap(fake, "manual-b")
    row = svc_mod.prune(services, "web")
    assert row["removed"] == [] and row["kept"] == []
    assert len(fake.snapshots) == 2


def test_prune_destroy_failure_keeps_failed_snapshot_listed(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path, keep=1)
    for day in ("01", "02", "03"):
        _seed_snap(fake, f"rewind-202601{day}-000000")
    original_zfs = fake._cmd_zfs
    def flaky_destroy(argv):
        if len(argv) > 1 and argv[1] == "destroy" and argv[-1].endswith("rewind-20260101-000000"):
            return subprocess.CompletedProcess(argv, 1, "", "destroy: busy\n")
        return original_zfs(argv)
    fake._cmd_zfs = flaky_destroy
    row = svc_mod.prune(services, "web")
    assert row["removed"] == ["rewind-20260102-000000"]
    assert row["kept"] == ["rewind-20260101-000000", "rewind-20260103-000000"]
    assert {s["snapshot"] for s in fake.snapshots} == {"rewind-20260101-000000", "rewind-20260103-000000"}


def test_prune_config_keep_clamped_and_unknown_jail(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path, keep=0)
    assert svc_mod.read_config(services).keep == 1
    _seed_snap(fake, "rewind-20260101-000000")
    _seed_snap(fake, "rewind-20260102-000000")
    row = svc_mod.prune(services, "web")
    assert row["removed"] == ["rewind-20260101-000000"]
    assert row["kept"] == ["rewind-20260102-000000"]
    with pytest.raises(svc_mod.JailError, match="not found"):
        svc_mod.prune(services, "ghost")


# ── CLI / tool error paths + simulator ──────────────────────────────────────


def test_tool_errors_are_returned_not_raised(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    svc_mod.snapshot(services, "web")
    host = TestHost(_plugin().plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        bad_restore = host.call_tool("jail_restore", {"jail": "web", "snapshot": "rewind-absent"})
        assert isinstance(bad_restore, ToolError) and "no snapshot" in bad_restore.message
        ghost_list = host.call_tool("jail_snapshots", {"jail": "ghost"})
        assert isinstance(ghost_list, ToolError) and "not found" in ghost_list.message
        ghost_snap = host.call_tool("jail_snapshot", {"jail": "ghost"})
        assert isinstance(ghost_snap, ToolError)


def test_cli_edges_timeline_empty_prune_json_and_restore_gate(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path, keep=1)
    host = TestHost(_plugin().plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        timeline = host.run_command("jail-rewind timeline", {"jail": "web"})
        assert timeline.status == 0 and "No snapshots yet" in timeline.text
        ghost = host.run_command("jail-rewind snapshots", {"jail": "ghost"})
        assert ghost.status == 1 and "not found" in ghost.text
    _seed_snap(fake, "rewind-20260101-000000")
    _seed_snap(fake, "rewind-20260102-000000")
    fake.calls.clear()
    services2 = FakeServices(
        settings={"jail_conf": str(tmp_path / "jail.conf"), "jail_conf_d": str(tmp_path / "none"), "keep": 1},
        profile_home=tmp_path,
    )
    host2 = TestHost(_plugin().plugin, services=services2, plugin_id=PLUGIN_ID)
    with host2:
        pruned = host2.run_command("jail-rewind prune", {"jail": "web", "json": True})
        assert pruned.status == 0
        payload = json.loads(pruned.text)
        assert payload["removed"] == ["rewind-20260101-000000"]
        assert payload["kept"] == ["rewind-20260102-000000"]
        gated = host2.run_command(
            "jail-rewind restore", {"jail": "web", "snapshot": "rewind-20260102-000000"}
        )
        assert gated.status == 1 and "--yes" in gated.text
    assert not any(c[:2] == ["zfs", "rollback"] for c in fake.calls)
    assert [s["snapshot"] for s in fake.snapshots] == ["rewind-20260102-000000"]


def test_simulator_strict_unknown_and_zfs_error_shapes(monkeypatch, tmp_path):
    fake, services, svc_mod = _setup(monkeypatch, tmp_path)
    with pytest.raises(AssertionError, match="unknown command"):
        fake.run(["frobnicate", "--x"])
    proc = fake.run(["zfs", "rollback", "-r", "zroot/jails/web@absent"])
    assert proc.returncode != 0 and "does not exist" in proc.stderr
    proc = fake.run(["zfs", "list", "-H", "-t", "snapshot", "-o", "name,creation,used", "-d", "1", "zroot/absent"])
    assert proc.returncode != 0 and "does not exist" in proc.stderr
    listed = fake.run(["zfs", "list", "-H", "-o", "name", "-t", "filesystem", "/jails/web"])
    assert listed.returncode == 0 and "zroot/jails/web" in listed.stdout
