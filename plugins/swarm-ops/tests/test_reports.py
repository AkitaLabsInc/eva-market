"""Markdown report and self-contained HTML dashboard."""

from __future__ import annotations

from pathlib import Path

from hermes_sdk import ToolError
from hermes_sdk.testing import FakePolicy

from conftest import T0, T1, T2, T3, T4, T5, create_swarm, submodule, work


def _error(result) -> ToolError:
    assert isinstance(result, ToolError), result
    return result


def test_report_markdown_sections_progress_and_next_steps(host, swarm):
    work(host, "frame", "lead", "Research questions listed", at=T1, evidence=["kickoff"])
    host.call_tool("swarm_note", {"swarm_id": swarm, "text": "Council wants cost per household", "now": T2})
    report = host.call_tool("swarm_report", {"swarm_id": swarm, "now": T3})
    assert report["swarm_id"] == swarm and report["generated_at"] == T3 and report["window_hours"] is None
    assert report["counts"]["done"] == 1 and report["progress"] == {"done": 1, "total": 5, "percent": 20}
    assert report["events_verified"] is True and report["notes_count"] == 1
    assert report["risks"] == []
    markdown = report["markdown"]
    assert markdown.startswith("# Swarm Ops — Research Sprint\n")
    for heading in ("## Progress", "## Completed", "## Failed / dead letter", "## Blocked", "## Decisions",
                    "## Budget", "## Risks", "## Suggested next steps", "## Event integrity"):
        assert heading in markdown
    assert "| `frame` | Frame the question | lead | done | high | 1/3 | lead |" in markdown
    assert "| `gather` | Gather sources | scout | ready | high | 0/3 | — |" in markdown
    assert "1/5 done (20%)" in markdown
    assert "**frame** (lead) — 1 evidence item(s), verdict pass: Research questions listed" in markdown
    assert "- None detected." in markdown
    assert any("swarm_claim task_id=gather" in step for step in report["next_steps"])
    assert "hash chain: verified" in markdown and "Blackboard notes: 1" in markdown
    assert "LLM calls: 0/16 (16 remaining)" in markdown and "autopilot: off" in markdown


def test_report_lists_dead_letters_blockers_and_verify_steps(host, support_swarm):
    work(host, "triage", "lead", "nothing useful", at=T1)
    work(host, "triage", "lead", "still nothing", at=T2)
    report = host.call_tool("swarm_report", {"swarm_id": support_swarm, "now": T3})
    risks = "\n".join(report["risks"])
    assert "Dead letter: triage (Triage the queue) after 2 attempt(s)" in risks
    assert "Blocked: reply" in risks
    assert any("swarm_verify task_id=triage" in step for step in report["next_steps"])
    markdown = report["markdown"]
    assert "**triage** — dead_letter after 2 attempt(s), verdict rework: acceptance criterion not met" in markdown
    assert "- `reply` — waiting on triage" in markdown
    assert "**escalation**" in markdown and "→ rework" in markdown


def test_report_all_done_suggests_archiving(host, swarm):
    work(host, "frame", "lead", "Research questions listed", at=T1)
    work(host, "gather", "scout", "Sources gathered", at=T1, evidence=["a", "b", "c"])
    work(host, "synthesize", "analyst", "A clear finding: demand is high", at=T2, evidence=["a"])
    work(host, "draft", "scribe", "Brief with next steps", at=T3, evidence=["a", "b"])
    work(host, "review", "reviewer", "Reviewed and approved", at=T4)
    report = host.call_tool("swarm_report", {"swarm_id": swarm, "now": T5})
    assert report["counts"]["done"] == 5 and report["progress"]["percent"] == 100
    assert any("All tasks done" in step for step in report["next_steps"])
    assert "5/5 done (100%)" in report["markdown"]


def test_report_window_hours_filters_decisions_and_events(host, support_swarm):
    host.call_tool("swarm_verify", {"task_id": "triage", "verdict": "pass", "reason": "ok",
                                    "reviewer": "human", "now": T1})
    inside = host.call_tool("swarm_report", {"swarm_id": support_swarm, "now": T1, "window_hours": 1})
    assert inside["window_hours"] == 1 and "**verify**" in inside["markdown"]
    assert "## Decisions (last 1h)" in inside["markdown"]

    later = host.call_tool("swarm_report", {"swarm_id": support_swarm, "now": "2027-01-04T10:30:00Z",
                                            "window_hours": 1})
    assert "**verify**" not in later["markdown"]
    assert "- None recorded." in later["markdown"]
    assert " (0 in window)" in later["markdown"]

    wide = host.call_tool("swarm_report", {"swarm_id": support_swarm, "now": "2027-01-04T10:30:00Z",
                                           "window_hours": 3})
    assert "**verify**" in wide["markdown"]

    reports = submodule("reports")
    try:
        reports.build_report(host.services.data_dir, swarm_id=support_swarm, window_hours=0)
    except Exception as exc:  # SwarmError
        assert getattr(exc, "reason", None) == "validation_error"
    else:
        raise AssertionError("window_hours=0 should be refused")


def test_dashboard_html_is_self_contained_with_inline_svg(host, swarm):
    work(host, "frame", "lead", "Research questions listed", at=T1)
    host.call_tool("swarm_note", {"swarm_id": swarm, "text": "Compost note for the dashboard",
                                  "tags": ["evidence"], "now": T2})
    result = host.call_tool("swarm_dashboard", {"swarm_id": swarm, "now": T3})
    path = Path(result["path"])
    assert path.parent == Path(host.services.data_dir) / "reports"
    assert path.name == f"{swarm}-dashboard.html"
    html = path.read_text(encoding="utf-8")
    assert result["bytes"] == len(html.encode("utf-8"))
    assert result["tasks_count"] == 5 and result["notes_count"] == 1 and result["generated_at"] == T3
    assert html.startswith("<!doctype html>")
    assert "<style>" in html and "<svg" in html and "</svg>" in html
    assert "Task graph" in html and "frame" in html and "gather" in html and "synthesize" in html
    assert "Compost note for the dashboard" in html and "1 note(s)" in html
    assert "fill='#16a34a'" in html and "fill='#0284c7'" in html  # done and ready nodes coloured
    for forbidden in ("http", "<script", "src=", "@import", "<link", "url(http", "//cdn"):
        assert forbidden not in html, forbidden
    assert [p.name for p in path.parent.iterdir()] == [path.name]  # no temp file left behind


def test_dashboard_escapes_html_and_honours_custom_path_and_policy(make_host_fixture, tmp_path):
    host = make_host_fixture()
    host.__enter__()
    sid = host.call_tool("swarm_create", {"blueprint": "research-sprint", "name": "<b>Evil & co</b>", "now": T0})["swarm_id"]
    default = host.call_tool("swarm_dashboard", {"swarm_id": sid, "now": T1})
    html = Path(default["path"]).read_text(encoding="utf-8")
    assert "&lt;b&gt;Evil &amp; co&lt;/b&gt;" in html and "<b>Evil" not in html
    assert "<title>&lt;b&gt;Evil &amp; co&lt;/b&gt; — Swarm Ops</title>" in html

    target = tmp_path / "out" / "dash.html"
    custom = host.call_tool("swarm_dashboard", {"swarm_id": sid, "path": str(target), "now": T1})
    assert custom["path"] == str(target) and target.is_file()
    assert "<svg" in target.read_text(encoding="utf-8")

    denied = make_host_fixture(policy=FakePolicy(denied_writes={str(target)}))
    denied.__enter__()
    other = create_swarm(denied, "research-sprint")
    error = _error(denied.call_tool("swarm_dashboard", {"swarm_id": other, "path": str(target), "now": T1}))
    assert error.details["reason"] == "write_denied" and error.details["path"] == str(target)


def test_dashboard_and_report_reflect_tampered_journal(make_host_fixture):
    host = make_host_fixture()
    host.__enter__()
    sid = create_swarm(host, "research-sprint")
    work(host, "frame", "lead", "Research questions listed", at=T1)
    db = submodule("db")
    with db.session(host.services.data_dir) as conn:
        conn.execute("UPDATE events SET detail = '{}' WHERE seq = 3")
    report = host.call_tool("swarm_report", {"swarm_id": sid, "now": T2})
    assert report["events_verified"] is False and "BROKEN at seq 3" in report["markdown"]
    dash = host.call_tool("swarm_dashboard", {"swarm_id": sid, "now": T2})
    assert "hash chain BROKEN at seq 3" in Path(dash["path"]).read_text(encoding="utf-8")
