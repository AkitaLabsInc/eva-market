"""``eva import-agent openbot``: a real OpenBot database and workspace through the shared bot importer."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

_SCHEMA = """
CREATE TABLE projection_agents (agent_id TEXT PRIMARY KEY, thread_id TEXT, model TEXT NOT NULL,
  updated_at TEXT, sort_order INTEGER NOT NULL, agent_json TEXT NOT NULL CHECK(json_valid(agent_json)),
  last_event_sequence INTEGER NOT NULL);
CREATE TABLE projection_agent_memories (memory_id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, text TEXT NOT NULL,
  normalized_text TEXT NOT NULL, origin TEXT NOT NULL, source_turn_id TEXT, created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL, last_event_sequence INTEGER NOT NULL);
CREATE TABLE projection_agent_routines (routine_id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, name TEXT NOT NULL,
  instruction TEXT NOT NULL, active INTEGER NOT NULL, timezone TEXT NOT NULL, created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL, last_event_sequence INTEGER NOT NULL);
CREATE TABLE projection_routine_triggers (trigger_id TEXT PRIMARY KEY, routine_id TEXT NOT NULL,
  schedule_json TEXT NOT NULL, next_run_at TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  last_event_sequence INTEGER NOT NULL, UNIQUE(routine_id));
CREATE TABLE projection_mcp_servers (mcp_server_id TEXT PRIMARY KEY, name TEXT NOT NULL, transport TEXT NOT NULL,
  enabled INTEGER NOT NULL, command TEXT NOT NULL, args_json TEXT NOT NULL, env_json TEXT NOT NULL,
  env_passthrough_json TEXT NOT NULL, working_directory TEXT NOT NULL, url TEXT NOT NULL,
  headers_json TEXT NOT NULL, position INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
"""


@pytest.fixture
def openbot_db(tmp_path):
    user_data = tmp_path / "OpenBot"
    user_data.mkdir()
    workspace = tmp_path / "agents" / "agent-1"
    for skills, name, managed in ((".agents/skills", "triage", False), (".claude/skills", "triage", False),
                                  (".agents/skills", "openbot-bundled", True)):
        folder = workspace / skills / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\n\nSort the inbox.\n",
                                         encoding="utf-8")
        if managed:
            (folder / ".openbot-managed.json").write_text("{}", encoding="utf-8")
    db = sqlite3.connect(user_data / "openbot.db")
    db.execute("PRAGMA journal_mode = WAL")
    db.executescript(_SCHEMA)
    agent = {"name": "Inbox Keeper", "title": "Email",
             "description": "Keep the inbox at zero. Ask before sending.",
             "workspacePath": str(workspace)}
    db.execute("INSERT INTO projection_agents VALUES ('agent-0', NULL, 'm', NULL, 0, ?, 1)",
               (json.dumps({"name": "Other", "title": "", "description": "Something else."}),))
    db.execute("INSERT INTO projection_agents VALUES ('agent-1', NULL, 'm', NULL, 1, ?, 1)",
               (json.dumps(agent),))
    db.execute("INSERT INTO projection_agent_memories VALUES ('m1', 'agent-1', "
               "'The user files receipts under Finance', 'x', 'manual', NULL, '2026-10-01', "
               "'2026-10-01', 1)")
    for rid, name, active, schedule in (
            ("r1", "Morning sweep", 1, {"kind": "weekdays", "time": "09:00"}),
            ("r2", "Every two hours", 0, {"kind": "interval", "amount": 2, "unit": "hours",
                                          "anchorAt": "2026-10-01T00:00:00Z"})):
        db.execute("INSERT INTO projection_agent_routines VALUES (?, 'agent-1', ?, 'Sweep the inbox.', ?, "
                   "'Europe/Berlin', '2026-10-01', '2026-10-01', 1)", (rid, name, active))
        db.execute("INSERT INTO projection_routine_triggers VALUES (?, ?, ?, '2026-11-02', '2026-10-01', "
                   "'2026-10-01', 1)", (f"t-{rid}", rid, json.dumps(schedule)))
    env = [{"key": "NOTES_API_KEY", "value": "sk-live-secret-1234567890"}, {"key": "NOTES_DIR", "value": "/n"}]
    db.execute("INSERT INTO projection_mcp_servers VALUES ('s1', 'notes', 'stdio', 1, 'npx', "
               "'[\"notes-mcp\"]', ?, '[]', '', '', '[]', 0, 'a', 'b')", (json.dumps(env),))
    headers = [{"key": "X-Tenant", "value": "acme"}, {"key": "Authorization", "value": "Bearer t0k3n"}]
    db.execute("INSERT INTO projection_mcp_servers VALUES ('s2', 'remote', 'http', 1, '', '[]', '[]', '[]', "
               "'', 'https://mcp.example.com/mcp', ?, 1, 'a', 'b')", (json.dumps(headers),))
    db.commit()
    yield user_data, db
    db.close()


def test_openbot_agent_imports_routines_skill_memory_mcp_and_role(run, home, cron, openbot_db):
    user_data, _live = openbot_db
    result = run("import-agent", "openbot", "--source", str(user_data), "--bot", "Inbox Keeper", "--yes")
    assert result.status == 0, result.text

    jobs = {created["name"]: created for created in cron.creates}
    sweep = jobs["Inbox Keeper: Morning sweep"]
    two_hourly = jobs["Inbox Keeper: Every two hours"]
    assert sweep["schedule"] == "0 9 * * 1-5" and sweep["paused"] is True
    assert sweep["timezone"] == "Europe/Berlin"
    assert two_hourly["schedule"] == "0 0-23/2 * * *"
    assert two_hourly["timezone"] == "UTC"

    assert (home / "skills" / "openbot-imports" / "triage" / "SKILL.md").is_file()
    assert not (home / "skills" / "openbot-imports" / "openbot-bundled").exists()
    assert "Keep the inbox at zero" in (home / "SOUL.md").read_text(encoding="utf-8")
    assert "files receipts under Finance" in (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")

    config = (home / "config.yaml").read_text(encoding="utf-8")
    assert "notes-mcp" in config and "NOTES_DIR" in config
    assert "NOTES_API_KEY" not in config
    assert "https://mcp.example.com/mcp" in config and "X-Tenant" in config
    assert "Authorization" not in config and "Bearer t0k3n" not in config
    assert "Something else" not in (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")
