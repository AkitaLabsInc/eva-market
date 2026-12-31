"""``eva import-agent grok-bot``: an export becomes memories, skills, a role and paused cron jobs."""

from __future__ import annotations

import json
from pathlib import Path

EXPORT = {
    "format": "grok-bot-export", "version": 1,
    "bots": [{
        "name": "Account Health", "title": "Customer success",
        "instructions": "Own the weekly account-health review. Never contact a customer without approval.",
        "memories": ["Churn signal: three weeks without a login",
                     "Token sk-live-0123456789abcdef is old"],
        "user_facts": ["Works in America/New_York"],
        "skills": [{"name": "Weekly account health", "description": "Score accounts each week",
                    "instructions": "1. Pull usage.\n2. Flag churn.\n3. Post a watch list."}],
        "routines": [
            {"name": "Morning watch list", "instruction": "Run the Weekly account health skill.",
             "trigger": "schedule", "schedule_cron": "0 8 * * 1-5",
             "schedule_text": "Every weekday at 8:00 AM", "timezone": "America/New_York",
             "paused": False, "skills": ["Weekly account health"]},
            {"name": "Escalations", "instruction": "Reproduce the ticket in staging.", "trigger": "slack",
             "trigger_details": "#customer-escalations, phrase 'needs repro'"},
        ],
        "apps": [{"name": "Linear", "mcp_url": "https://mcp.linear.app/mcp"},
                 {"name": "Gmail", "mcp_url": ""}],
    }],
}


def _reply_file(tmp_path: Path) -> Path:
    reply = tmp_path / "reply.md"
    reply.write_text("Here is my export:\n\n```json\n" + json.dumps(EXPORT, indent=2) + "\n```\n",
                     encoding="utf-8")
    return reply


def test_export_becomes_paused_job_skills_memories_role_and_notes(run, host, home, cron, tmp_path):
    reply = _reply_file(tmp_path)
    result = run("import-agent", "grok-bot", "--source", str(reply), "--yes")
    assert result.status == 0, result.text

    # one scheduled routine → one paused cron job, created through services.cron
    assert len(cron.creates) == 1
    created = cron.creates[0]
    assert created["name"] == "Account Health: Morning watch list"
    assert created["schedule"] == "0 8 * * 1-5"
    assert created["paused"] is True
    assert created["paused_reason"] and "Grok Bot" in created["paused_reason"]
    assert created["timezone"] == "America/New_York"
    assert created["skills"] == ("weekly-account-health",)
    [job] = cron.list()
    assert job.state == "paused"

    assert "Pull usage" in (home / "skills" / "grok-bot-imports" / "weekly-account-health" / "SKILL.md").read_text(
        encoding="utf-8")
    memory = (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")
    assert "three weeks without a login" in memory
    assert "sk-live-0123456789abcdef" not in memory  # token-like value redacted on read
    assert "[redacted]" in memory
    assert "Works in America/New_York" in (home / "memories" / "USER.md").read_text(encoding="utf-8")
    assert "Never contact a customer" in (home / "SOUL.md").read_text(encoding="utf-8")

    notes = (home / "grok-bot-import" / "account-health-event-routines.md").read_text(encoding="utf-8")
    assert "Reproduce the ticket in staging" in notes
    config = (home / "config.yaml").read_text(encoding="utf-8")
    assert "https://mcp.linear.app/mcp" in config

    ledger = json.loads((home / "grok-bot-import" / "imported.json").read_text(encoding="utf-8"))
    assert "account health" in ledger["bots"]

    echoed = "\n".join(host.echoed)
    assert "cron resume" in echoed
    assert "Before you resume them" in echoed  # the rehearsal read the job back through services.cron

    # a second run creates no duplicate job and no duplicate skill
    assert run("import-agent", "grok-bot", "--source", str(reply), "--yes").status == 0
    assert len(cron.creates) == 1


def test_activate_routines_creates_active_jobs_and_bot_filter(run, home, cron, tmp_path):
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps(EXPORT), encoding="utf-8")

    skipped = run("import-agent", "grok-bot", "--source", str(reply), "--bot", "Someone Else", "--yes")
    assert skipped.status == 1  # nothing was imported: the export is from another Bot
    assert cron.creates == []

    result = run("import-agent", "grok-bot", "--source", str(reply), "--bot", "Account Health",
                 "--activate-routines", "--yes")
    assert result.status == 0, result.text
    [job] = cron.list()
    assert job.state == "scheduled"
    assert "paused_reason" not in cron.creates[0] or cron.creates[0]["paused_reason"] is None


def test_export_prompt_and_status_are_read_only(run, host, home, tmp_path):
    prompt = run("import-agent", "grok-bot", "--export-prompt")
    assert prompt.status == 0
    echoed = "\n".join(host.echoed)
    assert "grok-bot-export" in echoed
    assert "eva import-agent grok-bot" in echoed
    assert not (home / "grok-bot-import" / "imported.json").exists()

    reply = _reply_file(tmp_path)
    assert run("import-agent", "grok-bot", "--source", str(reply), "--yes").status == 0
    host.echoed.clear()
    status = run("import-agent", "grok-bot", "--status", "--source", str(reply.parent))
    assert status.status == 0, status.text
    echoed = "\n".join(host.echoed)
    assert "Account Health" in echoed
    assert "imported" in echoed
