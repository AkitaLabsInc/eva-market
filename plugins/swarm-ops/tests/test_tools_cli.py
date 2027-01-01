"""Tool declarations, ToolError mapping and the ``eva swarm`` CLI end to end."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from hermes_sdk import ToolError
from hermes_sdk.commands import CliCommand
from hermes_sdk.tools import ArgumentError

from conftest import T0, T1, T2, T3, T4, T5, create_swarm

EXPECTED_TOOLS = [
    "swarm_blueprints", "swarm_create", "swarm_status", "swarm_tasks", "swarm_tick", "swarm_next",
    "swarm_claim", "swarm_submit", "swarm_verify", "swarm_note", "swarm_notes", "swarm_report",
    "swarm_dashboard", "swarm_autopilot", "swarm_factory", "swarm_control",
]
EXPECTED_COMMANDS = {
    "swarm", "swarm blueprints", "swarm create", "swarm status", "swarm tasks", "swarm tick",
    "swarm next", "swarm claim", "swarm submit", "swarm verify", "swarm note", "swarm notes",
    "swarm report", "swarm dashboard", "swarm autopilot", "swarm factory", "swarm pause",
    "swarm resume", "swarm archive",
}


def _error(result) -> ToolError:
    assert isinstance(result, ToolError), result
    return result


def _json(result) -> dict:
    assert result.status == 0, result.text
    return json.loads(result.text)


def test_tool_declarations(plugin_module):
    tools = plugin_module.plugin.tools
    assert [tool.name for tool in tools] == EXPECTED_TOOLS
    assert len(tools) == 16
    for tool in tools:
        assert tool.toolset == "swarm" and tool.name.startswith("swarm_")
        assert tool.summary and tool.emoji and tool.description
        assert len(tool.description) > 60
    by_name = {tool.name: tool for tool in tools}
    assert by_name["swarm_create"].schema["parameters"]["required"] == ["blueprint"]
    assert by_name["swarm_submit"].schema["parameters"]["required"] == ["task_id", "agent", "summary"]
    assert by_name["swarm_verify"].schema["parameters"]["required"] == ["task_id", "verdict", "reason", "reviewer"]
    assert by_name["swarm_autopilot"].schema["parameters"]["required"] == ["swarm_id", "action"]
    assert by_name["swarm_control"].schema["parameters"]["required"] == ["swarm_id", "action"]
    assert by_name["swarm_factory"].schema["parameters"]["required"] == ["spec"]
    assert by_name["swarm_note"].schema["parameters"]["required"] == ["swarm_id", "text"]
    assert "event_limit" in by_name["swarm_status"].schema["parameters"]["properties"]
    assert "lease_seconds" in by_name["swarm_claim"].schema["parameters"]["properties"]
    assert "reason" not in by_name["swarm_status"].schema["parameters"]["properties"]


def test_cli_commands_registered(plugin_module):
    names = {ext.name for ext in plugin_module.plugin.extensions if isinstance(ext, CliCommand)}
    assert names == EXPECTED_COMMANDS
    assert all(name == "swarm" or name.startswith("swarm ") for name in names)
    assert len(names) == 19


def test_cli_root_help_and_blueprints(host):
    root = host.run_command("swarm", [])
    assert root.status == 0 and "eva swarm blueprints" in root.text and "eva swarm tick" in root.text
    listing = host.run_command("swarm blueprints", [])
    assert listing.status == 0 and "Blueprints: 5" in listing.text and "research-sprint" in listing.text
    detail = host.run_command("swarm blueprints", ["research-sprint"])
    assert detail.status == 0
    assert "Roles: lead (planner), scout (researcher)" in detail.text
    assert "frame (lead, high): Frame the question" in detail.text
    assert "--acceptance" not in detail.text and "contains: questions" in detail.text
    missing = host.run_command("swarm blueprints", ["nope"])
    assert missing.status == 1 and "error (not_found)" in missing.text


def test_cli_create_status_tasks_with_json(host):
    created = _json(host.run_command("swarm create", [
        "research-sprint", "--name", "City Compost", "--var", "topic=compost pickup",
        "--max-llm-calls", "9", "--now", T0, "--json",
    ]))
    sid = created["swarm_id"]
    assert created["name"] == "City Compost" and created["budget"]["max_llm_calls"] == 9
    assert created["vars"]["topic"] == "compost pickup" and created["ready"] == ["frame"]

    status = _json(host.run_command("swarm status", [sid, "--now", T0, "--json"]))
    assert status["state"] == "active" and status["budget"]["max_llm_calls"] == 9
    assert status["counts"]["ready"] == 1

    text = host.run_command("swarm status", [sid, "--now", T0])
    assert text.status == 0 and "City Compost" in text.text and "Ready: frame (lead, high)" in text.text

    tasks = host.run_command("swarm tasks", [sid, "--role", "lead", "--now", T0])
    assert tasks.status == 0 and "frame [ready]" in tasks.text and "Tasks: 1 shown of 1" in tasks.text
    filtered = _json(host.run_command("swarm tasks", [sid, "--status", "pending", "--now", T0, "--json"]))
    assert filtered["count"] == 4 and filtered["total"] == 4


def test_cli_full_flow_tick_next_claim_submit_verify(host):
    sid = _json(host.run_command("swarm create", ["research-sprint", "--now", T0, "--json"]))["swarm_id"]

    tick = _json(host.run_command("swarm tick", [sid, "--now", T1, "--json"]))
    assert [item["task_id"] for item in tick["ready"]] == ["frame"]
    assert tick["llm"]["used"] is False  # no provider in the test fake

    nxt = host.run_command("swarm next", [sid, "--now", T1, "--lease", "600"])
    assert nxt.status == 0 and "claim: swarm_claim task_id=frame agent=<agent> lease_seconds=600" in nxt.text

    claimed = host.run_command("swarm claim", ["frame", "--agent", "cli-agent", "--lease", "600", "--now", T1])
    assert claimed.status == 0
    assert "Claimed frame for cli-agent until 2027-01-04T09:11:00Z (attempt 1/3, lease 600s)" in claimed.text
    assert "Acceptance: contains: questions" in claimed.text

    submitted = host.run_command("swarm submit", [
        "frame", "--agent", "cli-agent", "--summary", "Research questions listed",
        "--evidence", "kickoff notes", "--artifact", "frame outline", "--now", T2,
    ])
    assert submitted.status == 0
    assert "SUBMIT frame — pass → done (1/3 attempts)" in submitted.text
    assert "Unblocked: gather" in submitted.text and "LLM verdict: skipped" in submitted.text

    verified = host.run_command("swarm verify", [
        "gather", "--verdict", "pass", "--reason", "sources already known", "--reviewer", "cli", "--now", T3,
    ])
    assert verified.status == 0 and "VERIFY gather — pass → done (reviewer cli" in verified.text
    assert "Unblocked: synthesize" in verified.text

    status = host.run_command("swarm status", [sid, "--now", T3])
    assert "done 2" in status.text and "Ready: synthesize (analyst, medium)" in status.text


def test_cli_note_notes_report_dashboard_and_factory(host):
    sid = _json(host.run_command("swarm create", ["research-sprint", "--now", T0, "--json"]))["swarm_id"]
    note = host.run_command("swarm note", [sid, "Compost pilot cuts waste", "--tag", "evidence",
                                          "--key", "finding:waste", "--task", "gather", "--now", T1])
    assert note.status == 0 and "note-0001" in note.text and "key finding:waste" in note.text
    notes = host.run_command("swarm notes", [sid, "--query", "compost", "--tag", "evidence"])
    assert notes.status == 0 and "Compost pilot cuts waste" in notes.text and "mode " in notes.text
    empty = host.run_command("swarm notes", [sid, "--query", "zebra"])
    assert empty.status == 0 and "0 shown of 1" in empty.text

    report = host.run_command("swarm report", [sid, "--now", T2])
    assert report.status == 0 and report.text.startswith("# Swarm Ops — Research Sprint")
    assert "## Suggested next steps" in report.text

    dashboard = host.run_command("swarm dashboard", [sid, "--now", T2])
    assert dashboard.status == 0 and "Dashboard written:" in dashboard.text
    path = Path(dashboard.text.split("Dashboard written: ", 1)[1].split(" (", 1)[0])
    assert path.is_file() and "<svg" in path.read_text(encoding="utf-8")

    factory = host.run_command("swarm factory", ["Plan a community garden", "--no-llm", "--now", T2])
    assert factory.status == 0
    assert "Blueprint community-garden written to" in factory.text
    assert "source deterministic" in factory.text and "id: \"community-garden\"" in factory.text


def test_cli_pause_resume_archive_and_autopilot(make_host_fixture, fake_cron):
    host = make_host_fixture(cron=fake_cron)
    host.__enter__()
    sid = _json(host.run_command("swarm create", ["code-review", "--now", T0, "--json"]))["swarm_id"]
    paused = host.run_command("swarm pause", [sid, "--note", "break", "--now", T1])
    assert paused.status == 0 and f"{sid} pause: active → paused" in paused.text
    again = host.run_command("swarm pause", [sid, "--now", T1])
    assert again.status == 0 and "pause: paused → paused (unchanged)" in again.text
    resumed = host.run_command("swarm resume", [sid, "--now", T1])
    assert resumed.status == 0 and "resume: paused → active" in resumed.text

    enabled = host.run_command("swarm autopilot", [sid, "enable", "--minutes", "10", "--now", T1])
    assert enabled.status == 0 and "Autopilot enabled" in enabled.text and "every 10m" in enabled.text
    status = host.run_command("swarm autopilot", [sid, "status", "--now", T1])
    assert status.status == 0 and "enabled every 10m" in status.text and "job" in status.text
    disabled = host.run_command("swarm autopilot", [sid, "disable", "--now", T1])
    assert disabled.status == 0 and "Autopilot disabled" in disabled.text and "removed jobs" in disabled.text
    assert fake_cron.jobs == {}

    archived = host.run_command("swarm archive", [sid, "--now", T2])
    assert archived.status == 0 and "archive: active → archived" in archived.text


def test_cli_errors_return_status_1(host, swarm):
    missing = host.run_command("swarm status", ["sw-nope", "--now", T1])
    assert missing.status == 1 and "error (not_found)" in missing.text
    bad_var = host.run_command("swarm create", ["research-sprint", "--var", "novalue"])
    assert bad_var.status == 1 and "key=value" in bad_var.text
    bad_task = host.run_command("swarm claim", ["ghost", "--agent", "a", "--now", T1])
    assert bad_task.status == 1 and "error (not_found)" in bad_task.text
    not_ready = host.run_command("swarm claim", ["gather", "--agent", "a", "--now", T1])
    assert not_ready.status == 1 and "error (invalid_state)" in not_ready.text
    bad_verdict = host.run_command("swarm verify", ["frame", "--verdict", "pass", "--reason", "", "--reviewer", "h"])
    assert bad_verdict.status == 1 and "error (validation_error)" in bad_verdict.text


def test_tool_error_details_are_scalars(host, swarm):
    result = host.call_tool("swarm_claim", {"task_id": "gather", "agent": "scout", "now": T1})
    error = _error(result)
    assert error.details["reason"] == "invalid_state" and error.details["cause"] == "not_ready"
    assert error.details["waiting_on"] == "frame"
    for key, value in error.details.items():
        assert isinstance(value, (str, int, float, bool, type(None))), (key, value)
    assert "not ready" in error.message and "frame" in error.message
    with pytest.raises(ArgumentError):
        host.call_tool("swarm_status", {"swarm_id": swarm, "bogus": 1, "now": T1})


def test_every_tool_result_is_json_serialisable(host):
    created = host.call_tool("swarm_create", {"blueprint": "content-launch", "now": T0})
    sid = created["swarm_id"]
    results = [
        created,
        host.call_tool("swarm_blueprints", {}),
        host.call_tool("swarm_blueprints", {"blueprint": "content-launch"}),
        host.call_tool("swarm_status", {"swarm_id": sid, "now": T1}),
        host.call_tool("swarm_tasks", {"swarm_id": sid, "now": T1}),
        host.call_tool("swarm_tick", {"swarm_id": sid, "now": T1}),
        host.call_tool("swarm_next", {"swarm_id": sid, "now": T1}),
        host.call_tool("swarm_claim", {"task_id": "angle", "agent": "a", "now": T1}),
        host.call_tool("swarm_submit", {"task_id": "angle", "agent": "a",
                                        "summary": "Audience: residents. Promise: one clear action.", "now": T2}),
        host.call_tool("swarm_note", {"swarm_id": sid, "text": "Launch note", "now": T2}),
        host.call_tool("swarm_notes", {"swarm_id": sid, "query": "launch"}),
        host.call_tool("swarm_report", {"swarm_id": sid, "now": T2}),
        host.call_tool("swarm_dashboard", {"swarm_id": sid, "now": T2}),
        host.call_tool("swarm_autopilot", {"swarm_id": sid, "action": "status", "now": T2}),
        host.call_tool("swarm_factory", {"spec": "Plan a book club", "use_llm": False, "now": T2}),
        host.call_tool("swarm_control", {"swarm_id": sid, "action": "pause", "now": T2}),
    ]
    for result in results:
        encoded = json.dumps(result, allow_nan=False)
        assert json.loads(encoded) == result
