"""Incidents, evidence hashing, chain of custody and Markdown reports."""

from __future__ import annotations

import hashlib

import pytest

from conftest import MON_0900, NOW, SITE, import_site, swipe
from hermes_sdk import ToolError
from hermes_sdk.testing import FakePolicy


def _open(host, *, when=MON_0900, **overrides):
    args = {
        "action": "open", "kind": "intrusion", "title": "Rear door propped", "severity": "high",
        "location": "Loading dock", "description": "Door propped open with a crate.",
        "reported_by": "Alice Example", "now": when,
    }
    args.update(overrides)
    return host.call_tool("office_incident", args)


def test_open_incident_returns_record_and_initial_timeline(loaded):
    opened = _open(loaded)
    assert opened["id"] == "INC-0001" and opened["status"] == "open"
    assert opened["severity"] == "high" and opened["kind"] == "intrusion"
    assert opened["title"] == "Rear door propped" and opened["location"] == "Loading dock"
    assert opened["opened_at"] == MON_0900 and opened["closed_at"] is None
    assert opened["timeline"] == [{
        "ts": MON_0900, "actor": "Alice Example", "kind": "opened",
        "text": "Door propped open with a crate.",
    }]
    assert opened["evidence"] == []
    events = loaded.call_tool("office_events", {"kind": "incident_opened"})
    assert events["count"] == 1
    assert events["events"][0]["detail"]["incident_id"] == "INC-0001"
    assert events["events"][0]["detail"]["severity"] == "high"


def test_open_incident_defaults_title_and_severity(loaded):
    opened = loaded.call_tool("office_incident", {"action": "open", "kind": "door_forced", "now": MON_0900})
    assert opened["title"] == "Door Forced incident" and opened["severity"] == "medium"
    assert opened["reported_by"] is None
    # The timeline entry falls back to the headline when no description was given.
    assert opened["timeline"][0]["text"] == "Door Forced incident"


def test_update_incident_status_severity_and_note(loaded):
    _open(loaded)
    updated = loaded.call_tool("office_incident", {
        "action": "update", "incident_id": "INC-0001", "status": "investigating", "severity": "critical",
        "note": "Reviewed camera 3.", "actor": "Alice Example", "now": "2027-01-04T14:01:00Z",
    })
    assert updated["status"] == "investigating" and updated["severity"] == "critical"
    assert updated["updated_at"] == "2027-01-04T14:01:00Z"
    kinds = [entry["kind"] for entry in updated["timeline"]]
    assert kinds == ["opened", "status", "severity", "note"]
    assert updated["timeline"][-1] == {
        "ts": "2027-01-04T14:01:00Z", "actor": "Alice Example", "kind": "note", "text": "Reviewed camera 3.",
    }
    assert updated["timeline"][1]["text"] == "Status: open -> investigating"
    assert loaded.call_tool("office_events", {"kind": "incident_updated"})["count"] == 1


def test_update_requires_a_change(loaded):
    _open(loaded)
    result = loaded.call_tool("office_incident", {"action": "update", "incident_id": "INC-0001", "now": MON_0900})
    assert isinstance(result, ToolError) and result.details["reason"] == "invalid_input"
    bad_status = loaded.call_tool("office_incident", {
        "action": "update", "incident_id": "INC-0001", "status": "closed", "now": MON_0900,
    })
    assert isinstance(bad_status, ToolError) and bad_status.details["reason"] == "invalid_input"


def test_close_incident_and_closing_blocks_further_updates(loaded):
    _open(loaded)
    closed = loaded.call_tool("office_incident", {
        "action": "close", "incident_id": "INC-0001", "resolution": "Crate removed; door secured.",
        "closed_by": "Alice Example", "now": "2027-01-04T14:30:00Z",
    })
    assert closed["status"] == "closed" and closed["closed_at"] == "2027-01-04T14:30:00Z"
    assert closed["resolution"] == "Crate removed; door secured." and closed["closed_by"] == "Alice Example"
    assert closed["timeline"][-1]["kind"] == "closed"
    assert loaded.call_tool("office_events", {"kind": "incident_closed"})["count"] == 1
    update = loaded.call_tool("office_incident", {
        "action": "update", "incident_id": "INC-0001", "note": "late note", "now": MON_0900,
    })
    assert isinstance(update, ToolError) and update.details["reason"] == "incident_closed"
    again = loaded.call_tool("office_incident", {"action": "close", "incident_id": "INC-0001", "now": MON_0900})
    assert isinstance(again, ToolError) and again.details["reason"] == "incident_closed"


def test_incident_unknown_and_list_filtering(loaded):
    unknown = loaded.call_tool("office_incident", {"action": "get", "incident_id": "INC-9999"})
    assert isinstance(unknown, ToolError) and unknown.details["reason"] == "unknown_incident"
    _open(loaded)
    _open(loaded, kind="theft", title="Phone missing", severity="low", when="2027-01-04T15:00:00Z")
    listing = loaded.call_tool("office_incident", {"action": "list"})
    assert listing["count"] == 2
    assert {item["id"] for item in listing["incidents"]} == {"INC-0001", "INC-0002"}
    loaded.call_tool("office_incident", {
        "action": "update", "incident_id": "INC-0002", "status": "contained", "now": "2027-01-04T15:30:00Z",
    })
    contained = loaded.call_tool("office_incident", {"action": "list", "status": "contained"})
    assert [item["id"] for item in contained["incidents"]] == ["INC-0002"]
    one = loaded.call_tool("office_incident", {"action": "get", "incident_id": "INC-0001"})
    assert "timeline" in one and "evidence" in one
    timeline = loaded.call_tool("office_incident", {"action": "timeline", "incident_id": "INC-0001"})
    assert timeline["count"] == 1 and timeline["incident_id"] == "INC-0001"


def test_evidence_is_hashed_and_starts_a_custody_chain(loaded, tmp_path):
    _open(loaded)
    evidence_file = tmp_path / "camera-3-still.png"
    payload = b"fake camera still bytes for hashing"
    evidence_file.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    added = loaded.call_tool("office_incident", {
        "action": "evidence", "incident_id": "INC-0001", "description": "Camera 3 still",
        "evidence_kind": "photo", "path": str(evidence_file), "collected_by": "Alice Example",
        "location": "Camera 3", "note": "exported from NVR", "now": "2027-01-04T14:05:00Z",
    })
    assert added["id"] == "EV-0001" and added["incident_id"] == "INC-0001"
    assert added["sha256"] == digest and added["size_bytes"] == len(payload)
    assert added["path"] == str(evidence_file) and added["kind"] == "photo"
    assert added["collected_by"] == "Alice Example" and added["collected_at"] == "2027-01-04T14:05:00Z"
    assert added["custody"] == [{
        "at": "2027-01-04T14:05:00Z", "by": "Alice Example", "action": "collected", "note": "exported from NVR",
    }]
    incident = loaded.call_tool("office_incident", {"action": "get", "incident_id": "INC-0001"})
    assert len(incident["evidence"]) == 1 and incident["evidence"][0]["id"] == "EV-0001"
    assert incident["timeline"][-1]["kind"] == "evidence"
    assert "EV-0001" in incident["timeline"][-1]["text"]
    events = loaded.call_tool("office_events", {"kind": "evidence_added"})
    assert events["count"] == 1 and events["events"][0]["detail"]["sha256"] == digest


def test_evidence_custody_transfer_appends_chain(loaded, tmp_path):
    _open(loaded)
    evidence_file = tmp_path / "log.txt"
    evidence_file.write_text("door log export", encoding="utf-8")
    loaded.call_tool("office_incident", {
        "action": "evidence", "incident_id": "INC-0001", "description": "Door log export",
        "evidence_kind": "log", "path": str(evidence_file), "collected_by": "Alice Example", "now": MON_0900,
    })
    transferred = loaded.call_tool("office_incident", {
        "action": "custody", "evidence_id": "EV-0001", "custodian": "Evidence Locker",
        "actor": "Alice Example", "note": "Handed to reception safe", "now": "2027-01-04T14:10:00Z",
    })
    assert len(transferred["custody"]) == 2
    assert transferred["custody"][1] == {
        "at": "2027-01-04T14:10:00Z", "by": "Alice Example", "action": "transferred",
        "to": "Evidence Locker", "note": "Handed to reception safe",
    }
    assert loaded.call_tool("office_events", {"kind": "evidence_custody"})["count"] == 1
    incident = loaded.call_tool("office_incident", {"action": "get", "incident_id": "INC-0001"})
    assert incident["timeline"][-1]["kind"] == "custody"
    assert "Evidence Locker" in incident["timeline"][-1]["text"]


def test_evidence_and_custody_errors(loaded, tmp_path):
    _open(loaded)
    missing = loaded.call_tool("office_incident", {
        "action": "evidence", "incident_id": "INC-0001", "description": "x",
        "path": str(tmp_path / "nope.bin"), "now": MON_0900,
    })
    assert isinstance(missing, ToolError) and missing.details["reason"] == "evidence_missing"
    no_desc = loaded.call_tool("office_incident", {
        "action": "evidence", "incident_id": "INC-0001", "now": MON_0900,
    })
    assert isinstance(no_desc, ToolError) and no_desc.details["reason"] == "invalid_input"
    bad_kind = loaded.call_tool("office_incident", {
        "action": "evidence", "incident_id": "INC-0001", "description": "x", "evidence_kind": "smell",
        "now": MON_0900,
    })
    assert isinstance(bad_kind, ToolError) and bad_kind.details["reason"] == "invalid_input"
    unknown_incident = loaded.call_tool("office_incident", {
        "action": "evidence", "incident_id": "INC-9999", "description": "x", "now": MON_0900,
    })
    assert isinstance(unknown_incident, ToolError) and unknown_incident.details["reason"] == "unknown_incident"
    unknown_evidence = loaded.call_tool("office_incident", {
        "action": "custody", "evidence_id": "EV-9999", "custodian": "Someone", "now": MON_0900,
    })
    assert isinstance(unknown_evidence, ToolError) and unknown_evidence.details["reason"] == "unknown_evidence"
    no_custodian = loaded.call_tool("office_incident", {
        "action": "custody", "evidence_id": "EV-0001", "now": MON_0900,
    })
    assert isinstance(no_custodian, ToolError) and no_custodian.details["reason"] == "invalid_input"


def test_evidence_path_respects_eva_read_policy(make_host, tmp_path):
    evidence_file = tmp_path / "secret-evidence.txt"
    evidence_file.write_text("not for the plugin", encoding="utf-8")
    host = make_host(policy=FakePolicy(denied_reads={str(evidence_file)}))
    import_site(host, tmp_path)
    _open(host)
    out = host.call_tool("office_incident", {
        "action": "evidence", "incident_id": "INC-0001", "description": "Restricted file",
        "path": str(evidence_file), "now": MON_0900,
    })
    assert isinstance(out, ToolError) and out.details["reason"] == "read_denied"
    incident = host.call_tool("office_incident", {"action": "get", "incident_id": "INC-0001"})
    assert incident["evidence"] == []


def test_evidence_can_still_be_added_after_closing(loaded, tmp_path):
    _open(loaded)
    loaded.call_tool("office_incident", {
        "action": "close", "incident_id": "INC-0001", "resolution": "done", "now": "2027-01-04T14:30:00Z",
    })
    evidence_file = tmp_path / "late.txt"
    evidence_file.write_text("found later", encoding="utf-8")
    added = loaded.call_tool("office_incident", {
        "action": "evidence", "incident_id": "INC-0001", "description": "Late find",
        "path": str(evidence_file), "collected_by": "Bob Example", "now": "2027-01-04T15:00:00Z",
    })
    assert added["id"] == "EV-0001" and added["sha256"] == hashlib.sha256(b"found later").hexdigest()


def test_incident_report_markdown_contains_timeline_and_custody(loaded, tmp_path):
    _open(loaded)
    evidence_file = tmp_path / "camera-3-still.png"
    payload = b"camera still payload"
    evidence_file.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    loaded.call_tool("office_incident", {
        "action": "evidence", "incident_id": "INC-0001", "description": "Camera 3 still",
        "evidence_kind": "photo", "path": str(evidence_file), "collected_by": "Alice Example",
        "location": "Camera 3", "note": "NVR export", "now": "2027-01-04T14:05:00Z",
    })
    loaded.call_tool("office_incident", {
        "action": "custody", "evidence_id": "EV-0001", "custodian": "Evidence Locker",
        "actor": "Alice Example", "note": "safe", "now": "2027-01-04T14:10:00Z",
    })
    loaded.call_tool("office_incident", {
        "action": "close", "incident_id": "INC-0001", "resolution": "Crate removed; door secured.",
        "closed_by": "Alice Example", "now": "2027-01-04T14:30:00Z",
    })
    report = loaded.call_tool("office_report", {
        "incident_id": "INC-0001", "now": "2027-01-04T15:00:00Z",
    })
    assert report["kind"] == "incident" and report["incident_id"] == "INC-0001"
    md = report["markdown"]
    assert md.startswith("# Security incident report — INC-0001")
    assert "**Site:** Harbour House — 12 Quay Street, Testville" in md
    assert "**Status:** closed" in md and "**Severity:** high" in md
    assert "Door propped open with a crate." in md
    assert "## Timeline (UTC)" in md and "| 2027-01-04T14:00:00Z | Alice Example | opened |" in md
    assert "## Resolution" in md and "Crate removed; door secured." in md
    assert "## Evidence and chain of custody" in md
    assert "### EV-0001 — Camera 3 still" in md
    assert f"**SHA-256:** `{digest}`" in md
    assert "**Collected:** 2027-01-04T14:05:00Z by Alice Example at Camera 3" in md
    assert "| 2027-01-04T14:05:00Z | Alice Example | collected | — | NVR export |" in md
    assert "| 2027-01-04T14:10:00Z | Alice Example | transferred | Evidence Locker | safe |" in md
    assert "not legal advice" in md


def test_audit_report_counts_and_custody(loaded, tmp_path):
    swipe(loaded, "B-1001", "main", when="2027-01-04T14:00:00Z")           # allowed, unlocks 5s
    swipe(loaded, "B-1005", "main", when="2027-01-04T14:00:03Z")           # denied: expired
    swipe(loaded, "B-9999", "main", when="2027-01-04T14:00:04Z")           # denied: unknown_badge
    loaded.call_tool("office_door_event", {"door": "main", "event": "forced", "now": "2027-01-04T14:00:10Z"})
    loaded.call_tool("office_mode", {"action": "set", "mode": "after_hours", "now": "2027-01-04T14:00:20Z"})
    visitor = loaded.call_tool("office_visitors", {
        "action": "add", "name": "Vince Visitor", "host": "Alice Example", "escort": "Alice Example",
        "nda": True, "now": "2027-01-04T14:00:30Z",
    })
    loaded.call_tool("office_visitors", {
        "action": "check_in", "visitor_id": visitor["id"], "now": "2027-01-04T14:00:40Z",
    })
    _open(loaded, when="2027-01-04T14:01:00Z")
    evidence_file = tmp_path / "still.bin"
    evidence_file.write_bytes(b"still bytes")
    digest = hashlib.sha256(b"still bytes").hexdigest()
    loaded.call_tool("office_incident", {
        "action": "evidence", "incident_id": "INC-0001", "description": "Still frame",
        "path": str(evidence_file), "collected_by": "Alice Example", "now": "2027-01-04T14:02:00Z",
    })
    report = loaded.call_tool("office_report", {
        "since": "2027-01-04T13:00:00Z", "until": "2027-01-04T15:00:00Z", "now": "2027-01-04T15:00:00Z",
    })
    assert report["kind"] == "audit" and report["site"] == "Harbour House"
    counts = report["counts"]
    assert counts["access_allowed"] == 1 and counts["access_denied"] == 2
    assert counts["denied_by_reason"] == {"expired": 1, "unknown_badge": 1}
    assert counts["door_events"] == {"forced": 1}
    assert counts["alarms_raised"] == 1 and counts["active_alarms"] == 1
    assert counts["mode_changes"] == 1
    assert counts["visitors_added"] == 1 and counts["visitors_checked_in"] == 1
    assert counts["incidents_opened"] == 1 and counts["evidence_added"] == 1
    assert counts["panics"] == 0 and counts["authority_calls_confirmed"] == 0
    assert report["evidence_in_period"] == ["EV-0001"]
    md = report["markdown"]
    assert md.startswith("# Security audit report — Harbour House")
    assert "Access decisions: 1 allowed, 2 denied" in md
    assert "| expired | 1 |" in md and "| unknown_badge | 1 |" in md
    assert "| forced | 1 |" in md
    assert "| INC-0001 | 2027-01-04T14:01:00Z | intrusion | high | Rear door propped |" in md
    assert "### EV-0001 — Still frame (incident INC-0001)" in md
    assert f"**SHA-256:** `{digest}`" in md
    assert "**Custody steps:** 1" in md


def test_audit_report_default_window_and_invalid_range(loaded):
    default = loaded.call_tool("office_report", {"now": "2027-01-04T15:00:00Z"})
    assert default["kind"] == "audit"
    assert default["since"] == "2027-01-03T15:00:00Z" and default["until"] == "2027-01-04T15:00:00Z"
    bad = loaded.call_tool("office_report", {
        "since": "2027-01-05T00:00:00Z", "until": "2027-01-04T00:00:00Z", "now": "2027-01-05T01:00:00Z",
    })
    assert isinstance(bad, ToolError) and bad.details["reason"] == "invalid_input"
    unknown = loaded.call_tool("office_report", {"incident_id": "INC-404", "now": NOW})
    assert isinstance(unknown, ToolError) and unknown.details["reason"] == "unknown_incident"