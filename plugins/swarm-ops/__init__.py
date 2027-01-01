"""Swarm Ops for Eva — a swarm and task-graph orchestration control plane.

Create a swarm from a YAML blueprint (roles, a validated task DAG, acceptance criteria and a
per-swarm budget), advance it with ``swarm_tick``, hand out work as task briefs with
``swarm_next`` / ``swarm_claim`` under leases, take submissions that hash local artifacts and
apply deterministic + optional LLM acceptance checks (``swarm_submit``), override any task
with ``swarm_verify``, keep a deduplicated FTS5 blackboard (``swarm_note`` / ``swarm_notes``),
produce a Markdown report and self-contained HTML dashboard, scaffold new blueprints from a
one-line spec, and optionally register an Eva cron job (``swarm_autopilot``) that ticks a
swarm every N minutes. Everything is local: one SQLite database under ``services.data_dir``,
no network of its own, no subprocesses, no telemetry.

Tools (toolset ``swarm``):
- ``swarm_blueprints``   list built-in + user blueprints, or show one in full
- ``swarm_create``       create a swarm from a blueprint id or policy-checked path
- ``swarm_status``       state, counts, ready list, blockers, budget, autopilot, recent events
- ``swarm_tasks``        tasks with deps, owner, lease, attempts and acceptance criteria
- ``swarm_tick``         recycle expired leases, promote ready tasks, optional LLM triage
- ``swarm_next``         ready tasks as claimable briefs (dep results + notes)
- ``swarm_claim``        lease a task and return its brief
- ``swarm_submit``       submit work; deterministic criteria + optional LLM verdict
- ``swarm_verify``       explicit pass/rework/fail override recorded as a decision
- ``swarm_note``         add a blackboard note (deduplicated)
- ``swarm_notes``        search the blackboard (FTS5 with LIKE fallback)
- ``swarm_report``       Markdown digest
- ``swarm_dashboard``    self-contained HTML dashboard with an inline SVG DAG
- ``swarm_autopilot``    status | enable | disable the Eva cron tick job
- ``swarm_factory``      scaffold a blueprint YAML from a one-line spec
- ``swarm_control``      pause | resume | archive

CLI: ``eva swarm blueprints | create | status | tasks | tick | next | claim | submit |
verify | note | notes | report | dashboard | autopilot | factory | pause | resume | archive``.
"""

from __future__ import annotations

from typing import Any

from hermes_sdk import (
    CliArgument,
    CliContext,
    CliResult,
    Plugin,
    ToolCall,
    ToolError,
)

from . import cli as _cli
from . import tools as _tools
from .tools import (
    AutopilotParams,
    BlueprintsParams,
    ClaimParams,
    ControlParams,
    CreateParams,
    DashboardParams,
    FactoryParams,
    NextParams,
    NoteParams,
    NotesParams,
    ReportParams,
    StatusParams,
    SubmitParams,
    TasksParams,
    TickParams,
    VerifyParams,
)
from .util import SwarmError

plugin = Plugin()
TOOLSET = "swarm"


def _tool_error(exc: SwarmError) -> ToolError:
    details: dict[str, Any] = {"reason": exc.reason}
    for key, value in exc.details.items():
        if key == "error":
            continue
        if value is None or isinstance(value, (str, int, float, bool)):
            details[key] = value
        elif isinstance(value, (list, tuple)):
            details[key] = ", ".join(str(item) for item in value[:5])[:200] or "none"
        else:
            details[key] = str(value)[:200]
    return ToolError(str(exc), details)


def _run(handler: Any, ctx: ToolCall, args: Any) -> object:
    try:
        return handler(ctx.services, args)
    except SwarmError as exc:
        return _tool_error(exc)


# ── tools ────────────────────────────────────────────────────────────────────


@plugin.tool(toolset=TOOLSET, emoji="🧭", summary="List swarm blueprints or show one in full")
def swarm_blueprints(ctx: ToolCall, args: BlueprintsParams) -> object:
    """List the available swarm blueprints — built-in ones plus user blueprints from the plugin
    data directory — with id, title, description, roles, task count, budget and vars. Pass
    `blueprint` to see one in full: its roles (name, kind, optional model hint and toolsets),
    tasks in dependency order, acceptance criteria and budget. Start here when the user wants a
    swarm, a task graph or multi-agent work, then pick a blueprint for swarm_create (or
    swarm_factory to scaffold a new one from a one-line spec)."""
    return _run(_tools.handle_blueprints, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="🐝", summary="Create a swarm from a blueprint")
def swarm_create(ctx: ToolCall, args: CreateParams) -> object:
    """Create a swarm from a blueprint: one instance of the blueprint's roles, task DAG and
    budget, stored locally and started active (draft=true keeps it unclaimable until resumed).
    `blueprint` is a blueprint id or a path to a YAML/JSON blueprint file (checked with Eva's
    read policy). `name` defaults to the blueprint title. `overrides` can change the budget,
    e.g. {"budget": {"max_llm_calls": 10, "max_minutes": 60, "max_attempts": 3}}; `vars` fills
    {{var}} placeholders in the blueprint text. Returns {swarm_id, name, blueprint, state,
    budget, tasks[], ready[]}. Errors: not_found (unknown blueprint), validation_error (bad
    blueprint, task role or dependency), cycle (dependency loop), read_denied."""
    return _run(_tools.handle_create, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="Swarm dashboard: state, counts, ready, blockers, budget")
def swarm_status(ctx: ToolCall, args: StatusParams) -> object:
    """Show a swarm at a glance: state (draft/active/paused/archived), task counts by status,
    the ready task list, claimed tasks with leases (and whether a lease has expired), blockers
    (blocked tasks, failed tasks, dead-lettered tasks and the escalation list), budget usage
    (LLM calls and elapsed minutes, halted flag), the autopilot flag, progress and the most
    recent hash-chained events. Read-only: nothing changes until swarm_tick, swarm_claim,
    swarm_submit, swarm_verify or swarm_control."""
    return _run(_tools.handle_status, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="List a swarm's tasks with deps, owner, lease and criteria")
def swarm_tasks(ctx: ToolCall, args: TasksParams) -> object:
    """List a swarm's tasks with dependencies, status, claimed_by, lease_until, attempts,
    acceptance criteria, last summary and verdict. Filter by status (pending, ready, claimed,
    done, failed, blocked, dead_letter or all), by role, and cap with limit (1-200)."""
    return _run(_tools.handle_tasks, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="⏭️", summary="Advance a swarm: recycle leases, mark ready, optional triage")
def swarm_tick(ctx: ToolCall, args: TickParams) -> object:
    """Advance a swarm: recycle expired leases back to pending (attempts are kept), promote
    pending tasks whose dependencies are done to ready, block dependents of failed or
    dead-lettered tasks, and — when a model provider answers and the swarm's LLM budget remains
    — ask for a short next_action / priority / note triage of the ready tasks (stored as
    decisions). Works deterministically without any model. A paused or draft swarm is left
    untouched; a halted budget (max_llm_calls used or max_minutes elapsed) skips the LLM step.
    Returns {lease_expired, newly_ready, newly_blocked, released, ready, counts, llm,
    decisions, budget}. Set use_llm=false to skip triage explicitly."""
    return _run(_tools.handle_tick, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="🎯", summary="Ready tasks as claimable briefs")
def swarm_next(ctx: ToolCall, args: NextParams) -> object:
    """List ready tasks as claimable briefs: description, acceptance criteria, results of the
    completed dependencies (summary, artifacts, evidence), blackboard notes linked to the task,
    the time budget (lease and suggested minutes, swarm minutes remaining) and a claim hint.
    Filter by role, limit 1-20. Call after create/tick to choose what to work on, then
    swarm_claim the task with an agent name. Empty when the swarm is paused or archived."""
    return _run(_tools.handle_next, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="🤝", summary="Lease a ready task and get its brief")
def swarm_claim(ctx: ToolCall, args: ClaimParams) -> object:
    """Lease a ready task to an agent: sets claimed_by, lease_until (now + lease_seconds,
    default 900) and increments attempts. Expired leases are recycled first; a pending task
    whose dependencies are done can be claimed directly. `task_id` is the task id, or
    swarm_id:task_id when the same id exists in several swarms. Returns the task brief
    (description, acceptance, dependency results, notes, time budget, previous attempt
    feedback after a rework) plus {status: claimed, attempt, max_attempts, lease_until}.
    Errors: invalid_state (already_claimed, not_ready, blocked, task_done/dead_letter),
    not_found."""
    return _run(_tools.handle_claim, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="📦", summary="Submit a claimed task with evidence; checks accept it, rework it or dead-letter it")
def swarm_submit(ctx: ToolCall, args: SubmitParams) -> object:
    """Submit a claimed task with a summary, artifacts and evidence. Artifact strings that name
    an existing local file (and pass Eva's read policy) are hashed with SHA-256 and stored with
    their size; anything else is kept as text. Deterministic acceptance checks run on the
    criteria lines: 'contains: <text>' (must appear in the summary, evidence or text
    artifacts, case-insensitive), 'requires-evidence' (at least one evidence item) and
    'min-evidence:N' (at least N evidence items); other criteria are advisory. When those pass
    and a model provider answers within the swarm budget, the model returns a strict
    pass/rework/fail verdict with reasons. pass → done and dependents unblock; rework/fail →
    pending while attempts remain (max_attempts, default 3), else dead_letter with an escalation
    list. Submitting after the lease expired recycles the task to pending. Returns {verdict,
    status, checks, reasons, llm, artifacts, evidence_count, unblocked, escalations, next}."""
    return _run(_tools.handle_submit, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="✅", summary="Explicit reviewer override: pass, rework or fail a task")
def swarm_verify(ctx: ToolCall, args: VerifyParams) -> object:
    """Explicit reviewer override for a task: verdict pass (→ done, dependents unblock), rework
    (→ pending) or fail (→ failed, dependents block), with a required reason and reviewer name.
    The decision is recorded on the swarm's decision log. Use it to resolve a dead-lettered or
    failed task, or to overrule an acceptance verdict. Returns {status, verdict, decision_id,
    unblocked, blocked}."""
    return _run(_tools.handle_verify, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="📝", summary="Add a blackboard note (deduplicated)")
def swarm_note(ctx: ToolCall, args: NoteParams) -> object:
    """Write a blackboard note for a swarm: `text` is required (self-contained, one idea), with
    an optional `key` (a stable label such as 'decision:scope'), `tags` and `task_id` to link
    it to a task. Notes are deduplicated per swarm by the SHA-256 of the normalised text, so
    repeating a note returns the existing id with duplicate=true. Returns the note id, tags and
    timestamps."""
    return _run(_tools.handle_note, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Search the blackboard (FTS5, LIKE fallback)")
def swarm_notes(ctx: ToolCall, args: NotesParams) -> object:
    """Search a swarm's blackboard: full-text `query` (FTS5 when SQLite provides it, LIKE
    fallback otherwise; ranked best first, with a score), filtered by `tags` (all must match),
    `task_id` and `key`. Returns {mode, count, total_notes, notes[]} where each note has id,
    text, key, tags, task_id and created_at."""
    return _run(_tools.handle_notes, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="🧾", summary="Markdown digest: progress, decisions, budget, risks, next steps")
def swarm_report(ctx: ToolCall, args: ReportParams) -> object:
    """Build a Markdown digest for a swarm: a progress table, completed tasks, failed and
    dead-lettered tasks, blocked tasks, the decision log, budget usage, risks, event-journal
    hash-chain integrity and suggested next steps. `window_hours` limits events and decisions
    to the last N hours. Returns {markdown, risks, next_steps, budget, events_verified,
    notes_count, ...}; show the markdown to the user."""
    return _run(_tools.handle_report, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="🖥️", summary="Write a self-contained HTML dashboard with an inline SVG DAG")
def swarm_dashboard(ctx: ToolCall, args: DashboardParams) -> object:
    """Write a self-contained HTML dashboard for a swarm — inline CSS, an inline SVG task graph
    coloured by status, stat cards, the task table, budget, event-journal integrity and the
    latest blackboard notes; no scripts, no CDN, no external links. The file goes to
    <data_dir>/reports/<swarm_id>-dashboard.html, or to `path` after Eva's write policy allows
    it. Returns {path, bytes, generated_at, tasks_count, notes_count}."""
    return _run(_tools.handle_dashboard, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="⏰", summary="Autopilot: status, enable or disable the Eva cron tick job")
def swarm_autopilot(ctx: ToolCall, args: AutopilotParams) -> object:
    """Manage the swarm's autopilot (an Eva cron job named eva-swarm-ops-<swarm_id> that runs
    the CLI tick every N minutes, default 15). action status shows the flag and job; enable
    registers or updates the job through services.cron and stores the flag; disable removes the
    job and clears the flag. Errors: not_configured when Eva's cron service is unavailable,
    invalid_state on an archived swarm. The job's prompt only ticks and reports exceptions — it
    never claims or submits tasks."""
    return _run(_tools.handle_autopilot, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="🏭", summary="Scaffold a blueprint YAML from a one-line spec")
def swarm_factory(ctx: ToolCall, args: FactoryParams) -> object:
    """Scaffold a new blueprint YAML in <data_dir>/blueprints/<slug>.yaml from a one-line `spec`
    describing what the swarm should do. Deterministically produces planner / researcher /
    worker / verifier roles and 5-6 DAG tasks with evidence-based acceptance criteria — or,
    when a model provider answers and use_llm is true, validates a model-drafted blueprint
    first and falls back to the deterministic one. Never overwrites a built-in blueprint id or
    an existing file (already_exists). Returns {id, path, title, source: llm|deterministic,
    tasks, task_count, preview}. Use the new id with swarm_create."""
    return _run(_tools.handle_factory, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="🎛️", summary="Pause, resume or archive a swarm")
def swarm_control(ctx: ToolCall, args: ControlParams) -> object:
    """Change a swarm's state: action pause (claims, submits and tick progress stop until
    resumed), resume (back to active from paused or draft; ready tasks are promoted again) or
    archive (read-only, autopilot disabled). Returns {state, previous_state, changed,
    autopilot_disabled, unblocked}. Errors: invalid_state (archived swarms cannot be paused or
    resumed — start a new swarm from the blueprint)."""
    return _run(_tools.handle_control, ctx, args)


# ── CLI ──────────────────────────────────────────────────────────────────────

_NOW = CliArgument("--now", help="Act as if it is this ISO-8601 time (UTC when no offset)", hidden=True)
_JSON = CliArgument("--json", flag=True, help="Print the raw JSON result")


@plugin.cli_command("swarm", "Swarm Ops: blueprint-driven task graphs, leases, blackboard, reports")
def swarm_cli(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "swarm blueprints", "List built-in and user swarm blueprints (or show one in full)",
    arguments=(
        CliArgument("blueprint", optional=True, help="Blueprint id to show in full"),
        _JSON,
    ),
)
def swarm_blueprints_cli(ctx: CliContext, args) -> CliResult:
    return _cli.blueprints(ctx, args)


@plugin.cli_command(
    "swarm create", "Create a swarm from a blueprint id or a YAML/JSON file path",
    arguments=(
        CliArgument("blueprint", help="Blueprint id or file path"),
        CliArgument("--name", help="Swarm name (default: blueprint title)"),
        CliArgument("--var", repeat=True, help="Blueprint variable as key=value (repeatable)"),
        CliArgument("--max-llm-calls", kind=int, help="Override budget.max_llm_calls"),
        CliArgument("--max-minutes", kind=int, help="Override budget.max_minutes"),
        CliArgument("--max-attempts", kind=int, help="Override budget.max_attempts"),
        CliArgument("--draft", flag=True, help="Create as a draft (not claimable until resumed)"),
        _JSON,
        _NOW,
    ),
)
def swarm_create_cli(ctx: CliContext, args) -> CliResult:
    return _cli.create(ctx, args)


@plugin.cli_command(
    "swarm status", "Swarm state, counts, ready tasks, blockers, budget, autopilot and events",
    arguments=(
        CliArgument("swarm_id", help="Swarm id (sw-…)"),
        CliArgument("--events", kind=int, help="Recent events to include (default 10)"),
        _JSON,
        _NOW,
    ),
)
def swarm_status_cli(ctx: CliContext, args) -> CliResult:
    return _cli.status(ctx, args)


@plugin.cli_command(
    "swarm tasks", "List a swarm's tasks with deps, owner, lease and acceptance criteria",
    arguments=(
        CliArgument("swarm_id", help="Swarm id (sw-…)"),
        CliArgument("--status", help="pending|ready|claimed|done|failed|blocked|dead_letter|all"),
        CliArgument("--role", help="Role name filter"),
        CliArgument("--limit", kind=int, help="Max tasks (default 50)"),
        _JSON,
        _NOW,
    ),
)
def swarm_tasks_cli(ctx: CliContext, args) -> CliResult:
    return _cli.tasks(ctx, args)


@plugin.cli_command(
    "swarm tick", "Advance a swarm: recycle expired leases, mark ready, optional LLM triage",
    arguments=(
        CliArgument("swarm_id", help="Swarm id (sw-…)"),
        CliArgument("--no-llm", flag=True, help="Skip the optional LLM triage"),
        _JSON,
        _NOW,
    ),
)
def swarm_tick_cli(ctx: CliContext, args) -> CliResult:
    return _cli.tick(ctx, args)


@plugin.cli_command(
    "swarm next", "Ready tasks as claimable briefs",
    arguments=(
        CliArgument("swarm_id", help="Swarm id (sw-…)"),
        CliArgument("--role", help="Only tasks for this role"),
        CliArgument("--limit", kind=int, help="Max briefs (default 5)"),
        CliArgument("--lease", kind=int, help="Lease seconds the claim hint should assume (default 900)"),
        _JSON,
        _NOW,
    ),
)
def swarm_next_cli(ctx: CliContext, args) -> CliResult:
    return _cli.next_cmd(ctx, args)


@plugin.cli_command(
    "swarm claim", "Lease a ready task to an agent and print its brief",
    arguments=(
        CliArgument("task_id", help="Task id (or swarm_id:task_id)"),
        CliArgument("--agent", help="Agent name taking the lease (default eva)"),
        CliArgument("--lease", kind=int, help="Lease seconds (default 900)"),
        _JSON,
        _NOW,
    ),
)
def swarm_claim_cli(ctx: CliContext, args) -> CliResult:
    return _cli.claim(ctx, args)


@plugin.cli_command(
    "swarm submit", "Submit a claimed task with summary, artifacts and evidence",
    arguments=(
        CliArgument("task_id", help="Task id (or swarm_id:task_id)"),
        CliArgument("--agent", help="Agent name the task is claimed under (default eva)"),
        CliArgument("--summary", help="What was done and what the evidence shows"),
        CliArgument("--artifact", repeat=True, help="Artifact path or text (repeatable; files are hashed)"),
        CliArgument("--evidence", repeat=True, help="Evidence item (repeatable)"),
        _JSON,
        _NOW,
    ),
)
def swarm_submit_cli(ctx: CliContext, args) -> CliResult:
    return _cli.submit(ctx, args)


@plugin.cli_command(
    "swarm verify", "Explicit reviewer override: pass, rework or fail a task",
    arguments=(
        CliArgument("task_id", help="Task id (or swarm_id:task_id)"),
        CliArgument("--verdict", choices=("pass", "rework", "fail"), help="Reviewer verdict"),
        CliArgument("--reason", help="Why this verdict"),
        CliArgument("--reviewer", help="Reviewer name (default eva)"),
        _JSON,
        _NOW,
    ),
)
def swarm_verify_cli(ctx: CliContext, args) -> CliResult:
    return _cli.verify(ctx, args)


@plugin.cli_command(
    "swarm note", "Add a blackboard note (deduplicated by normalised text)",
    arguments=(
        CliArgument("swarm_id", help="Swarm id (sw-…)"),
        CliArgument("text", help="Self-contained note text"),
        CliArgument("--key", help="Stable label, e.g. decision:scope"),
        CliArgument("--tag", repeat=True, help="Tag (repeatable)"),
        CliArgument("--task", help="Task id to link the note to"),
        _JSON,
        _NOW,
    ),
)
def swarm_note_cli(ctx: CliContext, args) -> CliResult:
    return _cli.note(ctx, args)


@plugin.cli_command(
    "swarm notes", "Search the blackboard (FTS5 with LIKE fallback)",
    arguments=(
        CliArgument("swarm_id", help="Swarm id (sw-…)"),
        CliArgument("--query", help="Full-text query"),
        CliArgument("--tag", repeat=True, help="Only notes with this tag (repeatable)"),
        CliArgument("--task", help="Only notes linked to this task"),
        CliArgument("--key", help="Only notes with this key"),
        CliArgument("--limit", kind=int, help="Max notes (default 20)"),
        _JSON,
        _NOW,
    ),
)
def swarm_notes_cli(ctx: CliContext, args) -> CliResult:
    return _cli.notes(ctx, args)


@plugin.cli_command(
    "swarm report", "Markdown digest: progress, decisions, budget, risks, next steps",
    arguments=(
        CliArgument("swarm_id", help="Swarm id (sw-…)"),
        CliArgument("--window-hours", kind=int, help="Limit events and decisions to the last N hours"),
        _JSON,
        _NOW,
    ),
)
def swarm_report_cli(ctx: CliContext, args) -> CliResult:
    return _cli.report(ctx, args)


@plugin.cli_command(
    "swarm dashboard", "Write a self-contained HTML dashboard with an inline SVG DAG",
    arguments=(
        CliArgument("swarm_id", help="Swarm id (sw-…)"),
        CliArgument("--path", help="Output path (policy-checked); default <data_dir>/reports/…"),
        _JSON,
        _NOW,
    ),
)
def swarm_dashboard_cli(ctx: CliContext, args) -> CliResult:
    return _cli.dashboard(ctx, args)


@plugin.cli_command(
    "swarm autopilot", "Autopilot: status, enable or disable the Eva cron tick job",
    arguments=(
        CliArgument("swarm_id", help="Swarm id (sw-…)"),
        CliArgument("action", choices=("status", "enable", "disable"), default="status",
                    optional=True, help="Action (default status)"),
        CliArgument("--minutes", kind=int, help="Tick interval for enable (default 15)"),
        _JSON,
        _NOW,
    ),
)
def swarm_autopilot_cli(ctx: CliContext, args) -> CliResult:
    return _cli.autopilot(ctx, args)


@plugin.cli_command(
    "swarm factory", "Scaffold a blueprint YAML from a one-line spec",
    arguments=(
        CliArgument("spec", help="One line describing what the swarm should do"),
        CliArgument("--no-llm", flag=True, help="Skip the optional model draft"),
        _JSON,
        _NOW,
    ),
)
def swarm_factory_cli(ctx: CliContext, args) -> CliResult:
    return _cli.factory(ctx, args)


@plugin.cli_command(
    "swarm pause", "Pause a swarm (claims, submits and tick progress stop)",
    arguments=(
        CliArgument("swarm_id", help="Swarm id (sw-…)"),
        CliArgument("--note", help="Optional note recorded on the event"),
        _JSON,
        _NOW,
    ),
)
def swarm_pause_cli(ctx: CliContext, args) -> CliResult:
    return _cli.pause(ctx, args)


@plugin.cli_command(
    "swarm resume", "Resume a paused or draft swarm (ready tasks are promoted again)",
    arguments=(
        CliArgument("swarm_id", help="Swarm id (sw-…)"),
        CliArgument("--note", help="Optional note recorded on the event"),
        _JSON,
        _NOW,
    ),
)
def swarm_resume_cli(ctx: CliContext, args) -> CliResult:
    return _cli.resume(ctx, args)


@plugin.cli_command(
    "swarm archive", "Archive a swarm (read-only; disables autopilot)",
    arguments=(
        CliArgument("swarm_id", help="Swarm id (sw-…)"),
        CliArgument("--note", help="Optional note recorded on the event"),
        _JSON,
        _NOW,
    ),
)
def swarm_archive_cli(ctx: CliContext, args) -> CliResult:
    return _cli.archive(ctx, args)


__all__ = [
    "AutopilotParams",
    "BlueprintsParams",
    "ClaimParams",
    "ControlParams",
    "CreateParams",
    "DashboardParams",
    "FactoryParams",
    "NextParams",
    "NoteParams",
    "NotesParams",
    "ReportParams",
    "StatusParams",
    "SubmitParams",
    "TOOLSET",
    "TasksParams",
    "TickParams",
    "VerifyParams",
    "plugin",
    "swarm_autopilot",
    "swarm_blueprints",
    "swarm_claim",
    "swarm_control",
    "swarm_create",
    "swarm_dashboard",
    "swarm_factory",
    "swarm_next",
    "swarm_note",
    "swarm_notes",
    "swarm_report",
    "swarm_status",
    "swarm_submit",
    "swarm_tasks",
    "swarm_tick",
    "swarm_verify",
]
