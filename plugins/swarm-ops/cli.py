"""CLI handlers for ``eva swarm``: thin formatting wrappers over the tool handlers."""

from __future__ import annotations

import json
from typing import Any

from hermes_sdk import CliContext, CliResult
from pydantic import ValidationError

from . import tools as T
from .core import TASK_STATUSES
from .util import SwarmError

ROOT_TEXT = (
    "Swarm Ops — blueprint-driven task graphs for Eva.\n"
    "  eva swarm blueprints [BLUEPRINT]         list blueprints or show one in full\n"
    "  eva swarm create BLUEPRINT [--name N]    create a swarm from a blueprint id or path\n"
    "  eva swarm status SWARM                   counts, ready tasks, blockers, budget, events\n"
    "  eva swarm tasks SWARM [--status S] [--role R]\n"
    "  eva swarm tick SWARM                     recycle leases, mark ready, optional triage\n"
    "  eva swarm next SWARM [--role R]          claimable task briefs\n"
    "  eva swarm claim TASK --agent A [--lease N]\n"
    "  eva swarm submit TASK --agent A --summary TEXT [--artifact X] [--evidence E]\n"
    "  eva swarm verify TASK --verdict pass|rework|fail --reason TEXT --reviewer R\n"
    "  eva swarm note SWARM TEXT [--key K] [--tag T] [--task ID]\n"
    "  eva swarm notes SWARM [--query Q] [--tag T] [--task ID]\n"
    "  eva swarm report SWARM [--window-hours N]\n"
    "  eva swarm dashboard SWARM [--path FILE]\n"
    "  eva swarm autopilot SWARM status|enable|disable [--minutes N]\n"
    "  eva swarm factory SPEC [--no-llm]        scaffold a blueprint from one line\n"
    "  eva swarm pause SWARM | resume SWARM | archive SWARM\n"
    "Every command accepts --json for the raw result and --now for a fixed clock."
)


# ── plumbing ─────────────────────────────────────────────────────────────────


def _call(ctx: CliContext, handler: Any, params_cls: Any, as_json: Any, fmt: Any,
          **values: Any) -> CliResult:
    try:
        result = handler(ctx.services, params_cls(**values))
    except SwarmError as exc:
        return CliResult(f"error ({exc.reason}): {exc}", 1)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {"msg": str(exc)}
        return CliResult(f"invalid arguments: {first.get('msg')}", 1)
    if as_json:
        return CliResult(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False, default=str), 0)
    return CliResult(fmt(result), 0)


def _tuple(args: Any, key: str) -> list[str]:
    value = args.get(key)
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item).strip()]
    return [str(value)] if str(value).strip() else []


def _int_or_none(value: Any) -> int | None:
    return None if value is None or value == "" else int(value)


# ── formatters ───────────────────────────────────────────────────────────────


def fmt_blueprints(result: dict[str, Any]) -> str:
    if "blueprint" in result:
        bp = result["blueprint"]
        budget = bp["budget"]
        lines = [f"{bp['id']} — {bp['title']} [{bp['source']}]", bp["description"] or "(no description)"]
        lines.append("Roles: " + ", ".join(f"{role['name']} ({role['kind']})" for role in bp["roles"]))
        lines.append(f"Budget: max_llm_calls {budget['max_llm_calls']}, max_minutes {budget['max_minutes'] or 'none'}, "
                     f"max_attempts {budget['max_attempts']}")
        if bp["vars"]:
            lines.append("Vars: " + ", ".join(f"{key}={value!r}" for key, value in bp["vars"].items()))
        lines.append("Tasks:")
        for task in bp["tasks"]:
            deps = f" after {', '.join(task['depends_on'])}" if task["depends_on"] else ""
            acceptance = f" — acceptance: {'; '.join(task['acceptance'])}" if task["acceptance"] else ""
            lines.append(f"  - {task['id']} ({task['role']}, {task['priority']}){deps}: {task['title']}{acceptance}")
        return "\n".join(lines)
    lines = [f"Blueprints: {result['count']}"]
    for bp in result["blueprints"]:
        lines.append(f"  - {bp['id']} [{bp['source']}]: {bp['title']} — {bp['task_count']} tasks, "
                     f"roles {', '.join(role['name'] for role in bp['roles'])}")
    for err in result.get("errors") or []:
        lines.append(f"  ! {err['file']}: {err['error']}")
    return "\n".join(lines)


def fmt_create(result: dict[str, Any]) -> str:
    budget = result["budget"]
    lines = [
        f"Swarm {result['swarm_id']} '{result['name']}' created from blueprint {result['blueprint']} "
        f"({result['state']}, source {result['blueprint_source']}).",
        f"Budget: max_llm_calls {budget['max_llm_calls']}, max_minutes {budget['max_minutes'] or 'none'}, "
        f"max_attempts {budget['max_attempts']}",
        "Tasks: " + ", ".join(f"{task['task_id']}→{task['role']}" for task in result["tasks"]),
        "Ready: " + (", ".join(result["ready"]) or "none"),
        result.get("next") or "",
    ]
    return "\n".join(line for line in lines if line)


def fmt_status(result: dict[str, Any]) -> str:
    counts = result["counts"]
    swarm = result["swarm"]
    lines = [
        f"{swarm['name']} ({swarm['id']}) — {result['state']} — {result['progress']['done']}/"
        f"{result['progress']['total']} done ({result['progress']['percent']}%)",
        "Counts: " + ", ".join(f"{name} {counts[name]}" for name in TASK_STATUSES if counts.get(name)),
        "Ready: " + (", ".join(f"{item['task_id']} ({item['role']}, {item['priority']})"
                               for item in result["ready"]) or "none"),
    ]
    if result["claimed"]:
        lines.append("Claimed: " + ", ".join(
            f"{item['task_id']} by {item['claimed_by']} until {item['lease_until']}"
            + (" EXPIRED" if item["lease_expired"] else "") for item in result["claimed"]))
    blockers = result["blockers"]
    if blockers["blocked"]:
        lines.append("Blocked: " + ", ".join(blockers["blocked"]))
    if blockers["dead_letter"]:
        lines.append("Dead letter: " + ", ".join(blockers["dead_letter"]))
    if blockers["failed"]:
        lines.append("Failed: " + ", ".join(blockers["failed"]))
    budget = result["budget"]
    lines.append(
        f"Budget: LLM {budget['llm_calls']}/{budget['max_llm_calls']}, "
        f"{budget['elapsed_minutes']}/{budget['max_minutes'] if budget['max_minutes'] is not None else '∞'} min"
        + (f" — HALTED ({budget['halt_reason']})" if budget["halted"] else ""))
    autopilot = result["autopilot"]
    lines.append("Autopilot: " + (f"every {autopilot['minutes']}m (job {autopilot['job_id']})"
                                  if autopilot["enabled"] else "off"))
    for event in result["recent_events"][:5]:
        extra = (f" [{event['task_id']}]" if event["task_id"] else "") + (f" by {event['actor']}" if event["actor"] else "")
        lines.append(f"  {event['ts']} {event['kind']}{extra}")
    return "\n".join(lines)


def fmt_tasks(result: dict[str, Any]) -> str:
    lines = [f"Tasks: {result['count']} shown of {result['total']}"]
    for task in result["tasks"]:
        expiry = " EXPIRED" if task["lease_expired"] else ""
        owner = f", owner {task['claimed_by']} until {task['lease_until']}{expiry}" if task["claimed_by"] else ""
        deps = f", deps {','.join(task['depends_on'])}" if task["depends_on"] else ""
        lines.append(f"  - {task['task_id']} [{task['status']}] ({task['role']}, {task['priority']}, "
                     f"{task['attempts']}/{task['max_attempts']}{owner}{deps}): {task['title']}")
    return "\n".join(lines)


def fmt_tick(result: dict[str, Any]) -> str:
    lines = [f"Tick {result['swarm_id']} at {result['at']} — state {result['state']}"
             + (" (paused: no changes)" if result["paused"] else "")]
    if result["lease_expired"]:
        lines.append("Recycled expired leases: " + ", ".join(item["task_id"] for item in result["lease_expired"]))
    if result["newly_ready"]:
        lines.append("Newly ready: " + ", ".join(result["newly_ready"]))
    if result["released"]:
        lines.append("Released from blocked: " + ", ".join(result["released"]))
    if result["newly_blocked"]:
        lines.append("Newly blocked: " + ", ".join(result["newly_blocked"]))
    counts = result["counts"]
    lines.append("Counts: " + ", ".join(f"{name} {counts[name]}" for name in TASK_STATUSES if counts.get(name)))
    lines.append("Ready: " + (", ".join(item["task_id"] for item in result["ready"]) or "none"))
    llm_info = result["llm"]
    lines.append("LLM triage: " + (f"{llm_info.get('decisions', 0)} decision(s) from {llm_info.get('model') or 'model'}"
                                   if llm_info.get("used") else f"skipped ({llm_info.get('reason')})"))
    for item in result.get("decisions") or []:
        lines.append(f"  - {item['task_id']} [{item['priority']}]: {item['next_action']} ({item['note']})")
    if result.get("next"):
        lines.append(result["next"])
    return "\n".join(lines)


def fmt_next(result: dict[str, Any]) -> str:
    lines = [f"Ready for {result['swarm_id']}: {result['count']} shown of {result['total_ready']}"
             + (f" — {result['note']}" if result["note"] else "")]
    for brief in result["tasks"]:
        lines.append(f"- {brief['task_id']} ({brief['role']}, {brief['priority']}) "
                     f"attempt {brief['attempts']}/{brief['max_attempts']} — {brief['title']}")
        if brief["acceptance"]:
            lines.append("    acceptance: " + "; ".join(brief["acceptance"]))
        if brief["dependency_results"]:
            lines.append("    deps: " + ", ".join(f"{dep['task_id']}={dep['status']}" for dep in brief["dependency_results"]))
        if brief["notes"]:
            lines.append(f"    notes: {len(brief['notes'])}")
        lines.append("    claim: " + brief["claim_hint"])
    return "\n".join(lines)


def fmt_claim(result: dict[str, Any]) -> str:
    brief = result["brief"]
    lines = [f"Claimed {result['task_id']} for {result['claimed_by']} until {result['lease_until']} "
             f"(attempt {result['attempt']}/{result['max_attempts']}, lease {result['lease_seconds']}s).",
             brief["description"] or "(no description)"]
    if brief["acceptance"]:
        lines.append("Acceptance: " + "; ".join(brief["acceptance"]))
    for dep in brief["dependency_results"]:
        lines.append(f"Dep {dep['task_id']} ({dep['status']}): {dep.get('summary') or '—'}")
    if brief.get("previous_attempt"):
        lines.append("Previous attempt: " + "; ".join(brief["previous_attempt"].get("reasons") or ["—"]))
    return "\n".join(lines)


def fmt_submit(result: dict[str, Any]) -> str:
    lines = [f"SUBMIT {result['task_id']} — {result['verdict']} → {result['status']} "
             f"({result['attempts']}/{result['max_attempts']} attempts)"]
    failed = [check for check in result["checks"] if not check["ok"]]
    lines.append(f"Checks: {len(result['checks']) - len(failed)} ok, {len(failed)} failed")
    for check in result["checks"]:
        lines.append(f"  {'✓' if check['ok'] else '✗'} {check['criterion']} — {check['detail']}")
    llm_info = result["llm"]
    lines.append("LLM verdict: " + (f"{llm_info.get('verdict')} from {llm_info.get('model') or 'model'}"
                                    if llm_info.get("used") else f"skipped ({llm_info.get('reason')})"))
    for reason in result["reasons"]:
        lines.append(f"  ! {reason}")
    if result["unblocked"]:
        lines.append("Unblocked: " + ", ".join(result["unblocked"]))
    for escalation in result["escalations"]:
        lines.append(f"ESCALATION {escalation['task_id']}: dead letter after {escalation['attempts']} attempts — "
                     "review with swarm_verify")
    lines.append(result["next"])
    return "\n".join(lines)


def fmt_verify(result: dict[str, Any]) -> str:
    lines = [f"VERIFY {result['task_id']} — {result['verdict']} → {result['status']} "
             f"(reviewer {result['reviewer']}, decision {result['decision_id']})"]
    if result["unblocked"]:
        lines.append("Unblocked: " + ", ".join(result["unblocked"]))
    if result["blocked"]:
        lines.append("Now blocked: " + ", ".join(result["blocked"]))
    return "\n".join(lines)


def fmt_note(result: dict[str, Any]) -> str:
    dup = " (duplicate of existing note)" if result.get("duplicate") else ""
    key = f" key {result['key']}" if result.get("key") else ""
    tags = f" tags {', '.join(result['tags'])}" if result.get("tags") else ""
    return f"{result['id']}{dup} — swarm {result['swarm_id']}{key}{tags}"


def fmt_notes(result: dict[str, Any]) -> str:
    lines = [f"Notes for {result['swarm_id']}: {result['count']} shown of {result['total_notes']} "
             f"(mode {result['mode']})"]
    for note in result["notes"]:
        score = f" score {note['score']}" if "score" in note else ""
        key = f" [{note['key']}]" if note.get("key") else ""
        tags = f" #{' #'.join(note['tags'])}" if note.get("tags") else ""
        lines.append(f"  - {note['id']}{key}{tags}{score}: {note['text'][:140]}")
    return "\n".join(lines)


def fmt_dashboard(result: dict[str, Any]) -> str:
    return f"Dashboard written: {result['path']} ({result['bytes']} bytes, {result['tasks_count']} tasks, {result['notes_count']} notes)"


def fmt_autopilot(result: dict[str, Any]) -> str:
    action = result.get("action", "status")
    if action == "status":
        job = result.get("job")
        return (f"Autopilot for {result['swarm_id']}: " + (f"enabled every {result['minutes']}m" if result["enabled"] else "disabled")
                + (f", job {job['id']} ({job['schedule']}, {job['state']})" if job else "")
                + ("" if result.get("cron_available") else " — cron service unavailable"))
    if action == "enable":
        return (f"Autopilot enabled for {result['swarm_id']}: job {result['job_name']} every {result['minutes']}m "
                f"(schedule '{result['schedule']}')")
    return (f"Autopilot disabled for {result['swarm_id']}"
            + (f"; removed jobs {', '.join(result['removed_job_ids'])}" if result.get("removed_job_ids") else ""))


def fmt_factory(result: dict[str, Any]) -> str:
    return (f"Blueprint {result['id']} written to {result['path']} ({result['task_count']} tasks, "
            f"source {result['source']}).\n{result['preview']}")


def fmt_control(result: dict[str, Any]) -> str:
    line = f"{result['swarm_id']} {result['action']}: {result['previous_state']} → {result['state']}"
    if not result["changed"]:
        line += " (unchanged)"
    if result.get("autopilot_disabled"):
        line += "; autopilot disabled"
    return line


# ── commands ─────────────────────────────────────────────────────────────────


def root(ctx: CliContext, args: Any) -> CliResult:
    del ctx, args
    return CliResult(ROOT_TEXT, 0)


def blueprints(ctx: CliContext, args: Any) -> CliResult:
    return _call(ctx, T.handle_blueprints, T.BlueprintsParams, args.get("json"), fmt_blueprints,
                 blueprint=args.get("blueprint"))


def create(ctx: CliContext, args: Any) -> CliResult:
    budget: dict[str, Any] = {}
    for option, key in (("max_llm_calls", "max_llm_calls"), ("max_minutes", "max_minutes"),
                        ("max_attempts", "max_attempts")):
        value = _int_or_none(args.get(option))
        if value is not None:
            budget[key] = value
    overrides: dict[str, Any] | None = {"budget": budget} if budget else None
    vars_map: dict[str, str] = {}
    for item in _tuple(args, "var"):
        if "=" not in item:
            return CliResult(f"error (invalid_input): --var must be key=value, got {item!r}", 1)
        key, _, value = item.partition("=")
        vars_map[key.strip()] = value.strip()
    return _call(ctx, T.handle_create, T.CreateParams, args.get("json"), fmt_create,
                 blueprint=args.get("blueprint"), name=args.get("name"), overrides=overrides,
                 vars=vars_map or None, draft=bool(args.get("draft")), now=args.get("now"))


def status(ctx: CliContext, args: Any) -> CliResult:
    return _call(ctx, T.handle_status, T.StatusParams, args.get("json"), fmt_status,
                 swarm_id=args.get("swarm_id"), event_limit=int(args.get("events") or 10),
                 now=args.get("now"))


def tasks(ctx: CliContext, args: Any) -> CliResult:
    return _call(ctx, T.handle_tasks, T.TasksParams, args.get("json"), fmt_tasks,
                 swarm_id=args.get("swarm_id"), status=args.get("status"), role=args.get("role"),
                 limit=int(args.get("limit") or 50), now=args.get("now"))


def tick(ctx: CliContext, args: Any) -> CliResult:
    use_llm = False if args.get("no_llm") else None
    return _call(ctx, T.handle_tick, T.TickParams, args.get("json"), fmt_tick,
                 swarm_id=args.get("swarm_id"), use_llm=use_llm, now=args.get("now"))


def next_cmd(ctx: CliContext, args: Any) -> CliResult:
    return _call(ctx, T.handle_next, T.NextParams, args.get("json"), fmt_next,
                 swarm_id=args.get("swarm_id"), role=args.get("role"),
                 limit=int(args.get("limit") or 5), lease_seconds=_int_or_none(args.get("lease")),
                 now=args.get("now"))


def claim(ctx: CliContext, args: Any) -> CliResult:
    return _call(ctx, T.handle_claim, T.ClaimParams, args.get("json"), fmt_claim,
                 task_id=args.get("task_id"), agent=args.get("agent") or "eva",
                 lease_seconds=_int_or_none(args.get("lease")), now=args.get("now"))


def submit(ctx: CliContext, args: Any) -> CliResult:
    return _call(ctx, T.handle_submit, T.SubmitParams, args.get("json"), fmt_submit,
                 task_id=args.get("task_id"), agent=args.get("agent") or "eva",
                 summary=args.get("summary") or "", artifacts=_tuple(args, "artifact"),
                 evidence=_tuple(args, "evidence"), now=args.get("now"))


def verify(ctx: CliContext, args: Any) -> CliResult:
    return _call(ctx, T.handle_verify, T.VerifyParams, args.get("json"), fmt_verify,
                 task_id=args.get("task_id"), verdict=args.get("verdict"),
                 reason=args.get("reason") or "", reviewer=args.get("reviewer") or "eva",
                 now=args.get("now"))


def note(ctx: CliContext, args: Any) -> CliResult:
    return _call(ctx, T.handle_note, T.NoteParams, args.get("json"), fmt_note,
                 swarm_id=args.get("swarm_id"), text=args.get("text") or "", key=args.get("key"),
                 tags=_tuple(args, "tag"), task_id=args.get("task"), now=args.get("now"))


def notes(ctx: CliContext, args: Any) -> CliResult:
    return _call(ctx, T.handle_notes, T.NotesParams, args.get("json"), fmt_notes,
                 swarm_id=args.get("swarm_id"), query=args.get("query"), tags=_tuple(args, "tag"),
                 task_id=args.get("task"), key=args.get("key"), limit=int(args.get("limit") or 20),
                 now=args.get("now"))


def report(ctx: CliContext, args: Any) -> CliResult:
    return _call(ctx, T.handle_report, T.ReportParams, args.get("json"),
                 lambda result: result["markdown"], swarm_id=args.get("swarm_id"),
                 window_hours=_int_or_none(args.get("window_hours")), now=args.get("now"))


def dashboard(ctx: CliContext, args: Any) -> CliResult:
    return _call(ctx, T.handle_dashboard, T.DashboardParams, args.get("json"), fmt_dashboard,
                 swarm_id=args.get("swarm_id"), path=args.get("path"), now=args.get("now"))


def autopilot(ctx: CliContext, args: Any) -> CliResult:
    return _call(ctx, T.handle_autopilot, T.AutopilotParams, args.get("json"), fmt_autopilot,
                 swarm_id=args.get("swarm_id"), action=args.get("action") or "status",
                 minutes=_int_or_none(args.get("minutes")), now=args.get("now"))


def factory(ctx: CliContext, args: Any) -> CliResult:
    return _call(ctx, T.handle_factory, T.FactoryParams, args.get("json"), fmt_factory,
                 spec=args.get("spec") or "", use_llm=not args.get("no_llm"), now=args.get("now"))


def pause(ctx: CliContext, args: Any) -> CliResult:
    return _call(ctx, T.handle_control, T.ControlParams, args.get("json"), fmt_control,
                 swarm_id=args.get("swarm_id"), action="pause", note=args.get("note"), now=args.get("now"))


def resume(ctx: CliContext, args: Any) -> CliResult:
    return _call(ctx, T.handle_control, T.ControlParams, args.get("json"), fmt_control,
                 swarm_id=args.get("swarm_id"), action="resume", note=args.get("note"), now=args.get("now"))


def archive(ctx: CliContext, args: Any) -> CliResult:
    return _call(ctx, T.handle_control, T.ControlParams, args.get("json"), fmt_control,
                 swarm_id=args.get("swarm_id"), action="archive", note=args.get("note"), now=args.get("now"))
