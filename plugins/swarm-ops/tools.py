"""Model-facing parameter models and handlers for the swarm-ops plugin.

The SDK declarations (``@plugin.tool``) live in ``__init__.py``. Handlers raise
``SwarmError`` for expected failures; the tool wrappers translate that to ``ToolError``
with a stable ``reason`` code (and the CLI prints the message with status 1).
"""

from __future__ import annotations

from typing import Any, Literal

from hermes_sdk import ToolParams
from pydantic import Field

from . import blackboard, blueprints, core, llm, reports
from .util import SwarmError

NowField = Field(
    default=None,
    description="Optional ISO-8601 date-time acting as 'now' (UTC when no offset is given). "
                "Omit for the real clock; pass it for reproducible runs and tests.",
)

# ── parameter models ─────────────────────────────────────────────────────────


class BlueprintsParams(ToolParams):
    blueprint: str | None = Field(
        default=None,
        description="Optional blueprint id to show in full (tasks, dependencies, acceptance criteria); "
                    "omit to list every built-in and user blueprint.",
    )


class CreateParams(ToolParams):
    blueprint: str = Field(
        description="Blueprint id (built-in, or a user blueprint from <data_dir>/blueprints) or a path to a "
                    "YAML/JSON blueprint file, checked with Eva's read policy.",
    )
    name: str | None = Field(default=None, description="Optional swarm name; defaults to the blueprint title.")
    overrides: dict[str, Any] | None = Field(
        default=None,
        description='Optional overrides, e.g. {"budget": {"max_llm_calls": 10, "max_minutes": 60, '
                    '"max_attempts": 3}}; max_llm_calls defaults to 20 when neither override nor blueprint sets it.',
    )
    vars: dict[str, str] | None = Field(
        default=None,
        description="Values for {{var}} placeholders in the blueprint text (blueprint defaults fill the rest).",
    )
    draft: bool = Field(default=False, description="Create the swarm in state 'draft' (not claimable) instead of 'active'.")
    now: str | None = NowField


class StatusParams(ToolParams):
    swarm_id: str = Field(description="Swarm id (sw-…).")
    event_limit: int = Field(default=10, ge=1, le=100, description="How many recent events to include (1-100).")
    now: str | None = NowField


class TasksParams(ToolParams):
    swarm_id: str = Field(description="Swarm id (sw-…).")
    status: str | None = Field(
        default=None,
        description="Filter by task status: pending, ready, claimed, done, failed, blocked, dead_letter, or all.",
    )
    role: str | None = Field(default=None, description="Filter by role name from the blueprint.")
    limit: int = Field(default=50, ge=1, le=200, description="Max tasks returned (1-200).")
    now: str | None = NowField


class TickParams(ToolParams):
    swarm_id: str = Field(description="Swarm id (sw-…).")
    use_llm: bool | None = Field(
        default=None,
        description="true/false to force or skip the optional LLM triage; omit to use it when a provider answers "
                    "and budget remains.",
    )
    now: str | None = NowField


class NextParams(ToolParams):
    swarm_id: str = Field(description="Swarm id (sw-…).")
    role: str | None = Field(default=None, description="Only ready tasks for this role.")
    limit: int = Field(default=5, ge=1, le=20, description="Max task briefs returned (1-20).")
    lease_seconds: int | None = Field(
        default=None, ge=1, le=86400,
        description="Lease length the brief should assume for the claim hint (default from plugin settings).",
    )
    now: str | None = NowField


class ClaimParams(ToolParams):
    task_id: str = Field(description="Task id (e.g. frame), or swarm_id:task_id when the id exists in several swarms.")
    agent: str = Field(description="Name of the agent taking the lease; submit with the same name.")
    lease_seconds: int | None = Field(default=None, ge=1, le=86400,
                                      description="Lease length in seconds (default 900; 1-86400).")
    now: str | None = NowField


class SubmitParams(ToolParams):
    task_id: str = Field(description="Task id, or swarm_id:task_id when ambiguous across swarms.")
    agent: str = Field(description="Agent name the task is claimed under.")
    summary: str = Field(description="What was done and what the evidence shows.")
    artifacts: list[str] = Field(
        default_factory=list,
        description="Artifacts: local file paths (hashed SHA-256 + size when Eva's read policy allows) or text.",
    )
    evidence: list[str] = Field(
        default_factory=list, description="Evidence items (citations, commands, facts) backing the summary.",
    )
    now: str | None = NowField


class VerifyParams(ToolParams):
    task_id: str = Field(description="Task id, or swarm_id:task_id when ambiguous.")
    verdict: Literal["pass", "rework", "fail"] = Field(description="pass → done; rework → pending; fail → failed.")
    reason: str = Field(description="Why this verdict (recorded on the decision log).")
    reviewer: str = Field(description="Who is making this call.")
    now: str | None = NowField


class NoteParams(ToolParams):
    swarm_id: str = Field(description="Swarm id (sw-…).")
    text: str = Field(description="Self-contained note text (one idea; deduplicated by normalised text).")
    key: str | None = Field(default=None, description="Optional stable label, e.g. 'decision:scope'.")
    tags: list[str] = Field(default_factory=list, description="Optional tags for filtering (at most 12).")
    task_id: str | None = Field(default=None, description="Optional task to link the note to.")
    now: str | None = NowField


class NotesParams(ToolParams):
    swarm_id: str = Field(description="Swarm id (sw-…).")
    query: str | None = Field(default=None, description="Full-text query (FTS5 when available, LIKE fallback).")
    tags: list[str] = Field(default_factory=list, description="Only notes carrying all of these tags.")
    task_id: str | None = Field(default=None, description="Only notes linked to this task.")
    key: str | None = Field(default=None, description="Only notes with this key.")
    limit: int = Field(default=20, ge=1, le=100, description="Max notes returned (1-100).")
    now: str | None = NowField


class ReportParams(ToolParams):
    swarm_id: str = Field(description="Swarm id (sw-…).")
    window_hours: int | None = Field(
        default=None, ge=1, le=8760,
        description="Limit events and decisions to the last N hours; omit for the whole history.",
    )
    now: str | None = NowField


class DashboardParams(ToolParams):
    swarm_id: str = Field(description="Swarm id (sw-…).")
    path: str | None = Field(
        default=None,
        description="Optional output path (checked with Eva's write policy); defaults to "
                    "<data_dir>/reports/<swarm_id>-dashboard.html.",
    )
    now: str | None = NowField


class AutopilotParams(ToolParams):
    swarm_id: str = Field(description="Swarm id (sw-…).")
    action: Literal["status", "enable", "disable"] = Field(description="Autopilot action.")
    minutes: int | None = Field(default=None, ge=1, le=1440,
                                description="Tick interval in minutes for enable (default 15; 1-1440).")
    now: str | None = NowField


class FactoryParams(ToolParams):
    spec: str = Field(description="One line describing what the swarm should do.")
    use_llm: bool = Field(
        default=True,
        description="When a model provider answers, validate a model-drafted blueprint first and fall back "
                    "to the deterministic scaffold.",
    )
    now: str | None = NowField


class ControlParams(ToolParams):
    swarm_id: str = Field(description="Swarm id (sw-…).")
    action: Literal["pause", "resume", "archive"] = Field(description="State action.")
    note: str | None = Field(default=None, description="Optional note recorded on the event.")
    now: str | None = NowField


# ── handlers ─────────────────────────────────────────────────────────────────


def _data_dir(services: Any) -> str:
    return str(services.data_dir)


def _blueprint_detail(bp: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": bp["id"],
        "title": bp["title"],
        "description": bp["description"],
        "source": bp.get("source", "builtin"),
        "path": bp.get("path"),
        "vars": bp["vars"],
        "budget": bp["budget"],
        "roles": bp["roles"],
        "task_count": len(bp["tasks"]),
        "tasks": bp["tasks"],
        "priority_order": bp["topo"],
    }


def handle_blueprints(services: Any, args: BlueprintsParams) -> dict[str, Any]:
    data_dir = _data_dir(services)
    if args.blueprint:
        bp = blueprints.get_blueprint(data_dir, args.blueprint)
        return {"blueprint": _blueprint_detail(bp)}
    return blueprints.list_blueprints(data_dir)


def handle_create(services: Any, args: CreateParams) -> dict[str, Any]:
    return core.create_swarm(
        _data_dir(services), blueprint_ref=args.blueprint, name=args.name, overrides=args.overrides,
        vars=args.vars, draft=args.draft, policy=getattr(services, "policy", None), now=args.now,
    )


def handle_status(services: Any, args: StatusParams) -> dict[str, Any]:
    return core.status(_data_dir(services), swarm_id=args.swarm_id, now=args.now,
                       event_limit=args.event_limit)


def handle_tasks(services: Any, args: TasksParams) -> dict[str, Any]:
    return core.list_tasks(_data_dir(services), swarm_id=args.swarm_id, status=args.status,
                           role=args.role, limit=args.limit, now=args.now)


def handle_tick(services: Any, args: TickParams) -> dict[str, Any]:
    return core.tick(_data_dir(services), swarm_id=args.swarm_id, services=services,
                     now=args.now, use_llm=args.use_llm)


def handle_next(services: Any, args: NextParams) -> dict[str, Any]:
    return core.next_tasks(_data_dir(services), swarm_id=args.swarm_id, role=args.role,
                           limit=args.limit, now=args.now, services=services,
                           lease_seconds=args.lease_seconds)


def handle_claim(services: Any, args: ClaimParams) -> dict[str, Any]:
    return core.claim(_data_dir(services), task_id=args.task_id, agent=args.agent,
                      lease_seconds=args.lease_seconds, now=args.now, services=services)


def handle_submit(services: Any, args: SubmitParams) -> dict[str, Any]:
    return core.submit(_data_dir(services), task_id=args.task_id, agent=args.agent,
                       summary=args.summary, artifacts=list(args.artifacts), evidence=list(args.evidence),
                       services=services, now=args.now)


def handle_verify(services: Any, args: VerifyParams) -> dict[str, Any]:
    return core.verify(_data_dir(services), task_id=args.task_id, verdict=args.verdict,
                       reason=args.reason, reviewer=args.reviewer, now=args.now)


def handle_note(services: Any, args: NoteParams) -> dict[str, Any]:
    return blackboard.add_note(_data_dir(services), swarm_id=args.swarm_id, text=args.text,
                               key=args.key, tags=list(args.tags), task_id=args.task_id, now=args.now)


def handle_notes(services: Any, args: NotesParams) -> dict[str, Any]:
    return blackboard.search_notes(_data_dir(services), swarm_id=args.swarm_id, query=args.query,
                                   tags=list(args.tags), task_id=args.task_id, key=args.key,
                                   limit=args.limit, now=args.now)


def handle_report(services: Any, args: ReportParams) -> dict[str, Any]:
    return reports.build_report(_data_dir(services), swarm_id=args.swarm_id, now=args.now,
                                window_hours=args.window_hours)


def handle_dashboard(services: Any, args: DashboardParams) -> dict[str, Any]:
    return reports.build_dashboard(_data_dir(services), swarm_id=args.swarm_id, now=args.now,
                                   path=args.path, policy=getattr(services, "policy", None))


def handle_autopilot(services: Any, args: AutopilotParams) -> dict[str, Any]:
    return core.autopilot(_data_dir(services), swarm_id=args.swarm_id, action=args.action,
                          services=services, minutes=args.minutes, now=args.now)


def handle_factory(services: Any, args: FactoryParams) -> dict[str, Any]:
    spec = " ".join(str(args.spec or "").split())
    if not spec:
        raise SwarmError("spec is required: one line describing what the swarm should do", "validation_error")
    draft = llm.draft_blueprint(services, spec, blueprints.factory_slug(spec)) if args.use_llm else None
    return blueprints.scaffold_blueprint(_data_dir(services), spec, draft=draft)


def handle_control(services: Any, args: ControlParams) -> dict[str, Any]:
    return core.control(_data_dir(services), swarm_id=args.swarm_id, action=args.action,
                        note=args.note, now=args.now, services=services)
