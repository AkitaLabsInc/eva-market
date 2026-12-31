"""OpenClaw migration: the bundled skill script, ``eva claw migrate``, the backup and cleanup."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from conftest import plugin_module

claw = plugin_module.openclaw


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def openclaw_tree(tmp_path):
    source = tmp_path / ".openclaw"
    _write(source / "workspace" / "skills" / "demo-skill" / "SKILL.md",
           "---\nname: demo-skill\ndescription: demo\n---\n\nbody\n")
    _write(source / "exec-approvals.json", json.dumps(
        {"agents": {"*": {"allowlist": [{"pattern": "/usr/bin/*"}, {"pattern": "/home/test/**"}]}}}))
    return source


def test_migration_script_ships_next_to_the_skill_and_loads():
    assert claw.MIGRATION_SCRIPT.is_file()
    assert claw.MIGRATION_SCRIPT.parent.parent.joinpath("SKILL.md").is_file()
    mod = claw._load_migration_module(claw.MIGRATION_SCRIPT)
    assert callable(mod.Migrator)
    selected = mod.resolve_selected_options(None, None, preset="user-data")
    assert "secret-settings" not in selected
    assert "provider-keys" not in selected


def test_script_rebrands_openclaw_paths_to_eva_home():
    mod = claw._load_migration_module(claw.MIGRATION_SCRIPT)
    assert mod.rebrand_text("config at ~/.openclaw/config.yaml") == "config at ~/.hermes/config.yaml"
    assert mod.rebrand_text("OpenClaw keeps memories") == "Eva keeps memories"


def test_migrate_preview_writes_nothing_and_apply_copies_skill_and_allowlist(
        run, host, home, openclaw_tree):
    preview = run("claw migrate", ["--source", str(openclaw_tree), "--dry-run"])
    assert preview.status == 0, preview.text
    assert not (home / "skills").exists()
    assert not (home / "config.yaml").exists()

    applied = run("claw migrate", ["--source", str(openclaw_tree), "--yes", "--no-backup"])
    assert applied.status == 0, applied.text
    assert (home / "skills" / "openclaw-imports" / "demo-skill" / "SKILL.md").is_file()
    config = (home / "config.yaml").read_text(encoding="utf-8")
    assert "/usr/bin/*" in config and "/home/test/**" in config


def test_import_agent_openclaw_routes_to_the_same_migration(run, host, home, openclaw_tree):
    result = run("import-agent", "openclaw", "--source", str(openclaw_tree), "--dry-run")
    assert result.status == 0, result.text
    echoed = "\n".join(host.echoed)
    assert "Migration Preview" in echoed
    assert "eva import-agent openclaw" in echoed


def test_missing_openclaw_directory_is_reported(run, host, tmp_path):
    result = run("claw migrate", ["--source", str(tmp_path / "missing"), "--dry-run"])
    assert result.status == 0
    assert "OpenClaw directory not found" in "\n".join(host.echoed)


def test_pre_migration_backup_zips_the_profile(home, tmp_path):
    _write(home / "config.yaml", "model: test\n")
    _write(home / "memories" / "MEMORY.md", "note\n")
    _write(home / "cache" / "big.bin", "skip me")
    archive = claw.create_backup(home)
    assert archive is not None and archive.is_file()
    with zipfile.ZipFile(archive) as zf:
        names = set(zf.namelist())
    assert "config.yaml" in names and "memories/MEMORY.md" in names
    assert not any(name.startswith("cache/") for name in names)


def test_cleanup_dry_run_lists_the_directory(run, host, home, tmp_path):
    leftover = tmp_path / "user-home" / ".openclaw"
    _write(leftover / "todo.json", "{}")
    result = run("claw cleanup", ["--source", str(leftover), "--dry-run"])
    assert result.status == 0, result.text
    echoed = "\n".join(host.echoed)
    assert "Would archive" in echoed
    assert leftover.is_dir()  # a dry run renames nothing
