"""``eva import-agent`` for Claude Code: preview, apply, conflicts and the sync manifest."""

from __future__ import annotations

import json
from pathlib import Path

import pytest


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def claude_tree(tmp_path):
    src = tmp_path / "claude-home" / ".claude"
    _write(src / "CLAUDE.md", "# Project rules\n\n- Always run the tests before committing\n")
    _write(src / "settings.json", json.dumps({
        "permissions": {
            "allow": ["Bash(npm run test:*)", "Bash(git status)", "Read", "Bash(curl -H $(AUTH))"],
            "deny": ["Bash(rm -rf:*)", "Bash(export TOKEN=sk-live-secret-1234567890)"],
        },
        "mcpServers": {
            "github": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-github"],
                       "env": {"GITHUB_TOKEN": "ghp_xxx", "LOG_LEVEL": "info"}},
            "docs": {"url": "https://mcp.example.com/docs", "headers": {"Authorization": "Bearer abc", "X-Team": "core"}},
        },
        "hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo check | cat"}]}],
            "Notification": [{"hooks": [{"type": "command", "command": "echo ignored"}]}],
        },
    }))
    _write(src / "skills" / "deploy-check" / "SKILL.md", "---\nname: deploy-check\ndescription: check\n---\n\n# Deploy\n")
    return src


def test_dry_run_previews_without_writing(run, home, claude_tree):
    result = run("import-agent", "claude-code", "--source", str(claude_tree), "--dry-run")
    assert result.status == 0, result.text
    assert not (home / "config.yaml").exists()
    assert not (home / "memories" / "MEMORY.md").exists()
    assert not (home / "skills").exists()
    assert not (home / "import-sync.json").exists()


def test_apply_writes_config_memories_and_skills(run, host, home, claude_tree):
    result = run("import-agent", "claude-code", "--source", str(claude_tree), "--yes")
    assert result.status == 0, result.text

    config = (home / "config.yaml").read_text(encoding="utf-8")
    assert "npm run test*" in config
    assert "git status" in config
    assert "rm -rf*" in config
    assert "TOKEN=" not in config  # a rule that spells out a credential is skipped
    echoed = "\n".join(host.echoed)
    assert "hook_event_name" in echoed  # the report names the event a hook script will be sent
    assert "mcp_servers" in config
    assert "github" in config and "npx" in config
    assert "LOG_LEVEL" in config
    # secret-looking env vars and headers are stripped, never written
    assert "GITHUB_TOKEN" not in config
    assert "ghp_xxx" not in config
    assert "Bearer abc" not in config and "Authorization" not in config
    assert "X-Team" in config
    # command hooks land under hooks.pre_tool_call; unmapped events are skipped
    assert "pre_tool_call" in config
    assert "Notification" not in config

    memory = (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")
    assert "Always run the tests before committing" in memory

    assert (home / "skills" / "claude-code-imports" / "deploy-check" / "SKILL.md").is_file()

    manifest = json.loads((home / "import-sync.json").read_text(encoding="utf-8"))
    assert "claude-code" in manifest["agents"]
    assert manifest["agents"]["claude-code"]["source"] == str(claude_tree.resolve())
    assert manifest["agents"]["claude-code"]["digest"]


def test_rerun_is_a_no_op_and_overwrite_replaces_mcp_server(run, home, claude_tree):
    assert run("import-agent", "claude-code", "--source", str(claude_tree), "--yes").status == 0
    before = (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")

    again = run("import-agent", "claude-code", "--source", str(claude_tree), "--yes")
    assert again.status == 0, again.text
    assert (home / "memories" / "MEMORY.md").read_text(encoding="utf-8") == before

    # --overwrite replaces the MCP server entry rather than reporting a conflict
    settings = json.loads((claude_tree / "settings.json").read_text(encoding="utf-8"))
    settings["mcpServers"]["github"]["args"] = ["-y", "server-github@2"]
    (claude_tree / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    result = run("import-agent", "claude-code", "--source", str(claude_tree), "--yes", "--overwrite")
    assert result.status == 0, result.text
    config = (home / "config.yaml").read_text(encoding="utf-8")
    assert "server-github@2" in config


def test_unknown_agent_or_missing_source_fails(run, tmp_path):
    missing = run("import-agent", "claude-code", "--source", str(tmp_path / "nope"), "--yes")
    assert missing.status == 1


def test_openclaw_flags_refused_for_other_agents(run, host, claude_tree):
    result = run("import-agent", "claude-code", "--source", str(claude_tree), "--migrate-secrets", "--yes")
    assert result.status == 0
    assert any("only apply to OpenClaw" in line for line in host.echoed)
