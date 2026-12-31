"""``eva import-agent --sync``, the declared command surface, and the file-policy seam."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import plugin_module


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def claude_tree(tmp_path):
    src = tmp_path / "claude-home" / ".claude"
    _write(src / "CLAUDE.md", "# Rules\n\n- First rule\n")
    _write(src / "skills" / "tidy" / "SKILL.md", "---\nname: tidy\ndescription: d\n---\n\nTidy up.\n")
    return src


# ── declared surface ────────────────────────────────────────────────────────────


def test_declared_cli_commands_and_skill():
    commands = [e for e in plugin_module.plugin.extensions if type(e).__name__ == "CliCommand"]
    assert [c.name for c in commands] == ["import-agent", "claw", "claw migrate", "claw cleanup"]
    by_name = {c.name: c for c in commands}
    import_args = {arg.name: arg for arg in by_name["import-agent"].arguments}
    assert import_args["--yes"].aliases == ("-y",)
    assert {"agent", "--source", "--dry-run", "--overwrite", "--sync", "--preset", "--migrate-secrets",
            "--no-backup", "--workspace-target", "--skill-conflict", "--activate-routines", "--bot",
            "--status", "--export-prompt", "--project"} <= set(import_args)
    assert import_args["agent"].optional and "claude-code" in import_args["agent"].choices
    assert by_name["claw cleanup"].aliases == ("clean",)
    skills = [e for e in plugin_module.plugin.extensions if type(e).__name__ == "Skill"]
    assert [s.name for s in skills] == ["openclaw-migration"]
    assert Path(plugin_module.__file__).parent.joinpath(skills[0].path).is_file()


def test_bare_claw_prints_usage(run, host):
    result = run("claw")
    assert result.status == 0
    echoed = "\n".join(host.echoed)
    assert "migrate" in echoed and "cleanup" in echoed


def test_import_agent_arguments_round_trip(run, host):
    # An absent agent with nothing detected explains itself instead of crashing.
    result = run("import-agent")
    assert result.status == 0
    assert any("No supported agent setup found" in line for line in host.echoed)


# ── sync ────────────────────────────────────────────────────────────────────────


def test_sync_reimports_a_changed_source_only(run, host, home, claude_tree):
    assert run("import-agent", "claude-code", "--source", str(claude_tree), "--yes").status == 0
    manifest = json.loads((home / "import-sync.json").read_text(encoding="utf-8"))
    assert manifest["agents"]["claude-code"]["digest"]

    # unchanged source: sync is a no-op
    host.echoed.clear()
    assert run("import-agent", "--sync").status == 0
    assert "unchanged since last import" in "\n".join(host.echoed)

    # a changed source is picked up without prompts
    _write(claude_tree / "CLAUDE.md", "# Rules\n\n- First rule\n- Second rule\n")
    host.echoed.clear()
    assert run("import-agent", "--sync").status == 0
    assert "Second rule" in (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")

    # dry-run previews the change and leaves the store alone
    _write(claude_tree / "CLAUDE.md", "# Rules\n\n- First rule\n- Second rule\n- Third rule\n")
    assert run("import-agent", "--sync", "--dry-run").status == 0
    assert "Third rule" not in (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")

    # a modified imported skill is not clobbered; sync reports the conflict
    skill = home / "skills" / "claude-code-imports" / "tidy" / "SKILL.md"
    skill.write_text("---\nname: tidy\ndescription: d\n---\n\nMy own edit.\n", encoding="utf-8")
    _write(claude_tree / "skills" / "tidy" / "SKILL.md", "---\nname: tidy\ndescription: d\n---\n\nNew text.\n")
    assert run("import-agent", "--sync").status == 0
    assert "My own edit." in skill.read_text(encoding="utf-8")


def test_sync_without_a_manifest_says_so(run, host, home):
    result = run("import-agent", "--sync")
    assert result.status == 0
    assert "No import sources registered yet" in "\n".join(host.echoed)


# ── file policy ─────────────────────────────────────────────────────────────────


def test_a_write_the_host_refuses_is_reported_not_forced(home, cron, claude_tree):
    from hermes_sdk.testing import FakePolicy, FakeServices, TestHost

    memory_file = home / "memories" / "MEMORY.md"
    services = FakeServices(profile_home=home, profile="default", cron=cron,
                            policy=FakePolicy(denied_writes={str(memory_file)}))
    with TestHost(plugin_module.plugin, services=services, plugin_id="agent-importers") as host:
        result = host.run_command("import-agent", ["claude-code", "--source", str(claude_tree), "--yes"])
        assert result.status == 1
        echoed = "\n".join(host.echoed)
        assert "Write denied" in echoed
        assert "Import finished with" in echoed
    assert not memory_file.exists()
