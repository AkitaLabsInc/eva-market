"""Codex CLI, Cursor and Antigravity importers: file mapping, secret stripping and project profiles."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from conftest import plugin_module

SECRET = "sk-live-secret-1234567890"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# ── Codex CLI ───────────────────────────────────────────────────────────────────


@pytest.fixture
def codex_tree(tmp_path):
    src = tmp_path / "codex-home" / ".codex"
    _write(src / "AGENTS.md", "# Repo\n\n- Build with make\n- Deploy on Fridays only\n")
    _write(src / "config.toml", """
[mcp_servers.fs]
command = "npx"
args = ["-y", "fs-mcp"]
cwd = "/work"
[mcp_servers.fs.env]
KEEP = "1"
OPENAI_API_KEY = "sk-abc"

[mcp_servers.remote]
url = "https://mcp.example.com/mcp"
[mcp_servers.remote.http_headers]
Authorization = "Bearer abc"
X-Team = "core"
""")
    _write(src / "memories" / "notes.md", "# Notes\n\n- Prefers small pull requests\n")
    _write(src / "skills" / "release" / "SKILL.md", "---\nname: release\ndescription: d\n---\n\n# Release\n")
    return src


def test_codex_imports_instructions_memories_mcp_and_skills(run, home, codex_tree):
    result = run("import-agent", "codex", "--source", str(codex_tree), "--yes")
    assert result.status == 0, result.text

    memory = (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")
    assert "Build with make" in memory
    assert "Prefers small pull requests" in memory

    config = (home / "config.yaml").read_text(encoding="utf-8")
    assert "fs" in config and "fs-mcp" in config
    assert "KEEP" in config
    assert "OPENAI_API_KEY" not in config and "sk-abc" not in config
    assert "X-Team" in config
    assert "Authorization" not in config and "Bearer abc" not in config
    assert "https://mcp.example.com/mcp" in config

    assert (home / "skills" / "codex-imports" / "release" / "SKILL.md").is_file()


# ── Cursor ──────────────────────────────────────────────────────────────────────


def test_cursor_imports_rules_frontmatter_stripped_and_nested_skills(run, home, tmp_path):
    src = tmp_path / "cursor-home" / ".cursor"
    _write(src / "AGENTS.md", "- Use tabs in Go files\n")
    _write(src / "rules" / "style.mdc",
           "---\ndescription: Style\nglobs: \"*.go\"\nalwaysApply: true\n---\n\n- Always run gofmt\n")
    _write(src / "mcp.json", json.dumps({"mcpServers": {"db": {"command": "uvx", "args": ["pg"]}}}))
    _write(src / "skills" / "shipping" / "land-it" / "SKILL.md",
           "---\nname: land-it\ndescription: d\n---\n\nShip it.\n")

    result = run("import-agent", "cursor", "--source", str(src), "--yes")
    assert result.status == 0, result.text

    memory = (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")
    assert "Use tabs in Go files" in memory
    assert "Always run gofmt" in memory
    assert "gofmt: true" not in memory  # YAML frontmatter is routing metadata, not an entry
    assert "alwaysApply" not in memory

    config = (home / "config.yaml").read_text(encoding="utf-8")
    assert "mcp_servers" in config and "uvx" in config
    assert (home / "skills" / "cursor-imports" / "land-it" / "SKILL.md").is_file()


# ── Antigravity ─────────────────────────────────────────────────────────────────


def _antigravity_personal(tmp_path: Path) -> Path:
    gemini = tmp_path / ".gemini"
    _write(gemini / "GEMINI.md", "- Answer in metric units\n")
    _write(gemini / "config" / "rules" / "uk.md", "---\ntrigger: always_on\n---\nUse British spelling.\n")
    _write(gemini / "config" / "rules" / "lazy.md", '---\ntrigger: glob\nglobs: "*.proto"\n---\nNo reuse.\n')
    _write(gemini / "config" / "skills" / "ship" / "SKILL.md", "---\nname: ship\ndescription: d\n---\n\nRun it.\n")
    _write(gemini / "config" / "mcp_config.json", json.dumps({"mcpServers": {
        "docs": {"serverUrl": "https://mcp.example.test/mcp",
                 "headers": {"Authorization": SECRET, "X-Team": "core"}},
        "gdev": {"serverUrl": "https://dev.example.test/mcp", "authProviderType": "google_credentials"}}}))
    _write(gemini / "config" / "sidecars" / "weekly" / "sidecar.json", json.dumps({
        "builtin": "schedule", "args": ["CRON_TZ=UTC 0 9 * * 1", "agentapi", "new-conversation"],
        "env": {"TOKEN": SECRET}}))
    _write(gemini / "oauth_creds.json", json.dumps({"access_token": SECRET}))
    return gemini


def test_antigravity_personal_import_skips_unsupported_and_secrets(run, home, tmp_path):
    gemini = _antigravity_personal(tmp_path)
    result = run("import-agent", "antigravity", "--source", str(gemini), "--yes")
    assert result.status == 0, result.text

    memory = (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")
    assert "Answer in metric units" in memory
    assert "Use British spelling." in memory
    assert "No reuse." not in memory  # glob-triggered rules are reported, not imported

    config = (home / "config.yaml").read_text(encoding="utf-8")
    assert "https://mcp.example.test/mcp" in config
    assert "X-Team" in config
    assert "gdev" not in config  # signs in with Antigravity's own grant
    assert SECRET not in config
    assert "cron" not in config
    assert (home / "skills" / "antigravity-imports" / "ship" / "SKILL.md").is_file()
    assert not [p for p in home.rglob("*") if p.is_file() and SECRET in p.read_text(errors="replace")]


def test_antigravity_projects_get_their_own_profiles_through_the_cli(home, host, tmp_path, monkeypatch):
    cli = plugin_module.cli
    profiles_root = home / "profiles"
    created: list[str] = []

    def fake_profile_cli(eva_home, *args):
        verb, name = args[0], args[1]
        if verb == "show":
            path = profiles_root / name
            if path.is_dir():
                return subprocess.CompletedProcess([], 0, f"Path: {path}\n", "")
            return subprocess.CompletedProcess([], 1, "", "not found")
        if verb == "create":
            path = profiles_root / name
            path.mkdir(parents=True, exist_ok=True)
            created.append(name)
            return subprocess.CompletedProcess(
                [], 0, f"Profile '{name}' created at {path}\n", "")
        raise AssertionError(args)

    monkeypatch.setattr(cli, "_profile_cli", fake_profile_cli)

    folders = []
    for org in ("acme", "globex"):
        folder = tmp_path / "work" / org / "api"
        _write(folder / "GEMINI.md", f"- {org} api uses tabs.\n")
        _write(folder / ".agents" / "skills" / "deploy" / "SKILL.md",
               f"---\nname: deploy\ndescription: Deploy {org}.\n---\nRun ./deploy-{org}.sh\n")
        _write(folder / ".agents" / "mcp_config.json", json.dumps({"mcpServers": {
            "db": {"command": "uvx", "args": ["pg"], "env": {"DATABASE_PASSWORD": SECRET}}}}))
        folders.append(folder)

    result = host.run_command("import-agent", [
        "antigravity", "--source", str(tmp_path / "no-personal-gemini"),
        "--project", str(folders[0]), "--project", str(folders[1]), "--yes"])
    assert result.status == 0, result.text
    assert created == ["antigravity-api", "antigravity-api-2"]

    for name, org, folder in zip(created, ("acme", "globex"), folders):
        project_home = profiles_root / name
        assert f"{org} api uses tabs." in (project_home / "memories" / "MEMORY.md").read_text(encoding="utf-8")
        assert f"deploy-{org}.sh" in (
            project_home / "skills" / "antigravity-imports" / "deploy" / "SKILL.md").read_text(encoding="utf-8")
        project_config = plugin_module.importer.load_config_file(project_home / "config.yaml")
        assert project_config["terminal"]["cwd"] == str(folder)
        assert SECRET not in (project_home / "config.yaml").read_text(encoding="utf-8")
