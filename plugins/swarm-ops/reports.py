"""Reports: a Markdown digest and a self-contained HTML dashboard with an inline SVG DAG.

Both are read-only over the swarm database and write only the dashboard file (under
``<data_dir>/reports`` or an explicit policy-checked path). The HTML has inline CSS and
inline SVG only — no scripts, no CDN, no external links.
"""

from __future__ import annotations

import os
from datetime import timedelta
from html import escape
from pathlib import Path
from typing import Any

from . import blueprints, core, db
from .util import SwarmError, iso, parse_now

STATUS_COLOURS = {
    "pending": "#64748b",
    "ready": "#0284c7",
    "claimed": "#d97706",
    "done": "#16a34a",
    "failed": "#dc2626",
    "blocked": "#7c3aed",
    "dead_letter": "#991b1b",
}
STATUS_ORDER = ("done", "claimed", "ready", "pending", "blocked", "failed", "dead_letter")


# ── shared assessment ────────────────────────────────────────────────────────


def _reasons(task: dict[str, Any]) -> list[str]:
    result = task.get("result") if isinstance(task.get("result"), dict) else {}
    reasons = list(result.get("reasons") or [])
    if not reasons and task.get("verdict_reason"):
        reasons = [task["verdict_reason"]]
    return reasons


def _assess(swarm: dict[str, Any], tasks: list[dict[str, Any]], budget: dict[str, Any],
            now_iso: str) -> tuple[list[str], list[str], list[dict[str, Any]]]:
    """Risks, suggested next steps and the currently ready tasks."""
    buckets: dict[str, list[dict[str, Any]]] = {status: [] for status in core.TASK_STATUSES}
    for task in tasks:
        buckets.setdefault(task["status"], []).append(task)
    risks: list[str] = []
    steps: list[str] = []
    state = swarm["state"]
    if state == "paused":
        risks.append("Swarm is paused — claimed tasks cannot be submitted until it is resumed.")
        steps.append(f"Resume it: swarm_control swarm_id={swarm['id']} action=resume")
    elif state == "draft":
        risks.append("Swarm is still a draft — nothing is handed out until it is resumed.")
        steps.append(f"Start it: swarm_control swarm_id={swarm['id']} action=resume")
    elif state == "archived":
        risks.append("Swarm is archived — read-only from here.")
    for task in buckets["dead_letter"]:
        reason = _reasons(task)
        risks.append(f"Dead letter: {task['id']} ({task['title']}) after {task['attempts']} attempt(s)"
                     + (f" — {reason[0]}" if reason else ""))
        steps.append(f"Review dead-lettered {task['id']}: swarm_verify task_id={task['id']} "
                     f"verdict=pass|rework|fail reason='...' reviewer='...'")
    for task in buckets["failed"]:
        risks.append(f"Failed: {task['id']} ({task['title']}) — {task.get('verdict_reason') or 'no reason recorded'}")
        steps.append(f"Reopen or accept {task['id']}: swarm_verify task_id={task['id']} "
                     f"verdict=rework|pass reason='...' reviewer='...'")
    if buckets["blocked"]:
        risks.append("Blocked: " + ", ".join(task["id"] for task in buckets["blocked"])
                     + " — waiting on a failed or dead-lettered dependency.")
    expired = [task for task in buckets["claimed"]
               if task["lease_until"] and task["lease_until"] <= now_iso]
    if expired:
        risks.append("Expired leases: " + ", ".join(f"{task['id']} ({task['claimed_by']})" for task in expired)
                     + " — tick or the next claim recycles them.")
        steps.append(f"Run swarm_tick swarm_id={swarm['id']} to recycle expired leases.")
    if budget["halted"]:
        risks.append(
            f"Budget halted ({budget['halt_reason']}): LLM calls {budget['llm_calls']}/{budget['max_llm_calls']}, "
            f"elapsed {budget['elapsed_minutes']}/{budget['max_minutes'] or '∞'} min. LLM triage and "
            f"verdicts are off; deterministic checks still run."
        )
        steps.append("Finish the remaining work deterministically, or start a new swarm with a larger budget.")
    ready = core._ready_tasks(tasks)
    for task in ready[:3]:
        steps.append(f"Claim {task['id']} ({task['role']}, {task['priority']}): "
                     f"swarm_claim task_id={task['id']} agent=<agent>")
    remaining = len(tasks) - len(buckets["done"])
    if tasks and remaining == 0:
        if state != "archived":
            steps.append(f"All tasks done — archive the swarm: swarm_control swarm_id={swarm['id']} action=archive")
    elif remaining and not ready and not buckets["claimed"]:
        risks.append("No task is ready and none is claimed, yet work remains.")
        steps.append(f"Inspect blockers: swarm_status swarm_id={swarm['id']}")
    if state == "active" and not budget["halted"] and buckets["pending"]:
        steps.append(f"Advance the DAG: swarm_tick swarm_id={swarm['id']}")
    if not steps:
        steps.append("Nothing to do: no ready tasks and no blockers.")
    return risks, steps, ready


# ── Markdown digest ──────────────────────────────────────────────────────────


def build_report(data_dir: str, *, swarm_id: str, now: str | None = None,
                 window_hours: int | None = None) -> dict[str, Any]:
    """Markdown digest: progress table, completed/failed/dead, decisions, budget, risks, next steps."""
    now_dt = parse_now(now)
    now_iso = iso(now_dt)
    window: int | None = None
    if window_hours is not None:
        try:
            window = int(window_hours)
        except (TypeError, ValueError) as exc:
            raise SwarmError("window_hours must be an integer between 1 and 8760", "validation_error") from exc
        if not 1 <= window <= 8760:
            raise SwarmError("window_hours must be between 1 and 8760", "validation_error")
    since = iso(now_dt - timedelta(hours=window)) if window else None
    with db.session(data_dir) as conn:
        swarm = core.get_swarm(conn, swarm_id)
        tasks = core.all_tasks(conn, swarm["id"])
        budget = core.budget_status(swarm, now_iso)
        chain = db.verify_chain(conn)
        decisions_sql = "SELECT * FROM decisions WHERE swarm_id = ?"
        decisions_params: list[Any] = [swarm["id"]]
        if since:
            decisions_sql += " AND ts >= ?"
            decisions_params.append(since)
        decisions = conn.execute(decisions_sql + " ORDER BY id ASC LIMIT 300", decisions_params).fetchall()
        events_total = db.count_events(conn, swarm["id"])
        events_window = db.count_events(conn, swarm["id"], since=since) if since else events_total
        notes_count = int(conn.execute("SELECT COUNT(*) AS n FROM notes WHERE swarm_id = ?",
                                       (swarm["id"],)).fetchone()["n"])
    risks, steps, ready = _assess(swarm, tasks, budget, now_iso)
    counts = core._counts(tasks)
    done = [task for task in tasks if task["status"] == "done"]
    dead = [task for task in tasks if task["status"] in ("dead_letter", "failed")]
    blocked = [task for task in tasks if task["status"] == "blocked"]
    autopilot = swarm["autopilot"]
    pct = int(round(100 * counts["done"] / counts["total"])) if counts["total"] else 0

    lines: list[str] = [
        f"# Swarm Ops — {swarm['name']}",
        "",
        f"- **Swarm:** `{swarm['id']}` · **Blueprint:** `{swarm['blueprint']}` · **State:** **{swarm['state']}**",
        f"- **Generated:** {now_iso}" + (f" · events and decisions since {since} (last {window}h)" if since else ""),
        f"- **Progress:** {counts['done']}/{counts['total']} done ({pct}%) · {len(ready)} ready · "
        f"{counts['claimed']} claimed · {len(blocked)} blocked · {counts['dead_letter']} dead-letter · "
        f"{counts['failed']} failed",
        "",
        "## Progress",
        "",
        "| Task | Title | Role | Status | Priority | Attempts | Owner |",
        "|---|---|---|---|---|---|---|",
    ]
    for task in tasks:
        owner = task["claimed_by"] or ("—" if task["status"] != "done" else task["role"])
        lines.append(
            f"| `{task['id']}` | {task['title']} | {task['role']} | {task['status']} | "
            f"{task['priority']} | {task['attempts']}/{task['max_attempts']} | {owner} |"
        )
    lines += ["", "## Completed", ""]
    if done:
        for task in done:
            extra = []
            if task["artifacts"]:
                extra.append(f"{len(task['artifacts'])} artifact(s)")
            if task["evidence"]:
                extra.append(f"{len(task['evidence'])} evidence item(s)")
            if task["verdict"]:
                extra.append(f"verdict {task['verdict']}")
            suffix = (" — " + ", ".join(extra)) if extra else ""
            lines.append(f"- **{task['id']}** ({task['role']}){suffix}: {task['summary'] or 'no summary'}")
    else:
        lines.append("- None yet.")
    lines += ["", "## Failed / dead letter", ""]
    if dead:
        for task in dead:
            reasons = _reasons(task)
            detail = "; ".join(reasons) if reasons else (task.get("verdict_reason") or "no reason recorded")
            lines.append(f"- **{task['id']}** — {task['status']} after {task['attempts']} attempt(s), "
                         f"verdict {task['verdict'] or '—'}: {detail}")
    else:
        lines.append("- None.")
    lines += ["", "## Blocked", ""]
    if blocked:
        by_id = {task["id"]: task for task in tasks}
        for task in blocked:
            waiting = [dep for dep in task["depends_on"] if by_id.get(dep, {}).get("status") != "done"]
            lines.append(f"- `{task['id']}` — waiting on {', '.join(waiting) or 'dependencies'}")
    else:
        lines.append("- None.")
    lines += ["", "## Decisions" + (f" (last {window}h)" if window else ""), ""]
    if decisions:
        for row in decisions:
            parts = [f"- {row['ts']}", f"**{row['kind']}**"]
            if row["task_id"]:
                parts.append(f"`{row['task_id']}`")
            if row["verdict"]:
                parts.append(f"→ {row['verdict']}")
            if row["actor"]:
                parts.append(f"by {row['actor']}")
            reason = f" — {row['reason']}" if row["reason"] else ""
            lines.append(" · ".join(parts) + reason)
    else:
        lines.append("- None recorded.")
    lines += [
        "",
        "## Budget",
        "",
        f"- LLM calls: {budget['llm_calls']}/{budget['max_llm_calls']} ({budget['llm_remaining']} remaining); "
        f"time: {budget['elapsed_minutes']}/{budget['max_minutes'] if budget['max_minutes'] is not None else '∞'} min"
        + (f"; **HALTED** ({budget['halt_reason']})" if budget["halted"] else ""),
        f"- Max attempts per task: {budget['max_attempts']} · autopilot: "
        + (f"every {autopilot.get('minutes')}m (job {autopilot.get('job_id')})" if autopilot.get("enabled") else "off"),
        "",
        "## Risks",
        "",
    ]
    lines += [f"- {risk}" for risk in risks] or ["- None detected."]
    lines += ["", "## Suggested next steps", ""]
    lines += [f"{index}. {step}" for index, step in enumerate(steps, start=1)]
    lines += [
        "",
        "## Event integrity",
        "",
        f"- {events_total} event(s) for this swarm" + (f" ({events_window} in window)" if since else "")
        + " · hash chain: "
        + (f"verified ({chain['events']} events)" if chain["valid"]
           else f"BROKEN at seq {chain['broken_at']} — {chain['message']}"),
        f"- Blackboard notes: {notes_count}",
    ]
    markdown = "\n".join(lines).strip() + "\n"
    return {
        "swarm_id": swarm["id"],
        "generated_at": now_iso,
        "window_hours": window,
        "counts": counts,
        "progress": {"done": counts["done"], "total": counts["total"], "percent": pct},
        "budget": budget,
        "risks": risks,
        "next_steps": steps,
        "events_verified": bool(chain["valid"]),
        "notes_count": notes_count,
        "markdown": markdown,
    }


# ── HTML dashboard ───────────────────────────────────────────────────────────

_CSS = """
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;background:#f1f5f9;color:#0f172a;line-height:1.45}
header{background:#0f172a;color:#e2e8f0;padding:22px 20px}
.inner{max-width:1080px;margin:0 auto}
.eyebrow{text-transform:uppercase;letter-spacing:.14em;font-size:11px;color:#94a3b8;margin:0 0 4px}
h1{margin:0 0 6px;font-size:24px}
.meta{margin:0;font-size:13px;color:#cbd5e1}
code{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:.92em}
.badge{display:inline-block;padding:1px 9px;border-radius:999px;font-size:12px;font-weight:600}
.state-active{background:#166534;color:#dcfce7}
.state-paused{background:#92400e;color:#fef3c7}
.state-draft{background:#334155;color:#e2e8f0}
.state-archived{background:#475569;color:#e2e8f0}
main{max-width:1080px;margin:0 auto;padding:20px 20px 36px}
section{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:16px 18px;margin-top:16px}
h2{margin:0 0 10px;font-size:14px;letter-spacing:.03em;text-transform:uppercase;color:#334155}
h3{margin:14px 0 6px;font-size:13px;color:#334155}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;background:transparent;border:0;padding:0;margin-top:16px}
.card{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:11px 14px}
.card .k{font-size:11px;text-transform:uppercase;letter-spacing:.08em;color:#64748b}
.card .v{font-size:22px;font-weight:700;margin-top:2px}
.card .s{font-size:12px;color:#64748b}
.bar{height:8px;border-radius:999px;background:#e2e8f0;overflow:hidden;margin-top:8px}
.bar span{display:block;height:100%;background:#16a34a}
.dag{overflow-x:auto;padding:4px 0}
.legend{margin-top:8px;font-size:12px;color:#475569}
.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin:0 4px 0 10px;vertical-align:middle}
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:#64748b;border-bottom:1px solid #e2e8f0;padding:6px 8px}
td{border-bottom:1px solid #f1f5f9;padding:7px 8px;vertical-align:top}
.pill{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11.5px;font-weight:600;color:#fff}
.two{display:grid;grid-template-columns:1fr 1fr;gap:16px;background:transparent;border:0;padding:0;margin-top:16px}
.two section{margin-top:0}
.note{border-left:3px solid #cbd5e1;padding:2px 0 2px 10px;margin:8px 0;font-size:13px}
.note b{display:block;font-size:12px;color:#334155}
ul{margin:6px 0 0;padding-left:18px;font-size:13px}
footer{margin-top:18px;font-size:12px;color:#64748b;text-align:center}
@media(max-width:720px){.two{grid-template-columns:1fr}}
"""


def _svg_dag(tasks: list[dict[str, Any]]) -> str:
    """A compact left-to-right DAG strip: columns by depth, edges as curves, nodes coloured by status."""
    if not tasks:
        return ""
    levels = blueprints.topo_levels(tasks)
    by_level: dict[int, list[dict[str, Any]]] = {}
    for task in tasks:
        by_level.setdefault(levels.get(task["id"], 0), []).append(task)
    top = max(by_level)
    rows = max(len(items) for items in by_level.values())
    node_w, node_h, col_w, row_h = 170, 36, 204, 54
    width = 16 + (top + 1) * col_w
    height = 16 + rows * row_h
    pos: dict[str, tuple[int, int]] = {}
    for level, items in by_level.items():
        for row, task in enumerate(items):
            pos[task["id"]] = (16 + level * col_w, 16 + row * row_h)
    parts = [
        f"<svg role='img' aria-label='Task dependency graph' width='{width}' height='{height}' "
        f"viewBox='0 0 {width} {height}'>",
        "<defs><marker id='arrow' markerWidth='7' markerHeight='7' refX='6' refY='3.5' orient='auto'>"
        "<path d='M0,0 L7,3.5 L0,7 z' fill='#94a3b8'/></marker></defs>",
    ]
    for task in tasks:
        if task["id"] not in pos:
            continue
        x2, y2 = pos[task["id"]]
        for dep in task["depends_on"]:
            if dep not in pos:
                continue
            x1, y1 = pos[dep]
            sx, sy = x1 + node_w, y1 + node_h / 2
            ex, ey = x2 - 2, y2 + node_h / 2
            bend = max(24.0, (ex - sx) / 2)
            parts.append(
                f"<path d='M{sx:.1f},{sy:.1f} C{sx + bend:.1f},{sy:.1f} {ex - bend:.1f},{ey:.1f} {ex:.1f},{ey:.1f}' "
                "fill='none' stroke='#94a3b8' stroke-width='1.5' marker-end='url(#arrow)'/>"
            )
    for task in tasks:
        if task["id"] not in pos:
            continue
        x, y = pos[task["id"]]
        colour = STATUS_COLOURS.get(task["status"], "#64748b")
        label = task["id"] if len(task["id"]) <= 22 else task["id"][:21] + "…"
        parts.append(
            f"<g><title>{escape(task['id'])} — {escape(task['status'])} ({escape(task['role'])})</title>"
            f"<rect x='{x}' y='{y}' width='{node_w}' height='{node_h}' rx='7' fill='{colour}'/>"
            f"<text x='{x + 10}' y='{y + 23}' font-family='ui-monospace, Menlo, Consolas, monospace' "
            f"font-size='12' fill='#ffffff'>{escape(label)}</text></g>"
        )
    parts.append("</svg>")
    return "".join(parts)


def _card(label: str, value: str, sub: str = "", extra: str = "") -> str:
    return (f"<div class='card'><div class='k'>{escape(label)}</div><div class='v'>{escape(value)}</div>"
            f"<div class='s'>{escape(sub)}</div>{extra}</div>")


def _render_html(swarm: dict[str, Any], tasks: list[dict[str, Any]], budget: dict[str, Any],
                 ready: list[dict[str, Any]], notes: list[Any], notes_count: int,
                 events_total: int, decisions_count: int, chain: dict[str, Any],
                 now_iso: str) -> str:
    counts = core._counts(tasks)
    total = counts["total"]
    done = counts["done"]
    pct = int(round(100 * done / total)) if total else 0
    expired = sum(1 for task in tasks if task["status"] == "claimed" and task["lease_until"]
                  and task["lease_until"] <= now_iso)
    state = swarm["state"]
    land = ("verified" if chain["valid"] else f"BROKEN at seq {chain['broken_at']}")
    h: list[str] = [
        "<!doctype html>",
        "<html lang='en'>",
        "<head>",
        "<meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        f"<title>{escape(swarm['name'])} — Swarm Ops</title>",
        f"<style>{_CSS}</style>",
        "</head>",
        "<body>",
        "<header><div class='inner'>",
        "<p class='eyebrow'>Swarm Ops</p>",
        f"<h1>{escape(swarm['name'])}</h1>",
        f"<p class='meta'><code>{escape(swarm['id'])}</code> · blueprint <code>{escape(swarm['blueprint'])}</code> · "
        f"<span class='badge state-{escape(state)}'>{escape(state)}</span> · generated {escape(now_iso)}</p>",
        "</div></header>",
        "<main>",
        "<section class='cards'>",
        _card("Progress", f"{done}/{total}", f"{pct}% complete",
              f"<div class='bar'><span style='width:{pct}%'></span></div>"),
        _card("Ready", str(len(ready)), "can be claimed now"),
        _card("Claimed", str(counts["claimed"]),
              f"{expired} expired lease(s)" if expired else "leases healthy"),
        _card("Blocked", str(counts["blocked"]), f"{counts['failed']} failed dependency task(s)"),
        _card("Dead letter", str(counts["dead_letter"]), f"{counts['failed']} failed by review"),
        _card("LLM calls", f"{budget['llm_calls']}/{budget['max_llm_calls']}",
              f"{budget['llm_remaining']} remaining · {budget['elapsed_minutes']}/"
              f"{budget['max_minutes'] if budget['max_minutes'] is not None else '∞'} min"
              + (f" · HALTED ({budget['halt_reason']})" if budget["halted"] else "")),
        "</section>",
        "<section><h2>Task graph</h2>",
        f"<div class='dag'>{_svg_dag(tasks)}</div>",
        "<div class='legend'>"
        + "".join(f"<i style='background:{STATUS_COLOURS[name]}'></i>{name}" for name in STATUS_ORDER)
        + "</div></section>",
        "<section><h2>Tasks</h2><table><thead><tr><th>Task</th><th>Title</th><th>Role</th><th>Status</th>"
        "<th>Attempts</th><th>Owner</th><th>Depends on</th></tr></thead><tbody>",
    ]
    for task in tasks:
        colour = STATUS_COLOURS.get(task["status"], "#64748b")
        owner = task["claimed_by"] or "—"
        h.append(
            f"<tr><td><code>{escape(task['id'])}</code></td><td>{escape(task['title'])}</td>"
            f"<td>{escape(task['role'])}</td>"
            f"<td><span class='pill' style='background:{colour}'>{escape(task['status'])}</span></td>"
            f"<td>{task['attempts']}/{task['max_attempts']}</td><td>{escape(owner)}</td>"
            f"<td>{escape(', '.join(task['depends_on']) or '—')}</td></tr>"
        )
    h += [
        "</tbody></table></section>",
        "<div class='two'>",
        "<section><h2>Budget &amp; integrity</h2>",
        f"<p class='note'><b>LLM calls</b>{budget['llm_calls']} of {budget['max_llm_calls']} used "
        f"({budget['llm_remaining']} remaining); {budget['elapsed_minutes']} min elapsed"
        + (f" of {budget['max_minutes']}" if budget["max_minutes"] is not None else "")
        + (f" — <strong>HALTED</strong> ({escape(str(budget['halt_reason']))})" if budget["halted"] else "")
        + ".</p>",
        f"<p class='note'><b>Autopilot</b>"
        + (f"every {swarm['autopilot'].get('minutes')} min (job {escape(str(swarm['autopilot'].get('job_id')))})."
           if swarm["autopilot"].get("enabled") else "off.")
        + "</p>",
        f"<p class='note'><b>Event journal</b>{events_total} event(s), hash chain {escape(land)}.</p>",
        f"<p class='note'><b>Decisions</b>{decisions_count} recorded.</p>",
        "</section>",
        "<section><h2>Blackboard</h2>",
        f"<p class='note'><b>{notes_count} note(s)</b>"
        + ("Latest:" if notes else "No notes yet.") + "</p>",
    ]
    for row in notes:
        key = f" [{escape(row['key'])}]" if row["key"] else ""
        tags = " · tags: " + escape(", ".join(row["tags"])) if row["tags"] else ""
        h.append(f"<div class='note'><b>{escape(row['id'])}{key}{tags}</b>{escape(row['text'][:240])}</div>")
    h += [
        "</section>",
        "</div>",
        f"<footer>Generated locally by swarm-ops at {escape(now_iso)} · no external resources</footer>",
        "</main>",
        "</body>",
        "</html>",
    ]
    return "\n".join(h) + "\n"


def build_dashboard(data_dir: str, *, swarm_id: str, now: str | None = None,
                    path: str | None = None, policy: Any = None) -> dict[str, Any]:
    """Write the self-contained HTML dashboard; returns its path, size and counts."""
    now_iso = iso(parse_now(now))
    with db.session(data_dir) as conn:
        swarm = core.get_swarm(conn, swarm_id)
        tasks = core.all_tasks(conn, swarm["id"])
        budget = core.budget_status(swarm, now_iso)
        chain = db.verify_chain(conn)
        events_total = db.count_events(conn, swarm["id"])
        decisions_count = int(conn.execute("SELECT COUNT(*) AS n FROM decisions WHERE swarm_id = ?",
                                           (swarm["id"],)).fetchone()["n"])
        notes_count = int(conn.execute("SELECT COUNT(*) AS n FROM notes WHERE swarm_id = ?",
                                       (swarm["id"],)).fetchone()["n"])
        notes = conn.execute(
            "SELECT * FROM notes WHERE swarm_id = ? ORDER BY id DESC LIMIT 5", (swarm["id"],)
        ).fetchall()
    ready = core._ready_tasks(tasks)
    html = _render_html(swarm, tasks, budget, ready, notes, notes_count, events_total,
                        decisions_count, chain, now_iso)
    if path is None:
        target = Path(data_dir) / "reports" / f"{swarm['id']}-dashboard.html"
    else:
        candidate = Path(str(path)).expanduser()
        target = candidate if candidate.is_absolute() else Path(data_dir) / "reports" / candidate
        if policy is not None:
            denial = policy.check_write(str(target))
            if denial:
                raise SwarmError(f"dashboard path refused by Eva's write policy: {denial}",
                                 "write_denied", path=str(target))
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = html.encode("utf-8")
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_bytes(payload)
    os.replace(tmp, target)
    return {"swarm_id": swarm["id"], "path": str(target), "bytes": len(payload),
            "generated_at": now_iso, "tasks_count": len(tasks), "notes_count": notes_count}
