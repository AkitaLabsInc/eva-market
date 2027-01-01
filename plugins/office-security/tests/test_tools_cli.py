"""Tool registration, CLI commands and error-shape checks."""

from __future__ import annotations

import copy
import hashlib
import re
import argparse

import pytest

from conftest import MON_0900, NOW, SITE, swipe, write_config
from hermes_sdk import CliResult, ToolError

EXPECTED_TOOLS = {
    "office_badge_swipe", "office_confirm_authority_call", "office_device_command", "office_door_event",
    "office_doors", "office_escalate_plan", "office_events", "office_import", "office_incident",
    "office_mode", "office_muster", "office_panic", "office_presence", "office_report", "office_site",
    "office_visitors",
}


def test_tools_are_registered_with_the_officesec_toolset(plugin_module):
    tools = plugin_module.plugin.tools
    assert {tool.name for tool in tools} == EXPECTED_TOOLS
    assert len(tools) == 16
    assert {tool.toolset for tool in tools} == {"officesec"}
    assert all(tool.name.startswith("office_") for tool in tools)


def test_cli_root_help(host):
    result = host.run_command("officesec", [])
    assert isinstance(result, CliResult) and result.status == 0
    assert "Usage: eva officesec" in result.text
    assert "swipe" in result.text and "confirm-call" in result.text


def test_cli_status_before_import_is_informative(host):
    result = host.run_command("officesec status", [])
    assert result.status == 0 and "office_import" in result.text


def test_cli_import_status_and_swipe(host, tmp_path):
    path = write_config(tmp_path)
    imported = host.run_command("officesec import", [str(path)])
    assert imported.status == 0
    assert "Imported Harbour House" in imported.text and "revision 1" in imported.text and "911" in imported.text

    status = host.run_command("officesec status", ["--now", NOW])
    assert status.status == 0
    assert "Harbour House" in status.text and "Mode: normal" in status.text

    allowed = host.run_command("officesec swipe", ["B-1001", "main", "--direction", "in", "--now", MON_0900])
    assert allowed.status == 0 and allowed.text.startswith("ALLOW Alice Example (B-1001) at Main Entrance [in]")
    assert "unlock issued" in allowed.text

    denied = host.run_command("officesec swipe", ["B-1005", "main", "--now", MON_0900])
    assert denied.status == 0 and denied.text.startswith("DENY Eve Expired (B-1005)")
    assert "expired" in denied.text


def test_cli_errors_return_status_one(host, tmp_path):
    missing = host.run_command("officesec import", [str(tmp_path / "absent.json")])
    assert missing.status == 1 and "not found" in missing.text
    unconfigured = host.run_command("officesec swipe", ["B-1001", "main", "--now", MON_0900])
    assert unconfigured.status == 1 and "No site configuration" in unconfigured.text
    # TestHost's argparse shim raises instead of exiting: an undeclared choice never reaches the handler.
    with pytest.raises(argparse.ArgumentError):
        host.run_command("officesec swipe", ["B-1001", "main", "--direction", "up"])


def test_cli_doors_presence_badges_and_events(host, tmp_path):
    host.run_command("officesec import", [str(write_config(tmp_path))])
    swipe(host, "B-1001", "main", when=MON_0900)

    doors = host.run_command("officesec doors", ["--now", MON_0900])
    assert doors.status == 0 and "Mode: normal" in doors.text
    assert "main (Main Entrance): unlocked" in doors.text
    assert "server (Server Room): locked" in doors.text

    sweep = host.run_command("officesec doors", ["--schedule-check", "--now", MON_0900])
    assert sweep.status == 0 and "Schedule check at 2027-01-04T14:00:00Z" in sweep.text
    assert "would_unlock" in sweep.text

    presence = host.run_command("officesec presence", [])
    assert presence.status == 0 and "On site: 1 (employee 1)" in presence.text
    assert "Alice Example" in presence.text

    badges = host.run_command("officesec badges", ["--status", "lost", "--now", NOW])
    assert badges.status == 0 and "Badges: 1" in badges.text and "B-1006" in badges.text

    changed = host.run_command("officesec badge-status", ["B-1001", "lost", "--note", "lost card", "--now", NOW])
    assert changed.status == 0 and "B-1001 (Alice Example): active -> lost" in changed.text

    added = host.run_command("officesec badge-add", ["Nora New", "--role", "contractor", "--now", NOW])
    assert added.status == 0 and "Enrolled R-0001: Nora New (contractor" in added.text

    events = host.run_command("officesec events", ["--kind", "access_allowed"])
    assert events.status == 0 and "Events: 1" in events.text and "access_allowed" in events.text


def test_cli_visitors_and_muster_flow(host, tmp_path):
    host.run_command("officesec import", [str(write_config(tmp_path))])
    added = host.run_command("officesec visitors", [
        "add", "--name", "Vera Visitor", "--host", "Alice Example", "--escort", "Alice Example",
        "--nda", "--now", NOW,
    ])
    assert added.status == 0 and "Added VIS-0001 for Vera Visitor" in added.text
    checked = host.run_command("officesec visitors", ["check-in", "VIS-0001", "--now", NOW])
    assert checked.status == 0 and "Checked in VIS-0001 (Vera Visitor); temp badge VIS-0001" in checked.text
    listed = host.run_command("officesec visitors", ["list", "--now", NOW])
    assert listed.status == 0 and "Visitors: 1" in listed.text and "Vera Visitor" in listed.text

    started = host.run_command("officesec muster", ["start", "--point", "MP-1", "--now", MON_0900])
    assert started.status == 0
    assert "Muster MUS-0001 — active" in started.text and "Front car park" in started.text
    assert "INCOMPLETE (1 missing)" in started.text and "Vera Visitor" in started.text
    marked = host.run_command("officesec muster", ["mark", "VIS-0001", "--now", MON_0900])
    assert marked.status == 0 and "Marked Vera Visitor (visitor)" in marked.text and "0 still missing" in marked.text
    status = host.run_command("officesec muster", ["status"])
    assert status.status == 0 and "COMPLETE" in status.text
    closed = host.run_command("officesec muster", ["close", "--by", "Warden", "--now", MON_0900])
    assert closed.status == 0 and "closed" in closed.text
    checked_out = host.run_command("officesec visitors", ["check-out", "VIS-0001", "--now", NOW])
    assert checked_out.status == 0 and "Checked out VIS-0001" in checked_out.text


def test_cli_mode_and_checklist(host, tmp_path):
    host.run_command("officesec import", [str(write_config(tmp_path))])
    mode = host.run_command("officesec mode", ["after_hours", "--by", "Warden", "--now", NOW])
    assert mode.status == 0 and "Mode normal -> after_hours" in mode.text and "4 door command(s)" in mode.text
    shown = host.run_command("officesec mode", [])
    assert shown.status == 0 and "Mode: after_hours" in shown.text and "after_hours" in shown.text

    failed = host.run_command("officesec checklist", ["--now", NOW])
    assert failed.status == 0 and "FAIL" in failed.text and "Lights were not attested" in failed.text
    passed = host.run_command("officesec checklist", ["--lights-off", "--now", NOW])
    assert passed.status == 0 and "PASS" in passed.text and "[ok] Lights off" in passed.text


def test_cli_panic_escalate_and_confirm_call(host, tmp_path):
    host.run_command("officesec import", [str(write_config(tmp_path))])
    panic = host.run_command("officesec panic", ["--kind", "duress", "--location", "Reception", "--note", "help", "--now", MON_0900])
    assert panic.status == 0
    assert "PANIC ALARM" in panic.text and "Reception" in panic.text
    match = re.search(r"Confirm token: ([0-9A-F]{8})", panic.text)
    assert match, panic.text
    token = match.group(1)

    confirmed = host.run_command("officesec confirm-call", [token, "--confirmed-by", "Alice Example"])
    assert confirmed.status == 0
    assert "Human-confirmed dial logged for police 911 by Alice Example" in confirmed.text
    assert "The plugin did not place the call" in confirmed.text

    bad = host.run_command("officesec confirm-call", ["NOTATOKEN", "--confirmed-by", "Alice Example"])
    assert bad.status == 1 and "Unknown confirmation token" in bad.text

    plan = host.run_command("officesec escalate", ["--kind", "fire", "--location", "Kitchen"])
    assert plan.status == 0 and "Escalation plan — fire -> fire (911)" in plan.text
    assert "Kathy Keyholder" in plan.text and "Confirm token:" in plan.text and "+135s call_emergency" in plan.text


def test_cli_incident_evidence_custody_and_reports(host, tmp_path):
    host.run_command("officesec import", [str(write_config(tmp_path))])
    evidence_file = tmp_path / "cctv-still.bin"
    evidence_file.write_bytes(b"cctv still bytes")
    digest = hashlib.sha256(b"cctv still bytes").hexdigest()

    opened = host.run_command("officesec incident", [
        "open", "--kind", "theft", "--title", "Phone missing", "--severity", "high", "--location", "Lobby",
        "--description", "Taken from the reception desk.", "--reported-by", "Alice Example", "--now", MON_0900,
    ])
    assert opened.status == 0
    assert "INC-0001: Phone missing — [high] open (theft)" in opened.text

    listing = host.run_command("officesec incident", ["list"])
    assert listing.status == 0 and "Incidents: 1" in listing.text

    evidence = host.run_command("officesec evidence-add", [
        "INC-0001", "CCTV still", "--kind", "photo", "--path", str(evidence_file),
        "--collected-by", "Alice Example", "--location", "Camera 3", "--now", MON_0900,
    ])
    assert evidence.status == 0 and "Evidence EV-0001 added to INC-0001" in evidence.text and digest in evidence.text

    custody = host.run_command("officesec custody", ["EV-0001", "Evidence Locker", "--by", "Alice Example"])
    assert custody.status == 0 and "custody now 2 step(s), latest to Evidence Locker" in custody.text

    updated = host.run_command("officesec incident", [
        "update", "INC-0001", "--status", "investigating", "--note", "reviewed camera 3", "--now", MON_0900,
    ])
    assert updated.status == 0 and "investigating" in updated.text and "reviewed camera 3" in updated.text

    closed = host.run_command("officesec incident", [
        "close", "INC-0001", "--resolution", "Laptop recovered", "--closed-by", "Alice Example", "--now", MON_0900,
    ])
    assert closed.status == 0 and "closed" in closed.text

    report = host.run_command("officesec report", ["--incident", "INC-0001", "--now", "2027-01-04T15:00:00Z"])
    assert report.status == 0 and report.text.startswith("# Security incident report — INC-0001")
    assert "Evidence Locker" in report.text and digest in report.text

    audit = host.run_command("officesec report", [
        "--since", "2027-01-04T13:00:00Z", "--until", "2027-01-04T15:00:00Z", "--now", "2027-01-04T15:00:00Z",
    ])
    assert audit.status == 0 and audit.text.startswith("# Security audit report — Harbour House")
    assert "Incidents: 1 opened" in audit.text

    unknown = host.run_command("officesec incident", ["get", "INC-404"])
    assert unknown.status == 1 and "Unknown incident" in unknown.text


def test_tool_error_details_are_scalars(host, tmp_path):
    bad = copy.deepcopy(SITE)
    bad["doors"].append({"id": "main", "name": "Duplicate"})
    path = write_config(tmp_path, bad, "bad.json")
    error = host.call_tool("office_import", {"path": str(path), "now": NOW})
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "invalid_config"
    assert error.details["errors"] >= 1
    assert all(isinstance(value, (str, int, float, bool)) or value is None for value in error.details.values())