"""Optional LLM paths: tick triage, submit verdict, budget halts and graceful fallbacks."""

from __future__ import annotations

from conftest import FIXTURES, T0, T1, T2, T3, T4, T5, create_swarm, scripted_llm, work

TRIAGE_REPLY = {
    "triage": [{
        "task_id": "frame", "next_action": "Draft the frame questions",
        "priority": "high", "note": "Only ready task",
    }]
}


def _boom(**_kwargs):
    raise RuntimeError("provider down")


def test_tick_llm_triage_stores_decisions_and_spends_budget(make_host_fixture):
    llm = scripted_llm(TRIAGE_REPLY)
    host = make_host_fixture(llm=llm)
    host.__enter__()
    sid = create_swarm(host, "research-sprint")
    tick = host.call_tool("swarm_tick", {"swarm_id": sid, "now": T1})
    assert tick["llm"] == {"used": True, "model": "fake-model", "provider": "fake-provider", "decisions": 1}
    assert tick["decisions"] == [{"task_id": "frame", "next_action": "Draft the frame questions",
                                  "priority": "high", "note": "Only ready task"}]
    assert tick["budget"]["llm_calls"] == 1 and tick["budget"]["llm_remaining"] == 15
    assert tick["halted"] is False and tick["newly_ready"] == []

    call = llm.calls[0]
    assert call["purpose"] == "swarm_ops_tick_triage"
    assert call["schema"]["required"] == ["triage"]
    assert call["schema"]["additionalProperties"] is False
    assert "task_id=frame" in call["inputs"][0] and "Research Sprint" in call["inputs"][0]
    assert call["temperature"] == 0.0

    status = host.call_tool("swarm_status", {"swarm_id": sid, "now": T1})
    assert status["budget"]["llm_calls"] == 1
    report = host.call_tool("swarm_report", {"swarm_id": sid, "now": T1})
    assert "**triage**" in report["markdown"] and "Draft the frame questions" in report["markdown"]
    assert "by llm:fake-model" in report["markdown"]

    second = host.call_tool("swarm_tick", {"swarm_id": sid, "now": T2})  # queue is empty -> provider error
    assert second["llm"]["used"] is False and second["llm"]["reason"] == "unavailable"
    assert second["budget"]["llm_calls"] == 1


def test_tick_works_deterministically_without_a_model(host, swarm):
    first = host.call_tool("swarm_tick", {"swarm_id": swarm, "now": T1})
    assert first["llm"]["used"] is False and first["llm"]["reason"] == "unavailable"
    assert [item["task_id"] for item in first["ready"]] == ["frame"]
    assert first["decisions"] == [] and first["budget"]["llm_calls"] == 0

    skipped = host.call_tool("swarm_tick", {"swarm_id": swarm, "now": T2, "use_llm": False})
    assert skipped["llm"] == {"used": False, "reason": "disabled"}
    assert [item["task_id"] for item in skipped["ready"]] == ["frame"]


def test_tick_skips_llm_when_call_budget_is_zero(make_host_fixture):
    llm = scripted_llm(TRIAGE_REPLY)
    host = make_host_fixture(llm=llm)
    host.__enter__()
    sid = create_swarm(host, "research-sprint", overrides={"budget": {"max_llm_calls": 0}})
    tick = host.call_tool("swarm_tick", {"swarm_id": sid, "now": T1})
    assert tick["llm"] == {"used": False, "reason": "budget_exhausted", "halt_reason": "max_llm_calls"}
    assert tick["halted"] is True and tick["halt_reason"] == "max_llm_calls"
    assert [item["task_id"] for item in tick["ready"]] == ["frame"]  # deterministic part still runs
    assert llm.calls == []
    assert tick["budget"]["llm_exhausted"] is True and tick["budget"]["llm_remaining"] == 0


def test_budget_halt_after_one_call_blocks_tick_and_submit_llm(make_host_fixture):
    llm = scripted_llm(TRIAGE_REPLY)
    host = make_host_fixture(llm=llm)
    host.__enter__()
    sid = create_swarm(host, "research-sprint", overrides={"budget": {"max_llm_calls": 1}})
    first = host.call_tool("swarm_tick", {"swarm_id": sid, "now": T1})
    assert first["llm"]["used"] is True and first["budget"]["llm_calls"] == 1
    assert first["budget"]["llm_remaining"] == 0 and first["halted"] is False

    second = host.call_tool("swarm_tick", {"swarm_id": sid, "now": T1})
    assert second["llm"]["reason"] == "budget_exhausted" and second["halted"] is True
    assert second["halt_reason"] == "max_llm_calls"

    host.call_tool("swarm_claim", {"task_id": "frame", "agent": "lead", "now": T1})
    submitted = host.call_tool("swarm_submit", {
        "task_id": "frame", "agent": "lead", "summary": "Research questions listed", "now": T2,
    })
    assert submitted["verdict"] == "pass"  # deterministic criteria pass
    assert submitted["llm"] == {"used": False, "reason": "budget_exhausted", "halt_reason": "max_llm_calls"}
    assert submitted["budget"]["halted"] is True
    assert len(llm.calls) == 1  # only the tick's triage ever reached the model


def test_max_minutes_budget_halts_llm_but_not_the_dag(make_host_fixture):
    llm = scripted_llm(TRIAGE_REPLY)
    host = make_host_fixture(llm=llm)
    host.__enter__()
    sid = create_swarm(host, "research-sprint", overrides={"budget": {"max_minutes": 10}})
    tick = host.call_tool("swarm_tick", {"swarm_id": sid, "now": "2027-01-04T09:11:00Z"})
    assert tick["halted"] is True and tick["halt_reason"] == "max_minutes"
    assert tick["llm"]["reason"] == "budget_exhausted" and tick["budget"]["time_exhausted"] is True
    assert tick["budget"]["minutes_remaining"] == 0.0 and tick["budget"]["elapsed_minutes"] == 11.0
    assert [item["task_id"] for item in tick["ready"]] == ["frame"]
    assert llm.calls == []


def test_submit_llm_verdict_rework_then_pass(make_host_fixture):
    llm = scripted_llm(
        {"verdict": "pass", "reasons": []},
        {"verdict": "rework", "reasons": ["cite the source", "show the sums"]},
        {"verdict": "pass", "reasons": ["well supported"]},
    )
    host = make_host_fixture(llm=llm)
    host.__enter__()
    sid = create_swarm(host, str(FIXTURES / "custom-swarm.yaml"))
    triaged = work(host, "triage", "lead", "severity high on two tickets", at=T1)
    assert triaged["verdict"] == "pass" and triaged["llm"]["used"] is True
    assert triaged["llm"]["verdict"] == "pass"

    first = work(host, "reply", "agent", "Sent the reply with citations", evidence=["ticket 1", "ticket 2"], at=T2)
    assert first["verdict"] == "rework" and first["status"] == "pending" and first["attempts"] == 1
    assert first["reasons"] == ["cite the source", "show the sums"]
    assert first["llm"] == {"used": True, "verdict": "rework", "model": "fake-model", "provider": "fake-provider"}
    assert all(check["ok"] for check in first["checks"])
    assert first["budget"]["llm_calls"] == 2

    second = work(host, "reply", "agent", "Sent the reply again, sources cited",
                  evidence=["ticket 1 source", "ticket 2 source"], at=T3)
    assert second["verdict"] == "pass" and second["status"] == "done" and second["attempts"] == 2
    assert second["reasons"] == ["well supported"] and second["unblocked"] == ["review"]
    assert second["budget"]["llm_calls"] == 3
    assert [call["purpose"] for call in llm.calls] == ["swarm_ops_acceptance"] * 3
    assert "Acceptance criteria" in llm.calls[1]["inputs"][0]
    assert "Sent the reply with citations" in llm.calls[1]["inputs"][0]
    assert llm.calls[1]["schema"]["required"] == ["verdict", "reasons"]

    report = host.call_tool("swarm_report", {"swarm_id": sid, "now": T4})
    assert "**acceptance**" in report["markdown"] and "→ rework" in report["markdown"]
    assert "by llm:fake-model" in report["markdown"]


def test_llm_off_setting_skips_every_call(make_host_fixture):
    llm = scripted_llm(TRIAGE_REPLY)
    host = make_host_fixture(llm=llm, settings={"llm_assist": "off"})
    host.__enter__()
    sid = create_swarm(host, "research-sprint")
    tick = host.call_tool("swarm_tick", {"swarm_id": sid, "now": T1})
    assert tick["llm"] == {"used": False, "reason": "llm_off"}
    host.call_tool("swarm_claim", {"task_id": "frame", "agent": "lead", "now": T1})
    submitted = host.call_tool("swarm_submit", {
        "task_id": "frame", "agent": "lead", "summary": "Research questions listed", "now": T2,
    })
    assert submitted["verdict"] == "pass" and submitted["llm"] == {"used": False, "reason": "llm_off"}
    assert llm.calls == []


def test_invalid_and_failing_llm_replies_fall_back_to_deterministic(make_host_fixture):
    llm = scripted_llm({"verdict": "maybe", "reasons": []}, _boom)
    host = make_host_fixture(llm=llm)
    host.__enter__()
    sid = create_swarm(host, "research-sprint")
    host.call_tool("swarm_claim", {"task_id": "frame", "agent": "lead", "now": T1})
    first = host.call_tool("swarm_submit", {
        "task_id": "frame", "agent": "lead", "summary": "Research questions listed", "now": T2,
    })
    assert first["verdict"] == "pass" and first["status"] == "done"
    assert first["llm"]["used"] is False and first["llm"]["reason"] == "invalid_response"
    assert first["budget"]["llm_calls"] == 0

    second = host.call_tool("swarm_claim", {"task_id": "gather", "agent": "scout", "now": T3})
    assert second["status"] == "claimed"
    gathered = host.call_tool("swarm_submit", {
        "task_id": "gather", "agent": "scout", "summary": "Three findings sourced",
        "evidence": ["source a", "source b", "source c"], "now": T4,
    })
    assert gathered["verdict"] == "pass" and gathered["status"] == "done"
    assert gathered["llm"]["used"] is False and gathered["llm"]["reason"] == "unavailable"
    assert "provider down" in gathered["llm"]["detail"]
    assert len(llm.calls) == 2 and gathered["budget"]["llm_calls"] == 0


def test_deterministic_failure_never_calls_the_model(make_host_fixture):
    llm = scripted_llm({"verdict": "pass", "reasons": []})
    host = make_host_fixture(llm=llm)
    host.__enter__()
    create_swarm(host, "research-sprint")
    host.call_tool("swarm_claim", {"task_id": "frame", "agent": "lead", "now": T1})
    result = host.call_tool("swarm_submit", {
        "task_id": "frame", "agent": "lead", "summary": "did something vague", "now": T2,
    })
    assert result["verdict"] == "rework" and result["llm"] == {"used": False, "reason": "deterministic_failed"}
    assert llm.calls == []


def test_triage_filters_unknown_ids_and_invalid_priorities(make_host_fixture):
    llm = scripted_llm(
        {"triage": [
            {"task_id": "ghost", "next_action": "x", "priority": "high", "note": "y"},
            {"task_id": "frame", "next_action": "Do the frame", "priority": "urgent", "note": "only ready"},
        ]},
        {"triage": "not-a-list"},
    )
    host = make_host_fixture(llm=llm)
    host.__enter__()
    sid = create_swarm(host, "research-sprint")
    tick = host.call_tool("swarm_tick", {"swarm_id": sid, "now": T1})
    assert tick["decisions"] == [{"task_id": "frame", "next_action": "Do the frame",
                                  "priority": "high", "note": "only ready"}]
    assert tick["budget"]["llm_calls"] == 1

    bad = host.call_tool("swarm_tick", {"swarm_id": sid, "now": T2})
    assert bad["llm"]["used"] is False and bad["llm"]["reason"] == "invalid_response"
    assert bad["budget"]["llm_calls"] == 1
