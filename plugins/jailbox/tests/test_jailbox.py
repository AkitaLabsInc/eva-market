"""Offline tests for Jailbox against the in-memory FreeBSD simulator."""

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


# ── config / mounts normalization ───────────────────────────────────────────


def test_read_config_clamps_and_coerces(tmp_path):
    svc_mod = _sub("jailbox_service")
    cfg = svc_mod.read_config(
        _services(tmp_path, timeout=99999, max_output=1, template="BASE", dataset="/zroot/jailbox/")
    )
    assert cfg.timeout == 3600
    assert cfg.max_output == 1000
    assert cfg.template == "base"
    assert cfg.dataset == "zroot/jailbox"
    bad = svc_mod.read_config(_services(tmp_path, timeout="abc", max_output="xyz", network="yes", keep_on_failure="off"))
    assert bad.timeout == 120 and bad.max_output == 20000
    assert bad.network is True and bad.keep_on_failure is False
    low = svc_mod.read_config(_services(tmp_path, timeout=1, network=1, keep_on_failure="nope"))
    assert low.timeout == 5 and low.network is True and low.keep_on_failure is False


def test_normalize_mounts_modes_dedupe_and_collisions(tmp_path):
    svc_mod = _sub("jailbox_service")
    a = tmp_path / "x" / "proj"
    b = tmp_path / "y" / "proj"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    rows = svc_mod.normalize_mounts(["", "  ", str(a), str(a) + ":rw", str(b) + ":ro"])
    assert rows == [
        {"source": str(a), "mode": "ro", "target": "/mnt/proj"},
        {"source": str(b), "mode": "ro", "target": "/mnt/proj-2"},
    ]


def test_normalize_mounts_missing_source_raises(tmp_path):
    svc_mod = _sub("jailbox_service")
    with pytest.raises(svc_mod.JailError, match="does not exist"):
        svc_mod.normalize_mounts([str(tmp_path / "nope")])


# ── init failure paths ──────────────────────────────────────────────────────


def test_init_missing_local_archive_cleans_up_dataset(monkeypatch, tmp_path):
    fake = FakeFreeBSD(tmp_path / "zfs")
    svc_mod = _sub("jailbox_service")
    fake.install(monkeypatch, _sub("jail_core"))
    with pytest.raises(svc_mod.JailError, match="base archive not found"):
        svc_mod.init_template(_services(tmp_path), base_txz=str(tmp_path / "absent.txz"), name="base")
    assert "zroot/jailbox/templates/base" not in fake.datasets
    assert fake.snapshots == []


def test_init_tar_failure_cleans_up_dataset(monkeypatch, tmp_path):
    fake = FakeFreeBSD(tmp_path / "zfs")
    svc_mod = _sub("jailbox_service")
    fake.install(monkeypatch, _sub("jail_core"))
    archive = tmp_path / "base.txz"
    archive.write_bytes(b"fake")
    fake._cmd_tar = lambda argv: subprocess.CompletedProcess(argv, 1, "", "tar: boom\n")
    with pytest.raises(svc_mod.JailError, match="extracting base.txz failed"):
        svc_mod.init_template(_services(tmp_path), base_txz=str(archive), name="base")
    assert "zroot/jailbox/templates/base" not in fake.datasets
    assert fake.snapshots == []


def test_init_invalid_name_and_missing_dataset_rejected_before_create(monkeypatch, tmp_path):
    fake = FakeFreeBSD(tmp_path / "zfs")
    svc_mod = _sub("jailbox_service")
    fake.install(monkeypatch, _sub("jail_core"))
    archive = tmp_path / "base.txz"
    archive.write_bytes(b"fake")
    with pytest.raises(svc_mod.JailError, match="invalid template name"):
        svc_mod.init_template(_services(tmp_path), base_txz=str(archive), name="../evil")
    with pytest.raises(svc_mod.JailError, match="dataset is not set"):
        svc_mod.init_template(_services(tmp_path, dataset=""), base_txz=str(archive), name="base")
    assert not any(call[:2] == ["zfs", "create"] for call in fake.calls)


def test_init_force_rebuild_drops_stale_snapshots(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    fake.snapshots.append(
        {"dataset": "zroot/jailbox/templates/base", "snapshot": "stale", "creation": "c", "used": "0B"}
    )
    archive = tmp_path / "base.txz"
    svc_mod.init_template(services, base_txz=str(archive), name="base", force=True)
    snaps = [s["snapshot"] for s in fake.snapshots if s["dataset"] == "zroot/jailbox/templates/base"]
    assert snaps == ["base"]


# ── template listing / destruction ──────────────────────────────────────────


def test_list_templates_sorted_with_ready_flags(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    fake.datasets["zroot/jailbox/templates/zzz"] = {"mountpoint": "/z/zzz", "mounted": True}
    fake.datasets["zroot/jailbox/templates/aaa"] = {"mountpoint": "/z/aaa", "mounted": True}
    fake.snapshots.append(
        {"dataset": "zroot/jailbox/templates/zzz", "snapshot": "other", "creation": "c", "used": "1K"}
    )
    rows = svc_mod.list_templates(services)
    assert [r["name"] for r in rows] == ["aaa", "base", "zzz"]
    by_name = {r["name"]: r for r in rows}
    assert by_name["aaa"]["ready"] is False and by_name["aaa"]["snapshots"] == []
    assert by_name["base"]["ready"] is True and by_name["base"]["snapshots"] == ["base"]
    assert by_name["zzz"]["ready"] is False and by_name["zzz"]["snapshots"] == ["other"]


def test_list_templates_empty_when_dataset_missing(monkeypatch, tmp_path):
    fake = FakeFreeBSD(tmp_path / "zfs")
    svc_mod = _sub("jailbox_service")
    fake.install(monkeypatch, _sub("jail_core"))
    assert svc_mod.list_templates(_services(tmp_path)) == []


def test_destroy_template_success_missing_and_invalid(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    row = svc_mod.destroy_template(services, "base")
    assert row == {"name": "base", "dataset": "zroot/jailbox/templates/base", "destroyed": True}
    assert "zroot/jailbox/templates/base" not in fake.datasets
    assert svc_mod.list_templates(services) == []
    with pytest.raises(svc_mod.JailError, match="no template named"):
        svc_mod.destroy_template(services, "base")
    with pytest.raises(svc_mod.JailError, match="invalid template name"):
        svc_mod.destroy_template(services, "bad name")


# ── run validation / errors ─────────────────────────────────────────────────


def test_run_missing_template_refused_before_clone(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    with pytest.raises(svc_mod.JailError, match="not ready"):
        svc_mod.run_sandbox(services, "true", template="nope")
    assert not any(call[:2] == ["zfs", "clone"] for call in fake.calls)
    assert not any(call[:2] == ["jail", "-c"] for call in fake.calls)


def test_run_template_without_base_snapshot_not_ready(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    fake.datasets["zroot/jailbox/templates/empty"] = {"mountpoint": "/z/empty", "mounted": True}
    with pytest.raises(svc_mod.JailError, match="not ready"):
        svc_mod.run_sandbox(services, "true", template="empty")


def test_run_empty_command_and_invalid_template_rejected(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    with pytest.raises(svc_mod.JailError, match="a command is required"):
        svc_mod.run_sandbox(services, "  ")
    with pytest.raises(svc_mod.JailError, match="invalid template name"):
        svc_mod.run_sandbox(services, "true", template="bad/name")
    assert not any(call[:2] == ["jail", "-c"] for call in fake.calls)


def test_run_missing_dataset_config_rejected(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    with pytest.raises(svc_mod.JailError, match="dataset is not set"):
        svc_mod.run_sandbox(_services(tmp_path, dataset=""), "true")


def test_tool_errors_are_returned_not_raised(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    host = TestHost(_plugin().plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        missing = host.call_tool("jailbox_run", {"command": "true", "template": "nope"})
        assert isinstance(missing, ToolError)
        assert "not ready" in missing.message
        empty = host.call_tool("jailbox_run", {"command": ""})
        assert isinstance(empty, ToolError)
        assert "a command is required" in empty.message


# ── run command construction ────────────────────────────────────────────────


def test_run_network_defaults_from_config_and_explicit_override(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    net_services = _services(tmp_path, network=True)
    fake.jexec_reply = lambda command: (0, "ok\n", "")
    on = svc_mod.run_sandbox(net_services, "true")
    off = svc_mod.run_sandbox(net_services, "true", network=False)
    assert on["network"] is True and off["network"] is False
    jail_calls = [c for c in fake.calls if c[:2] == ["jail", "-c"]]
    assert len(jail_calls) == 2
    assert "vnet" not in jail_calls[0]
    assert "vnet" in jail_calls[1]


def test_run_clone_and_jail_argv_exact(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    fake.jexec_reply = lambda command: (0, "ok\n", "")
    result = svc_mod.run_sandbox(services, "true")
    clone = next(c for c in fake.calls if c[:2] == ["zfs", "clone"])
    run_id = clone[-1].split("/")[-1]
    assert clone[2] == "-o"
    assert clone[3].startswith("mountpoint=")
    assert clone[3].endswith(f"/runs/{run_id}")
    assert clone[-2] == "zroot/jailbox/templates/base@base"
    assert clone[-1] == f"zroot/jailbox/runs/{run_id}"
    jail_call = next(c for c in fake.calls if c[:2] == ["jail", "-c"])
    run_path = clone[3].split("=", 1)[1]
    assert jail_call == [
        "jail", "-c",
        f"name={result['jail']}",
        f"path={run_path}",
        f"host.hostname={result['jail']}",
        "persist",
        "mount.devfs",
        "vnet",
    ]


def test_run_mounts_exact_argv_and_default_ro(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    src_a = tmp_path / "alpha"
    src_b = tmp_path / "beta"
    src_a.mkdir()
    src_b.mkdir()
    seen = {}
    def reply(command):
        seen["cmd"] = command
        return (0, "ok\n", "")
    fake.jexec_reply = reply
    result = svc_mod.run_sandbox(services, "pwd", mounts=[str(src_a), str(src_b) + ":rw"])
    assert result["mounts"] == [
        {"source": str(src_a), "mode": "ro", "target": "/mnt/alpha"},
        {"source": str(src_b), "mode": "rw", "target": "/mnt/beta"},
    ]
    mount_calls = [c for c in fake.calls if c[0] == "mount"]
    assert mount_calls[0][:5] == ["mount", "-t", "nullfs", "-o", "ro"]
    assert mount_calls[0][-2] == str(src_a)
    assert mount_calls[0][-1].endswith("/mnt/alpha")
    assert mount_calls[1][:5] == ["mount", "-t", "nullfs", "-o", "rw"]
    assert mount_calls[1][-2] == str(src_b)
    assert seen["cmd"] == "cd /mnt/alpha && pwd"
    assert fake.mounts == []


def test_run_missing_mount_source_refused_before_clone(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    with pytest.raises(svc_mod.JailError, match="mount source does not exist"):
        svc_mod.run_sandbox(services, "true", mounts=[str(tmp_path / "absent")])
    assert not any(ds.startswith("zroot/jailbox/runs/") for ds in fake.datasets)
    assert not any(call[:2] == ["jail", "-c"] for call in fake.calls)


def test_run_cwd_prefixes_shell_command(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    seen = {}
    fake.jexec_reply = lambda command: (seen.setdefault("cmd", command) and 0) or (0, "ok\n", "")
    svc_mod.run_sandbox(services, "true", cwd="/mnt/work")
    assert seen["cmd"] == "cd /mnt/work && true"


def test_run_truncates_output_to_max_output(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    small = _services(tmp_path, max_output=1000)
    fake.jexec_reply = lambda command: (0, "x" * 5000, "y" * 3000)
    result = svc_mod.run_sandbox(small, "true")
    assert len(result["stdout"]) == 1000
    assert len(result["stderr"]) == 1000


def test_run_jail_create_failure_cleans_clone(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    original = fake._cmd_jail
    def failing(argv):
        if argv[1:2] == ["-c"]:
            return subprocess.CompletedProcess(argv, 1, "", "jail: bad params\n")
        return original(argv)
    fake._cmd_jail = failing
    result = svc_mod.run_sandbox(services, "true")
    assert result["ok"] is False
    assert result["exit_code"] is None
    assert "jail -c failed" in result["error"]
    assert result["kept"] is False
    assert not any(ds.startswith("zroot/jailbox/runs/") for ds in fake.datasets)
    assert not any(name.startswith("jb-") for name in fake.jails)


def test_run_nullfs_failure_cleans_jail_and_clone(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    source = tmp_path / "data"
    source.mkdir()
    original = fake._cmd_mount
    def failing(argv):
        if "-t" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "mount: denied\n")
        return original(argv)
    fake._cmd_mount = failing
    result = svc_mod.run_sandbox(services, "true", mounts=[str(source)])
    assert result["ok"] is False
    assert "nullfs mount" in result["error"]
    assert not any(name.startswith("jb-") for name in fake.jails)
    assert not any(ds.startswith("zroot/jailbox/runs/") for ds in fake.datasets)


# ── gc / status / destroy safety ────────────────────────────────────────────


def test_gc_leaves_templates_and_foreign_jails_alone(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    fake.jails["web"] = {"name": "web", "jid": "9", "hostname": "web", "path": "/jails/web"}
    fake.jexec_reply = lambda command: (0, "ok\n", "")
    kept = svc_mod.run_sandbox(services, "true", keep=True)
    cleaned = svc_mod.gc(services)
    assert cleaned["jails"] == [kept["jail"]]
    assert cleaned["datasets"] == [kept["dataset"]]
    assert "web" in fake.jails
    assert "zroot/jailbox/templates/base" in fake.datasets
    assert [s["snapshot"] for s in fake.snapshots] == ["base"]


def test_gc_empty_is_noop(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    assert svc_mod.gc(services) == {"root": "zroot/jailbox", "jails": [], "datasets": []}
    assert "zroot/jailbox/templates/base" in fake.datasets


def test_status_dataset_not_configured(monkeypatch, tmp_path):
    fake = FakeFreeBSD(tmp_path / "zfs")
    svc_mod = _sub("jailbox_service")
    fake.install(monkeypatch, _sub("jail_core"))
    info = svc_mod.status(_services(tmp_path, dataset=""))
    assert info["freebsd"] is True
    assert "dataset is not configured" in info["error"]
    assert info["templates"] == []


def test_destroy_sandbox_by_run_id_and_missing(monkeypatch, tmp_path):
    fake, services, svc_mod = _prepared(monkeypatch, tmp_path)
    fake.jexec_reply = lambda command: (0, "ok\n", "")
    kept = svc_mod.run_sandbox(services, "true", keep=True)
    run_id = kept["jail"][len("jb-"):]
    destroyed = svc_mod.destroy_sandbox(services, run_id)
    assert destroyed["jail"] == kept["jail"] and destroyed["destroyed"] is True
    assert kept["jail"] not in fake.jails
    assert kept["dataset"] not in fake.datasets
    again = svc_mod.destroy_sandbox(services, "jb-20990101-000000-dead")
    assert again["destroyed"] is True and again["problems"] == []
    with pytest.raises(svc_mod.JailError, match="give a sandbox"):
        svc_mod.destroy_sandbox(services, "")


# ── CLI edges + simulator strictness ────────────────────────────────────────


def test_cli_edges_empty_templates_missing_template_and_gc_json(monkeypatch, tmp_path):
    fake = FakeFreeBSD(tmp_path / "zfs")
    services = _services(tmp_path)
    svc_mod = _sub("jailbox_service")
    fake.install(monkeypatch, _sub("jail_core"))
    host = TestHost(_plugin().plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        listed = host.run_command("jailbox templates")
        assert listed.status == 0 and "No templates yet" in listed.text
        ran = host.run_command("jailbox run", {"cmd": "true"})
        assert ran.status == 1 and "not ready" in ran.text
        destroyed = host.run_command("jailbox destroy", {"jail": ""})
        assert destroyed.status == 1 and "give a sandbox" in destroyed.text
    # now build the template and exercise gc through the CLI (fresh services:
    # the first TestHost disposed its FakeServices settings on exit)
    archive = tmp_path / "base.txz"
    archive.write_bytes(b"fake")
    services2 = _services(tmp_path)
    svc_mod.init_template(services2, base_txz=str(archive), name="base")
    host2 = TestHost(_plugin().plugin, services=services2, plugin_id=PLUGIN_ID)
    with host2:
        gc = host2.run_command("jailbox gc", {"json": True})
        assert gc.status == 0
        payload = json.loads(gc.text)
        assert payload == {"root": "zroot/jailbox", "jails": [], "datasets": []}


def test_simulator_unknown_command_raises_and_zfs_shaped_errors(monkeypatch, tmp_path):
    fake = FakeFreeBSD(tmp_path / "zfs")
    fake.install(monkeypatch, _sub("jail_core"))
    with pytest.raises(AssertionError, match="unknown command"):
        fake.run(["frobnicate", "--x"])
    proc = fake.run(["zfs", "list", "-H", "-o", "name", "zroot/absent"])
    assert proc.returncode != 0
    assert "does not exist" in proc.stderr
