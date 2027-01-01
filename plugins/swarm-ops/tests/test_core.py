"""Core state machine: create, status, tasks, claim/leases, tick, submit, verify, control."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakePolicy
from hermes_sdk.tools import ArgumentError

from conftest import T0, T1, T2, T3, T4, T5, create_swarm, submodule, work


def _error(result) -> ToolError:
    assert isinstance(result, ToolError), result
    return result


# ── create / status / tasks ──────────────────────────────────────────────────


def test_create_marks_initial_ready_tasks(host, swarm):
    status = host.call_tool("swarm_status", {"swarm_id": swarm, "now": T0})
    assert status["state"] == "active"
    assert status["counts"] == {
        "pending": 4, "ready": 1, "claimed": 0, "done": 0, "failed": 0, "blocked": 0,
        "dead_letter": 0, "total": 5,
    }
    assert [item["task_id"] for item in status["ready"]] == ["frame"]
    assert status["progress"] == {"done": 0, "total": 5, "percent": 0}
    assert status["budget"]["max_llm_calls"] == 16
    assert status["budget"]["halted"] is False
    assert status["autopilot"] == {"enabled": False, "minutes": None, "job_id": None, "schedule": None}
    assert status["blockers"] == {"blocked": [], "blocked_detail": [], "failed": [], "dead_letter": [],
                                  "escalations": []}


def test_status_reports_recent_events_newest_first(host, swarm):
    host.call_tool("swarm_control", {"swarm_id": swarm, "action": "pause", "note": "break", "now": T1})
    status = host.call_tool("swarm_status", {"swarm_id": swarm, "now": T1, "event_limit": 5})
    kinds = [event["kind"] for event in status["recent_events"]]
    assert kinds[:3] == ["swarm_paused", "task_ready", "swarm_created"]
    first = status["recent_events"][2]
    assert first["seq"] == 1 and first["detail"]["blueprint"] == "research-sprint"
    assert len(first["hash"]) == 64
    assert status["recent_events"][0]["detail"] == {"note": "break"}
    assert host.call_tool("swarm_status", {"swarm_id": swarm, "now": T1})["recent_events"][0]["actor"] == "orchestrator"


def test_tasks_filter_by_status_and_role_and_expose_fields(host, swarm):
    work(host, "frame", "lead", "Scope: research questions listed", at=T1)
    done = host.call_tool("swarm_tasks", {"swarm_id": swarm, "status": "done", "now": T2})
    assert done["count"] == 1 and done["total"] == 1
    task = done["tasks"][0]
    assert task["task_id"] == "frame" and task["status"] == "done"
    assert task["depends_on"] == [] and task["acceptance"] == ["contains: questions"]
    assert task["claimed_by"] is None and task["attempts"] == 1 and task["max_attempts"] == 3
    assert task["summary"] == "Scope: research questions listed" and task["verdict"] == "pass"

    scout = host.call_tool("swarm_tasks", {"swarm_id": swarm, "role": "scout", "now": T2})
    assert [item["task_id"] for item in scout["tasks"]] == ["gather"]
    assert scout["tasks"][0]["status"] == "ready" and scout["tasks"][0]["depends_on"] == ["frame"]
    everything = host.call_tool("swarm_tasks", {"swarm_id": swarm, "status": "all", "limit": 2, "now": T2})
    assert everything["count"] == 2 and everything["total"] == 5
    error = _error(host.call_tool("swarm_tasks", {"swarm_id": swarm, "status": "bogus", "now": T2}))
    assert error.details["reason"] == "validation_error"


# ── claim / next / leases ────────────────────────────────────────────────────


def test_claim_returns_brief_and_sets_lease(host, swarm):
    result = host.call_tool("swarm_claim", {
        "task_id": "frame", "agent": "lead", "lease_seconds": 600, "now": T2,
    })
    assert result["status"] == "claimed" and result["attempt"] == 1
    assert result["lease_seconds"] == 600 and result["lease_until"] == "2027-01-04T09:12:00Z"
    brief = result["brief"]
    assert brief["task_id"] == "frame" and brief["role"] == "lead" and brief["priority"] == "high"
    assert brief["acceptance"] == ["contains: questions"]
    assert brief["time_budget"]["lease_seconds"] == 600 and brief["time_budget"]["suggested_minutes"] == 10
    assert brief["time_budget"]["swarm_minutes_remaining"] == 178.0
    assert "the research question" in brief["description"] or "decision maker" in brief["description"]

    again = _error(host.call_tool("swarm_claim", {"task_id": "frame", "agent": "other", "now": T2}))
    assert again.details["reason"] == "invalid_state" and again.details["claimed_by"] == "lead"
    assert "already claimed" in again.message

    status = host.call_tool("swarm_status", {"swarm_id": swarm, "now": T2})
    assert status["claimed"][0]["task_id"] == "frame" and status["claimed"][0]["lease_expired"] is False
    assert status["counts"]["claimed"] == 1 and status["counts"]["ready"] == 0


def test_claim_rejects_not_ready_blocked_and_unknown(host, swarm):
    error = _error(host.call_tool("swarm_claim", {"task_id": "gather", "agent": "scout", "now": T1}))
    assert error.details["reason"] == "invalid_state" and error.details["waiting_on"] == "frame"
    assert "not ready" in error.message
    error = _error(host.call_tool("swarm_claim", {"task_id": "nope", "agent": "a", "now": T1}))
    assert error.details["reason"] == "not_found"
    error = _error(host.call_tool("swarm_claim", {"task_id": "frame", "agent": " ", "now": T1}))
    assert error.details["reason"] == "invalid_input"
    with pytest.raises(ArgumentError):
        host.call_tool("swarm_claim", {"task_id": "frame", "agent": "a", "lease_seconds": 0, "now": T1})


def test_claim_accepts_pending_task_with_dependencies_done(host, swarm):
    work(host, "frame", "lead", "Research questions ready", at=T1)
    db = submodule("db")
    with db.session(host.services.data_dir) as conn:  # simulate a task left pending by hand
        conn.execute("UPDATE tasks SET status = 'pending' WHERE swarm_id = ? AND id = 'gather'", (swarm,))
    claimed = host.call_tool("swarm_claim", {"task_id": "gather", "agent": "scout", "now": T2})
    assert claimed["status"] == "claimed" and claimed["brief"]["dependency_results"][0]["task_id"] == "frame"


def test_next_brief_includes_dependency_results_notes_and_hint(host, swarm):
    work(host, "frame", "lead", "Research questions listed", at=T1, evidence=["scope note"])
    host.call_tool("swarm_note", {"swarm_id": swarm, "text": "Council wants cost per household",
                                  "task_id": "gather", "tags": ["scope"], "now": T2})
    host.call_tool("swarm_note", {"swarm_id": swarm, "text": "Tagged note for gather", "tags": ["gather"],
                                  "now": T2})
    host.call_tool("swarm_note", {"swarm_id": swarm, "text": "Unrelated note", "now": T2})
    result = host.call_tool("swarm_next", {"swarm_id": swarm, "now": T2, "lease_seconds": 300})
    assert result["count"] == 1 and result["total_ready"] == 1 and result["paused"] is False
    brief = result["tasks"][0]
    assert brief["task_id"] == "gather" and brief["role"] == "scout"
    assert brief["claim_hint"] == "swarm_claim task_id=gather agent=<agent> lease_seconds=300"
    assert brief["time_budget"]["lease_seconds"] == 300 and brief["time_budget"]["lease_until"] is None
    dep = brief["dependency_results"][0]
    assert dep["task_id"] == "frame" and dep["status"] == "done"
    assert dep["summary"] == "Research questions listed" and dep["evidence"] == ["scope note"]
    assert sorted(note["text"] for note in brief["notes"]) == [
        "Council wants cost per household", "Tagged note for gather",
    ]
    assert brief["acceptance"] == ["requires-evidence", "min-evidence:3"]

    other_role = host.call_tool("swarm_next", {"swarm_id": swarm, "role": "scribe", "now": T2})
    assert other_role["count"] == 0 and other_role["total_ready"] == 1


def test_lease_expiry_recycled_by_tick_keeping_attempts(host, swarm):
    host.call_tool("swarm_claim", {"task_id": "frame", "agent": "lead", "lease_seconds": 60, "now": T1})
    tick = host.call_tool("swarm_tick", {"swarm_id": swarm, "now": T3, "use_llm": False})
    assert [item["task_id"] for item in tick["lease_expired"]] == ["frame"]
    assert tick["newly_ready"] == ["frame"] and tick["llm"]["reason"] == "disabled"
    assert [item["task_id"] for item in tick["ready"]] == ["frame"]
    task = host.call_tool("swarm_tasks", {"swarm_id": swarm, "now": T3})["tasks"][0]
    assert task["status"] == "ready" and task["attempts"] == 1 and task["claimed_by"] is None
    events = [event["kind"] for event in host.call_tool("swarm_status", {"swarm_id": swarm, "now": T3})["recent_events"]]
    assert events[:2] == ["task_ready", "lease_expired"]

    reclaimed = host.call_tool("swarm_claim", {"task_id": "frame", "agent": "lead", "now": T4})
    assert reclaimed["attempt"] == 2 and reclaimed["recycled"] == []


def test_claim_recycles_expired_lease_before_checking_status(host, swarm):
    host.call_tool("swarm_claim", {"task_id": "frame", "agent": "lead", "lease_seconds": 60, "now": T1})
    reclaimed = host.call_tool("swarm_claim", {"task_id": "frame", "agent": "second", "now": T3})
    assert reclaimed["status"] == "claimed" and reclaimed["attempt"] == 2
    assert reclaimed["recycled"] == ["frame"] and reclaimed["claimed_by"] == "second"


# ── submit / acceptance ──────────────────────────────────────────────────────


def test_submit_pass_marks_done_and_unblocks_dependents(host, swarm):
    host.call_tool("swarm_claim", {"task_id": "frame", "agent": "lead", "now": T1})
    result = host.call_tool("swarm_submit", {
        "task_id": "frame", "agent": "lead", "summary": "Scope and key questions agreed",
        "evidence": ["kickoff notes"], "now": T2,
    })
    assert result["verdict"] == "pass" and result["status"] == "done" and result["attempts"] == 1
    assert result["unblocked"] == ["gather"] and result["escalations"] == []
    assert result["checks"] == [{"criterion": "contains: questions", "kind": "contains", "ok": True,
                                 "detail": "found 'questions' in the summary/evidence/artifacts"}]
    assert result["llm"]["used"] is False and result["llm"]["reason"] in ("unavailable", "llm_off")
    status = host.call_tool("swarm_status", {"swarm_id": swarm, "now": T2})
    assert status["counts"]["done"] == 1 and status["counts"]["ready"] == 1
    assert [item["task_id"] for item in status["ready"]] == ["gather"]
    task = host.call_tool("swarm_tasks", {"swarm_id": swarm, "status": "done", "now": T2})["tasks"][0]
    assert task["summary"] == "Scope and key questions agreed" and task["verdict"] == "pass"
    events = [event["kind"] for event in status["recent_events"]]
    assert events[:3] == ["task_ready", "task_done", "task_claimed"]


def test_submit_requires_claim_owner_and_summary(host, swarm):
    error = _error(host.call_tool("swarm_submit", {"task_id": "frame", "agent": "lead", "summary": "x", "now": T1}))
    assert error.details["reason"] == "invalid_state" and error.details["status"] == "ready"
    host.call_tool("swarm_claim", {"task_id": "frame", "agent": "lead", "now": T1})
    error = _error(host.call_tool("swarm_submit", {"task_id": "frame", "agent": "other", "summary": "x", "now": T1}))
    assert error.details["reason"] == "invalid_state" and error.details["cause"] == "not_claimed_by_agent"
    error = _error(host.call_tool("swarm_submit", {"task_id": "frame", "agent": "lead", "summary": "  ", "now": T1}))
    assert error.details["reason"] == "validation_error"
    error = _error(host.call_tool("swarm_submit", {"task_id": "frame", "agent": " ", "summary": "x", "now": T1}))
    assert error.details["reason"] == "invalid_input"


def test_submit_after_lease_expiry_recycles_task_and_refuses(host, swarm):
    host.call_tool("swarm_claim", {"task_id": "frame", "agent": "lead", "lease_seconds": 30, "now": T2})
    error = _error(host.call_tool("swarm_submit", {
        "task_id": "frame", "agent": "lead", "summary": "Research questions done", "now": T3,
    }))
    assert error.details["reason"] == "invalid_state" and error.details["cause"] == "lease_expired"
    assert "claim it again" in error.message
    task = host.call_tool("swarm_tasks", {"swarm_id": swarm, "now": T3})["tasks"][0]
    assert task["status"] == "pending" and task["attempts"] == 1
    assert task["claimed_by"] is None and task["lease_until"] is None
    again = work(host, "frame", "lead", "Research questions done", at=T4, now=T4)
    assert again["verdict"] == "pass" and again["attempts"] == 2


def test_rework_then_dead_letter_blocks_dependents_and_escalates(host, support_swarm):
    sid = support_swarm
    first = work(host, "triage", "lead", "sorted things out", at=T1)
    assert first["verdict"] == "rework" and first["status"] == "pending" and first["attempts"] == 1
    assert first["reasons"] == [
        "acceptance criterion not met: contains: severity (missing 'severity' in the summary/evidence/artifacts)"
    ]
    assert first["llm"] == {"used": False, "reason": "deterministic_failed"}

    tick = host.call_tool("swarm_tick", {"swarm_id": sid, "now": T2, "use_llm": False})
    assert tick["newly_ready"] == ["triage"]
    second = work(host, "triage", "lead", "still no keyword", at=T2, now=T2)
    assert second["verdict"] == "rework" and second["status"] == "dead_letter"
    assert second["attempts"] == 2 and second["max_attempts"] == 2
    assert second["escalations"] == [{
        "task_id": "triage", "title": "Triage the queue", "role": "lead", "attempts": 2,
        "max_attempts": 2, "verdict": "rework", "reasons": second["reasons"],
    }]
    assert isinstance(second["decision_id"], int) and second["unblocked"] == []
    assert "dead_letter" in second["next"]

    status = host.call_tool("swarm_status", {"swarm_id": sid, "now": T2})
    assert status["blockers"]["dead_letter"] == ["triage"]
    assert status["blockers"]["blocked"] == ["reply"]
    assert status["blockers"]["blocked_detail"] == [{"task_id": "reply", "waiting_on": ["triage"]}]
    assert status["blockers"]["escalations"][0]["task_id"] == "triage"
    assert status["counts"]["dead_letter"] == 1 and status["counts"]["blocked"] == 1

    tick = host.call_tool("swarm_tick", {"swarm_id": sid, "now": T3, "use_llm": False})
    assert tick["newly_ready"] == [] and tick["newly_blocked"] == []
    error = _error(host.call_tool("swarm_claim", {"task_id": "triage", "agent": "lead", "now": T3}))
    assert error.details["reason"] == "invalid_state" and error.details["cause"] == "task_dead_letter"
    error = _error(host.call_tool("swarm_claim", {"task_id": "reply", "agent": "agent", "now": T3}))
    assert error.details["reason"] == "invalid_state" and error.details["cause"] == "blocked"
    assert error.details["blocked_by"] == "triage"

    report = host.call_tool("swarm_report", {"swarm_id": sid, "now": T3})
    assert "**escalation**" in report["markdown"] and "Dead letter: triage" in "\n".join(report["risks"])


def test_per_task_max_attempts_override_is_honoured(host, support_swarm):
    sid = support_swarm
    work(host, "triage", "lead", "severity high", at=T1)
    reply = host.call_tool("swarm_tasks", {"swarm_id": sid, "role": "agent", "now": T1})["tasks"][0]
    assert reply["task_id"] == "reply" and reply["max_attempts"] == 4
    outcomes = []
    for attempt in range(1, 5):
        claimed = host.call_tool("swarm_claim", {"task_id": "reply", "agent": "agent", "now": T2})
        assert claimed["attempt"] == attempt
        submitted = host.call_tool("swarm_submit", {
            "task_id": "reply", "agent": "agent", "summary": "no criteria met", "now": T2,
        })
        outcomes.append((submitted["verdict"], submitted["status"], submitted["attempts"]))
    assert outcomes == [("rework", "pending", 1), ("rework", "pending", 2), ("rework", "pending", 3),
                        ("rework", "dead_letter", 4)]


def test_deterministic_criteria_checks_all_kinds(host, support_swarm):
    sid = support_swarm
    work(host, "triage", "lead", "severity high", at=T1)
    first = work(host, "reply", "agent", "handled the ticket", evidence=["one citation"], at=T2)
    by_criterion = {check["criterion"]: check for check in first["checks"]}
    assert set(by_criterion) == {"requires-evidence", "min-evidence:2", "contains: reply"}
    assert by_criterion["requires-evidence"]["ok"] is True and by_criterion["requires-evidence"]["kind"] == "requires-evidence"
    assert by_criterion["min-evidence:2"]["ok"] is False and "1 evidence item(s), need 2" in by_criterion["min-evidence:2"]["detail"]
    assert by_criterion["contains: reply"]["ok"] is False and by_criterion["contains: reply"]["kind"] == "contains"
    assert len(first["reasons"]) == 2 and first["status"] == "pending"

    second = work(host, "reply", "agent", "Sent the reply with citations", evidence=["e1", "e2"],
                  artifacts=["draft text"], at=T3)
    assert second["verdict"] == "pass" and second["status"] == "done"
    assert all(check["ok"] for check in second["checks"])
    assert second["unblocked"] == ["review"]

    unit = submodule("core")
    checks = unit.evaluate_criteria(
        ["Be excellent", "contains: done", "min-evidence:x", "contains:"],
        summary="", artifacts=[{"type": "text", "text": "DONE and dusted"}], evidence=[],
    )
    assert checks[0] == {"criterion": "Be excellent", "kind": "advisory", "ok": True,
                         "detail": "not a deterministic check; left to the reviewer"}
    assert checks[1]["ok"] is True
    assert checks[2]["ok"] is False and "needs a number" in checks[2]["detail"]
    assert checks[3]["ok"] is False and "needs text" in checks[3]["detail"]


def test_submit_hashes_artifact_files_and_respects_read_policy(make_host_fixture, tmp_path):
    artifact = tmp_path / "report.txt"
    artifact.write_text("compost pilot report", encoding="utf-8")
    digest = hashlib.sha256(b"compost pilot report").hexdigest()

    host = make_host_fixture()
    host.__enter__()
    sid = create_swarm(host, "research-sprint")
    host.call_tool("swarm_claim", {"task_id": "frame", "agent": "lead", "now": T1})
    result = host.call_tool("swarm_submit", {
        "task_id": "frame", "agent": "lead", "summary": "Research questions listed",
        "artifacts": [str(artifact), "inline note text", str(tmp_path / "missing.txt")], "now": T2,
    })
    assert result["verdict"] == "pass"
    hashed, inline, missing = result["artifacts"]
    assert hashed == {"type": "file", "path": str(artifact.resolve()), "sha256": digest, "size": 20}
    assert inline == {"type": "text", "text": "inline note text"}
    assert missing == {"type": "text", "text": str(tmp_path / "missing.txt")}
    stored = host.call_tool("swarm_tasks", {"swarm_id": sid, "status": "done", "now": T2})["tasks"][0]
    assert stored["task_id"] == "frame"

    denied = make_host_fixture(policy=FakePolicy(denied_reads={str(artifact.resolve())}))
    denied.__enter__()
    denied.call_tool("swarm_create", {"blueprint": "research-sprint", "now": T0})
    denied.call_tool("swarm_claim", {"task_id": "frame", "agent": "lead", "now": T1})
    outcome = denied.call_tool("swarm_submit", {
        "task_id": "frame", "agent": "lead", "summary": "Research questions listed",
        "artifacts": [str(artifact.resolve())], "now": T2,
    })
    assert outcome["verdict"] == "pass"
    entry = outcome["artifacts"][0]
    assert entry["type"] == "text" and entry["policy_denied"] is True
    assert "sha256" not in entry and "read policy" in entry["note"]


# ── verify / control / ambiguity / chain ─────────────────────────────────────


def test_verify_pass_rework_fail_records_decisions(host, support_swarm):
    sid = support_swarm
    passed = host.call_tool("swarm_verify", {
        "task_id": "triage", "verdict": "pass", "reason": "scope is clear", "reviewer": "human", "now": T1,
    })
    assert passed["status"] == "done" and passed["unblocked"] == ["reply"] and passed["decision_id"] >= 1
    failed = host.call_tool("swarm_verify", {
        "task_id": "reply", "verdict": "fail", "reason": "wrong tone", "reviewer": "human", "now": T2,
    })
    assert failed["status"] == "failed" and failed["blocked"] == ["review"]
    status = host.call_tool("swarm_status", {"swarm_id": sid, "now": T2})
    assert status["blockers"]["failed"] == ["reply"] and status["blockers"]["blocked"] == ["review"]
    rework = host.call_tool("swarm_verify", {
        "task_id": "reply", "verdict": "rework", "reason": "try again", "reviewer": "human", "now": T3,
    })
    assert rework["status"] == "pending"
    released = host.call_tool("swarm_verify", {
        "task_id": "reply", "verdict": "pass", "reason": "fixed", "reviewer": "human", "now": T4,
    })
    assert released["status"] == "done" and released["unblocked"] == ["review"]
    report = host.call_tool("swarm_report", {"swarm_id": sid, "now": T4})
    assert report["markdown"].count("**verify**") == 4
    assert "→ fail" in report["markdown"] and "by human" in report["markdown"]

    error = _error(host.call_tool("swarm_verify", {
        "task_id": "review", "verdict": "pass", "reason": "", "reviewer": "human", "now": T4,
    }))
    assert error.details["reason"] == "validation_error"
    error = _error(host.call_tool("swarm_verify", {
        "task_id": "review", "verdict": "pass", "reason": "ok", "reviewer": " ", "now": T4,
    }))
    assert error.details["reason"] == "invalid_input"
    with pytest.raises(ArgumentError):
        host.call_tool("swarm_verify", {"task_id": "review", "verdict": "maybe", "reason": "x",
                                        "reviewer": "h", "now": T4})


def test_pause_resume_archive_and_lease_handling(host, swarm):
    host.call_tool("swarm_claim", {"task_id": "frame", "agent": "lead", "lease_seconds": 30, "now": T1})
    paused = host.call_tool("swarm_control", {"swarm_id": swarm, "action": "pause", "note": "lunch", "now": T2})
    assert paused == {"swarm_id": swarm, "action": "pause", "state": "paused", "previous_state": "active",
                      "changed": True, "note": "lunch", "unblocked": [], "autopilot_disabled": False}
    assert host.call_tool("swarm_control", {"swarm_id": swarm, "action": "pause", "now": T2})["changed"] is False

    tick = host.call_tool("swarm_tick", {"swarm_id": swarm, "now": T3, "use_llm": False})
    assert tick["paused"] is True and tick["lease_expired"] == [] and tick["counts"]["claimed"] == 1
    assert tick["llm"]["reason"] == "paused"
    error = _error(host.call_tool("swarm_submit", {
        "task_id": "frame", "agent": "lead", "summary": "Research questions done", "now": T3,
    }))
    assert error.details["reason"] == "invalid_state" and error.details["state"] == "paused"
    error = _error(host.call_tool("swarm_claim", {"task_id": "frame", "agent": "x", "now": T3}))
    assert error.details["reason"] == "invalid_state"
    nxt = host.call_tool("swarm_next", {"swarm_id": swarm, "now": T3})
    assert nxt["tasks"] == [] and nxt["paused"] is True

    resumed = host.call_tool("swarm_control", {"swarm_id": swarm, "action": "resume", "now": T4})
    assert resumed["state"] == "active" and resumed["changed"] is True and resumed["previous_state"] == "paused"
    tick = host.call_tool("swarm_tick", {"swarm_id": swarm, "now": T4, "use_llm": False})
    assert tick["paused"] is False and [item["task_id"] for item in tick["lease_expired"]] == ["frame"]
    assert tick["newly_ready"] == ["frame"]

    archived = host.call_tool("swarm_control", {"swarm_id": swarm, "action": "archive", "now": T5})
    assert archived["state"] == "archived" and archived["changed"] is True
    assert host.call_tool("swarm_control", {"swarm_id": swarm, "action": "archive", "now": T5})["changed"] is False
    for action in ("pause", "resume"):
        error = _error(host.call_tool("swarm_control", {"swarm_id": swarm, "action": action, "now": T5}))
        assert error.details["reason"] == "invalid_state" and error.details["state"] == "archived"
    error = _error(host.call_tool("swarm_tick", {"swarm_id": swarm, "now": T5}))
    assert error.details["reason"] == "invalid_state"
    error = _error(host.call_tool("swarm_verify", {
        "task_id": "frame", "verdict": "pass", "reason": "ok", "reviewer": "h", "now": T5,
    }))
    assert error.details["reason"] == "invalid_state"


def test_task_id_ambiguity_requires_qualified_ref(host):
    first = create_swarm(host, "code-review")
    second = create_swarm(host, "code-review")
    error = _error(host.call_tool("swarm_claim", {"task_id": "scope", "agent": "a", "now": T1}))
    assert error.details["reason"] == "invalid_input" and error.details["task_id"] == "scope"
    assert first in error.message and second in error.message
    claimed = host.call_tool("swarm_claim", {"task_id": f"{second}:scope", "agent": "a", "now": T1})
    assert claimed["swarm_id"] == second and claimed["status"] == "claimed" and claimed["task_id"] == "scope"
    missing = _error(host.call_tool("swarm_claim", {"task_id": "sw-00000000:scope", "agent": "a", "now": T1}))
    assert missing.details["reason"] == "not_found"


def test_event_journal_hash_chain_and_tamper_detection(host, swarm):
    db = submodule("db")
    work(host, "frame", "lead", "Research questions done", at=T1)
    with db.session(host.services.data_dir) as conn:
        chain = db.verify_chain(conn)
        assert chain == {"valid": True, "events": 5, "broken_at": None, "message": "ok"}
        assert db.count_events(conn, swarm) == 5
        seqs = [row["seq"] for row in conn.execute("SELECT seq FROM events ORDER BY seq").fetchall()]
        assert seqs == [1, 2, 3, 4, 5]
    with db.session(host.services.data_dir) as conn:
        conn.execute("UPDATE events SET detail = ? WHERE seq = 2", ('{"tampered":true}',))
    with db.session(host.services.data_dir) as conn:
        broken = db.verify_chain(conn)
    assert broken["valid"] is False and broken["broken_at"] == 2 and "breaks the hash chain" in broken["message"]
    report = host.call_tool("swarm_report", {"swarm_id": swarm, "now": T3})
    assert report["events_verified"] is False and "BROKEN at seq 2" in report["markdown"]


def test_unknown_ids_raise_not_found(host):
    for tool, arguments in (
        ("swarm_status", {"swarm_id": "sw-nope", "now": T1}),
        ("swarm_tasks", {"swarm_id": "sw-nope", "now": T1}),
        ("swarm_tick", {"swarm_id": "sw-nope", "now": T1}),
        ("swarm_next", {"swarm_id": "sw-nope", "now": T1}),
        ("swarm_report", {"swarm_id": "sw-nope", "now": T1}),
        ("swarm_dashboard", {"swarm_id": "sw-nope", "now": T1}),
        ("swarm_notes", {"swarm_id": "sw-nope"}),
        ("swarm_note", {"swarm_id": "sw-nope", "text": "hello", "now": T1}),
        ("swarm_control", {"swarm_id": "sw-nope", "action": "pause", "now": T1}),
        ("swarm_autopilot", {"swarm_id": "sw-nope", "action": "status", "now": T1}),
    ):
        error = _error(host.call_tool(tool, arguments))
        assert error.details["reason"] == "not_found", (tool, error)
        assert "sw-nope" in error.message


def test_claim_persists_recycled_leases_when_the_claim_is_refused(host, swarm):
    host.call_tool("swarm_claim", {"task_id": "frame", "agent": "lead", "lease_seconds": 30, "now": T1})
    error = _error(host.call_tool("swarm_claim", {"task_id": "gather", "agent": "scout", "now": T3}))
    assert error.details["reason"] == "invalid_state" and error.details["cause"] == "not_ready"
    task = host.call_tool("swarm_tasks", {"swarm_id": swarm, "now": T3})["tasks"][0]
    assert task["task_id"] == "frame" and task["status"] == "pending" and task["attempts"] == 1
    tick = host.call_tool("swarm_tick", {"swarm_id": swarm, "now": T3, "use_llm": False})
    assert tick["newly_ready"] == ["frame"] and [item["task_id"] for item in tick["ready"]] == ["frame"]
