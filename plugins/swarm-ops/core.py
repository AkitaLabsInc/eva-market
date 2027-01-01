"""Core swarm state machine: creation, readiness, leases, submission, verification,
control and autopilot.

Every state change runs inside ``db.session``, appends a hash-chained event and returns a
plain JSON-serialisable dict. Time is always supplied by the caller (``now``) so tests and
reports are deterministic. Optional LLM calls (tick triage, submit verdict) never gate the
deterministic path and consume the swarm's per-swarm call budget only when they answer.
"""

from __future__ import annotations

import math
from datetime import timedelta
from pathlib import Path
from typing import Any

from . import blackboard, blueprints, db, llm
from .util import SwarmError, dumps, hash_file, iso, loads, new_id, parse_now

SWARM_STATES = ("draft", "active", "paused", "archived")
TASK_STATUSES = ("pending", "ready", "claimed", "done", "failed", "blocked", "dead_letter")
TERMINAL_TASK = ("done", "failed", "dead_letter")
BLOCKING_DEP = ("failed", "dead_letter")
DEFAULT_LEASE_SECONDS = 900
MIN_LEASE_SECONDS = 1
MAX_LEASE_SECONDS = 86400
MAX_ARTIFACT_TEXT = 2000
MAX_ARTIFACT_BYTES = 50 * 1024 * 1024
CRON_NAME_PREFIX = "eva-swarm-ops-"


# ── settings & rows ──────────────────────────────────────────────────────────


def _setting(services: Any, key: str, default: Any) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:
        value = None
    return default if value in (None, "") else value


def lease_default(services: Any = None) -> int:
    try:
        value = int(_setting(services, "lease_seconds", DEFAULT_LEASE_SECONDS))
    except (TypeError, ValueError):
        value = DEFAULT_LEASE_SECONDS
    return min(MAX_LEASE_SECONDS, max(30, value))


def swarm_row(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"], "name": row["name"], "blueprint": row["blueprint"], "state": row["state"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "budget": loads(row["budget"], {}) or {}, "usage": loads(row["usage"], {}) or {},
        "autopilot": loads(row["autopilot"], {}) or {}, "vars": loads(row["vars"], {}) or {},
        "config": loads(row["config"], {}) or {},
    }


def task_row(row: Any) -> dict[str, Any]:
    return {
        "swarm_id": row["swarm_id"], "id": row["id"], "ord": int(row["ord"]),
        "title": row["title"], "description": row["description"], "role": row["role"],
        "depends_on": loads(row["depends_on"], []) or [],
        "acceptance": loads(row["acceptance"], []) or [],
        "priority": row["priority"], "status": row["status"], "claimed_by": row["claimed_by"],
        "lease_until": row["lease_until"], "attempts": int(row["attempts"]),
        "max_attempts": int(row["max_attempts"]), "summary": row["summary"],
        "artifacts": loads(row["artifacts"], []) or [], "evidence": loads(row["evidence"], []) or [],
        "verdict": row["verdict"], "verdict_reason": row["verdict_reason"],
        "result": loads(row["result"], None), "created_at": row["created_at"],
        "updated_at": row["updated_at"], "completed_at": row["completed_at"],
    }


def get_swarm(conn: Any, swarm_id: str) -> dict[str, Any]:
    sid = str(swarm_id or "").strip()
    if not sid:
        raise SwarmError("swarm_id is required", "validation_error")
    row = conn.execute("SELECT * FROM swarms WHERE id = ?", (sid,)).fetchone()
    if row is None:
        raise SwarmError(
            f"swarm {sid!r} not found; swarm_blueprints lists blueprints and swarm_create starts one",
            "not_found", swarm_id=sid,
        )
    return swarm_row(row)


def all_tasks(conn: Any, swarm_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM tasks WHERE swarm_id = ? ORDER BY ord, id", (swarm_id,)).fetchall()
    return [task_row(row) for row in rows]


def _resolve_task(conn: Any, task_ref: str) -> dict[str, Any]:
    """Find a task by ``id``; ``swarm_id:id`` disambiguates when two swarms share a task id."""
    ref = str(task_ref or "").strip()
    if not ref:
        raise SwarmError("task_id is required", "validation_error")
    if ":" in ref:
        swarm_part, _, tid = ref.partition(":")
        row = conn.execute("SELECT * FROM tasks WHERE swarm_id = ? AND id = ?",
                           (swarm_part.strip(), tid.strip())).fetchone()
        if row is None:
            raise SwarmError(f"task {ref!r} not found", "not_found", task_id=ref)
        return task_row(row)
    rows = conn.execute("SELECT * FROM tasks WHERE id = ? ORDER BY swarm_id", (ref,)).fetchall()
    if not rows:
        raise SwarmError(f"task {ref!r} not found; swarm_tasks lists the task ids", "not_found", task_id=ref)
    if len(rows) > 1:
        qualified = " or ".join(f"{row['swarm_id']}:{row['id']}" for row in rows[:3])
        raise SwarmError(
            f"task {ref!r} exists in {len(rows)} swarms; pass a qualified task_id such as {qualified}",
            "invalid_input", task_id=ref, swarms=", ".join(row["swarm_id"] for row in rows[:5]),
        )
    return task_row(rows[0])


def _counts(tasks: list[dict[str, Any]]) -> dict[str, int]:
    counts = {status: 0 for status in TASK_STATUSES}
    for task in tasks:
        counts[task["status"]] = counts.get(task["status"], 0) + 1
    counts["total"] = len(tasks)
    return counts


# ── budget ───────────────────────────────────────────────────────────────────


def budget_status(swarm: dict[str, Any], now_iso: str) -> dict[str, Any]:
    """LLM-call and wall-clock budget of a swarm; ``halted`` turns LLM assist off."""
    budget = swarm.get("budget") or {}
    usage = swarm.get("usage") or {}
    max_calls = int(budget.get("max_llm_calls", blueprints.DEFAULT_MAX_LLM_CALLS))
    calls = int(usage.get("llm_calls", 0))
    max_minutes = budget.get("max_minutes")
    created = parse_now(swarm["created_at"])
    elapsed = round(max(0.0, (parse_now(now_iso) - created).total_seconds() / 60.0), 1)
    llm_exhausted = calls >= max_calls
    time_exhausted = max_minutes is not None and elapsed >= float(max_minutes)
    if llm_exhausted and time_exhausted:
        reason = "max_llm_calls+max_minutes"
    elif llm_exhausted:
        reason = "max_llm_calls"
    elif time_exhausted:
        reason = "max_minutes"
    else:
        reason = None
    return {
        "max_llm_calls": max_calls,
        "llm_calls": calls,
        "llm_remaining": max(0, max_calls - calls),
        "max_minutes": max_minutes,
        "elapsed_minutes": elapsed,
        "minutes_remaining": None if max_minutes is None else round(max(0.0, float(max_minutes) - elapsed), 1),
        "max_attempts": int(budget.get("max_attempts", blueprints.DEFAULT_MAX_ATTEMPTS)),
        "llm_exhausted": llm_exhausted,
        "time_exhausted": time_exhausted,
        "halted": llm_exhausted or time_exhausted,
        "halt_reason": reason,
    }


# ── readiness, leases, blocking ──────────────────────────────────────────────


def _deps_done(task: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> bool:
    return all(by_id[dep]["status"] == "done" for dep in task["depends_on"] if dep in by_id)


def _blocking_deps(task: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> list[str]:
    return [dep for dep in task["depends_on"]
            if dep in by_id and by_id[dep]["status"] in BLOCKING_DEP]


def _set_task(conn: Any, swarm_id: str, task_id: str, now_iso: str, **fields: Any) -> None:
    columns = ["updated_at = ?"]
    params: list[Any] = [now_iso]
    for key, value in fields.items():
        columns.append(f"{key} = ?")
        params.append(value)
    params.extend([swarm_id, task_id])
    conn.execute(f"UPDATE tasks SET {', '.join(columns)} WHERE swarm_id = ? AND id = ?", params)


def recycle_expired(conn: Any, swarm_id: str, now_iso: str) -> list[dict[str, Any]]:
    """Return claimed tasks whose lease has run out to pending; attempts are preserved."""
    rows = conn.execute("SELECT * FROM tasks WHERE swarm_id = ? AND status = 'claimed'", (swarm_id,)).fetchall()
    recycled: list[dict[str, Any]] = []
    for row in rows:
        task = task_row(row)
        if task["lease_until"] and task["lease_until"] <= now_iso:
            _set_task(conn, swarm_id, task["id"], now_iso, status="pending", claimed_by=None, lease_until=None)
            db.record_event(conn, swarm_id, now_iso, "lease_expired", actor=task["claimed_by"],
                            task_id=task["id"],
                            detail={"attempts": task["attempts"], "lease_until": task["lease_until"]})
            recycled.append({"task_id": task["id"], "claimed_by": task["claimed_by"],
                             "attempts": task["attempts"], "lease_until": task["lease_until"]})
    return recycled


def refresh(conn: Any, swarm_id: str, now_iso: str) -> dict[str, list[str]]:
    """Promote pending tasks whose dependencies are done, block those with a failed/dead dep.

    Returns ``{newly_ready, newly_blocked, released}`` where ``released`` are previously
    blocked tasks that became ready again.
    """
    tasks = all_tasks(conn, swarm_id)
    by_id = {task["id"]: task for task in tasks}
    newly_ready: list[str] = []
    newly_blocked: list[str] = []
    released: list[str] = []
    for task in tasks:
        status = task["status"]
        if status not in ("pending", "ready", "blocked"):
            continue
        blockers = _blocking_deps(task, by_id)
        if blockers:
            if status != "blocked":
                _set_task(conn, swarm_id, task["id"], now_iso, status="blocked")
                db.record_event(conn, swarm_id, now_iso, "task_blocked", task_id=task["id"],
                                detail={"blocked_by": blockers})
                newly_blocked.append(task["id"])
                task["status"] = "blocked"
            continue
        if _deps_done(task, by_id):
            if status != "ready":
                _set_task(conn, swarm_id, task["id"], now_iso, status="ready")
                db.record_event(conn, swarm_id, now_iso, "task_ready", task_id=task["id"],
                                detail={"attempts": task["attempts"]})
                (released if status == "blocked" else newly_ready).append(task["id"])
                task["status"] = "ready"
        elif status != "pending":
            _set_task(conn, swarm_id, task["id"], now_iso, status="pending")
            task["status"] = "pending"
    return {"newly_ready": newly_ready, "newly_blocked": newly_blocked, "released": released}


def _ready_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tasks that can be claimed right now: pending/ready, deps done, no failed dependency."""
    by_id = {task["id"]: task for task in tasks}
    ready = [task for task in tasks
             if task["status"] in ("ready", "pending")
             and not _blocking_deps(task, by_id) and _deps_done(task, by_id)]
    ready.sort(key=lambda task: (blueprints.PRIORITY_RANK.get(task["priority"], 1), task["ord"]))
    return ready


# ── task briefs ──────────────────────────────────────────────────────────────


def _dependency_results(task: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for dep_id in task["depends_on"]:
        dep = by_id.get(dep_id)
        if dep is None:
            continue
        entry: dict[str, Any] = {"task_id": dep["id"], "title": dep["title"], "status": dep["status"]}
        if dep["status"] == "done":
            entry.update({"summary": dep["summary"], "artifacts": dep["artifacts"],
                          "evidence": dep["evidence"], "verdict": dep["verdict"]})
        results.append(entry)
    return results


def _task_brief(conn: Any, swarm: dict[str, Any], task: dict[str, Any],
                by_id: dict[str, dict[str, Any]], *, now_iso: str, lease_seconds: int,
                lease_until: str | None = None, include_notes: bool = True) -> dict[str, Any]:
    budget = budget_status(swarm, now_iso)
    brief: dict[str, Any] = {
        "task_id": task["id"],
        "title": task["title"],
        "role": task["role"],
        "priority": task["priority"],
        "description": task["description"],
        "acceptance": task["acceptance"],
        "depends_on": task["depends_on"],
        "attempts": task["attempts"],
        "max_attempts": task["max_attempts"],
        "dependency_results": _dependency_results(task, by_id),
        "notes": blackboard.notes_for_task(conn, swarm["id"], task["id"]) if include_notes else [],
        "time_budget": {
            "lease_seconds": lease_seconds,
            "lease_until": lease_until,
            "suggested_minutes": max(1, math.ceil(lease_seconds / 60)),
            "swarm_minutes_remaining": budget["minutes_remaining"],
        },
    }
    result = task.get("result")
    if isinstance(result, dict) and task.get("verdict") in ("rework", "fail"):
        brief["previous_attempt"] = {
            "verdict": task["verdict"],
            "summary": task["summary"],
            "reasons": result.get("reasons") or [],
            "failed_checks": [c for c in (result.get("checks") or []) if not c.get("ok")],
        }
    return brief


# ── create ───────────────────────────────────────────────────────────────────


def _apply_budget(bp: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    override = overrides.get("budget")
    if override is None:
        override = {}
    if not isinstance(override, dict):
        raise SwarmError("overrides.budget must be a mapping with max_llm_calls / max_minutes / max_attempts",
                         "validation_error")
    allowed = {"max_llm_calls", "max_minutes", "max_attempts"}
    unknown = sorted(set(override) - allowed)
    if unknown:
        raise SwarmError(f"overrides.budget has unknown keys: {', '.join(unknown)} (allowed: {', '.join(sorted(allowed))})",
                         "validation_error")
    budget = dict(bp["budget"])
    for key in ("max_llm_calls", "max_minutes", "max_attempts"):
        value = override.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int):
            raise SwarmError(f"overrides.budget.{key} must be an integer", "validation_error")
        if key == "max_llm_calls" and not 0 <= value <= 1000:
            raise SwarmError("overrides.budget.max_llm_calls must be between 0 and 1000", "validation_error")
        if key == "max_minutes" and not 1 <= value <= 100000:
            raise SwarmError("overrides.budget.max_minutes must be between 1 and 100000", "validation_error")
        if key == "max_attempts" and not 1 <= value <= 20:
            raise SwarmError("overrides.budget.max_attempts must be between 1 and 20", "validation_error")
        budget[key] = value
    if budget.get("max_llm_calls") is None:
        budget["max_llm_calls"] = blueprints.DEFAULT_MAX_LLM_CALLS
    if budget.get("max_attempts") is None:
        budget["max_attempts"] = blueprints.DEFAULT_MAX_ATTEMPTS
    return budget


def create_swarm(data_dir: str, *, blueprint_ref: str, name: str | None = None,
                 overrides: dict[str, Any] | None = None, vars: dict[str, Any] | None = None,
                 draft: bool = False, policy: Any = None, now: str | None = None) -> dict[str, Any]:
    """Create a swarm (and its tasks) from a blueprint id or a policy-checked path."""
    now_iso = iso(parse_now(now))
    if overrides is None:
        overrides = {}
    if not isinstance(overrides, dict):
        raise SwarmError("overrides must be a mapping like {\"budget\": {\"max_llm_calls\": 10}}",
                         "validation_error")
    unknown = sorted(set(overrides) - {"budget", "name"})
    if unknown:
        raise SwarmError(f"overrides has unknown keys: {', '.join(unknown)} (allowed: budget, name)",
                         "validation_error")
    if vars is not None and not isinstance(vars, dict):
        raise SwarmError("vars must be a mapping of name: value", "validation_error")
    loaded = blueprints.load_blueprint_ref(data_dir, blueprint_ref, policy=policy)
    bp, merged_vars = blueprints.apply_vars(loaded["blueprint"], vars)
    budget = _apply_budget(bp, overrides)
    chosen_name = " ".join(str(name or overrides.get("name") or bp["title"]).split())
    if not chosen_name:
        chosen_name = bp["title"]
    if len(chosen_name) > 120:
        raise SwarmError("name must be 120 characters or fewer", "validation_error")
    swarm_id = new_id("sw")
    state = "draft" if draft else "active"
    config = {"roles": bp["roles"], "blueprint_source": loaded["source"],
              "blueprint_path": loaded.get("path")}
    with db.session(data_dir) as conn:
        conn.execute(
            "INSERT INTO swarms (id, name, blueprint, state, created_at, updated_at, budget, usage, "
            "autopilot, vars, config) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (swarm_id, chosen_name, bp["id"], state, now_iso, now_iso, dumps(budget),
             dumps({"llm_calls": 0}),
             dumps({"enabled": False, "minutes": None, "job_id": None, "schedule": None}),
             dumps(merged_vars), dumps(config)),
        )
        for index, task in enumerate(bp["tasks"]):
            max_attempts = int(task.get("max_attempts") or budget["max_attempts"])
            conn.execute(
                "INSERT INTO tasks (swarm_id, id, ord, title, description, role, depends_on, "
                "acceptance, priority, status, attempts, max_attempts, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?)",
                (swarm_id, task["id"], index, task["title"], task["description"], task["role"],
                 dumps(task["depends_on"]), dumps(task["acceptance"]), task["priority"],
                 max_attempts, now_iso, now_iso),
            )
        db.record_event(conn, swarm_id, now_iso, "swarm_created", actor="orchestrator",
                        detail={"blueprint": bp["id"], "source": loaded["source"],
                                "tasks": len(bp["tasks"]), "state": state, "budget": budget})
        refreshed = refresh(conn, swarm_id, now_iso) if state == "active" else {
            "newly_ready": [], "newly_blocked": [], "released": []}
    return {
        "swarm_id": swarm_id,
        "name": chosen_name,
        "blueprint": bp["id"],
        "blueprint_source": loaded["source"],
        "state": state,
        "budget": budget,
        "vars": merged_vars,
        "tasks": [{"task_id": task["id"], "title": task["title"], "description": task["description"],
                   "role": task["role"], "depends_on": task["depends_on"],
                   "acceptance": task["acceptance"], "priority": task["priority"],
                   "max_attempts": int(task.get("max_attempts") or budget["max_attempts"])}
                  for task in bp["tasks"]],
        "ready": refreshed["newly_ready"],
        "next": f"swarm_next swarm_id={swarm_id} lists the first task briefs; swarm_tick advances the DAG",
    }


# ── read paths ───────────────────────────────────────────────────────────────


def status(data_dir: str, *, swarm_id: str, now: str | None = None,
           event_limit: int = 10) -> dict[str, Any]:
    """Swarm state, task counts, ready list, blockers, budget, autopilot and recent events."""
    now_iso = iso(parse_now(now))
    event_limit = int(event_limit or 10)
    if event_limit < 1 or event_limit > 100:
        raise SwarmError("event_limit must be between 1 and 100", "validation_error")
    with db.session(data_dir) as conn:
        swarm = get_swarm(conn, swarm_id)
        tasks = all_tasks(conn, swarm["id"])
        by_id = {task["id"]: task for task in tasks}
        counts = _counts(tasks)
        ready = [{"task_id": task["id"], "title": task["title"], "role": task["role"],
                  "priority": task["priority"], "depends_on": task["depends_on"]}
                 for task in _ready_tasks(tasks)]
        claimed = [{"task_id": task["id"], "claimed_by": task["claimed_by"],
                    "lease_until": task["lease_until"], "attempts": task["attempts"],
                    "lease_expired": bool(task["lease_until"] and task["lease_until"] <= now_iso)}
                   for task in tasks if task["status"] == "claimed"]
        dead = [task for task in tasks if task["status"] == "dead_letter"]
        failed = [task for task in tasks if task["status"] == "failed"]
        blocked = [task for task in tasks if task["status"] == "blocked"]

        def _reasons(task: dict[str, Any]) -> list[str]:
            result = task.get("result") if isinstance(task.get("result"), dict) else {}
            reasons = list(result.get("reasons") or [])
            if not reasons and task.get("verdict_reason"):
                reasons = [task["verdict_reason"]]
            return reasons

        blockers = {
            "blocked": [task["id"] for task in blocked],
            "blocked_detail": [{"task_id": task["id"],
                                "waiting_on": _blocking_deps(task, by_id)} for task in blocked],
            "failed": [task["id"] for task in failed],
            "dead_letter": [task["id"] for task in dead],
            "escalations": [{"task_id": task["id"], "title": task["title"], "role": task["role"],
                             "attempts": task["attempts"], "max_attempts": task["max_attempts"],
                             "reasons": _reasons(task)} for task in dead],
        }
        events = db.query_events(conn, swarm["id"], limit=event_limit)
        budget = budget_status(swarm, now_iso)
        done = counts["done"]
        total = counts["total"]
        autopilot = swarm["autopilot"]
        return {
            "swarm": {"id": swarm["id"], "name": swarm["name"], "blueprint": swarm["blueprint"],
                      "state": swarm["state"], "created_at": swarm["created_at"],
                      "updated_at": swarm["updated_at"], "vars": swarm["vars"]},
            "state": swarm["state"],
            "counts": counts,
            "progress": {"done": done, "total": total,
                         "percent": int(round(100 * done / total)) if total else 0},
            "ready": ready,
            "claimed": claimed,
            "blockers": blockers,
            "budget": budget,
            "autopilot": {"enabled": bool(autopilot.get("enabled")),
                          "minutes": autopilot.get("minutes"),
                          "job_id": autopilot.get("job_id"),
                          "schedule": autopilot.get("schedule")},
            "recent_events": events,
        }


def list_tasks(data_dir: str, *, swarm_id: str, status: str | None = None,
               role: str | None = None, limit: int = 50, now: str | None = None) -> dict[str, Any]:
    """Tasks of a swarm, optionally filtered by status and role."""
    now_iso = iso(parse_now(now))
    limit = int(limit or 50)
    if limit < 1 or limit > 200:
        raise SwarmError("limit must be between 1 and 200", "validation_error")
    wanted = str(status or "").strip().lower()
    if wanted and wanted != "all" and wanted not in TASK_STATUSES:
        raise SwarmError(f"status filter must be one of: all, {', '.join(TASK_STATUSES)}", "validation_error")
    wanted = "" if wanted in ("", "all") else wanted
    with db.session(data_dir) as conn:
        swarm = get_swarm(conn, swarm_id)
        tasks = all_tasks(conn, swarm["id"])
        if wanted:
            tasks = [task for task in tasks if task["status"] == wanted]
        if role:
            tasks = [task for task in tasks if task["role"] == str(role).strip()]
        selected = tasks[:limit]
        return {
            "swarm_id": swarm["id"],
            "count": len(selected),
            "total": len(tasks),
            "tasks": [{"task_id": task["id"], "title": task["title"], "role": task["role"],
                       "status": task["status"], "priority": task["priority"],
                       "depends_on": task["depends_on"], "claimed_by": task["claimed_by"],
                       "lease_until": task["lease_until"],
                       "lease_expired": bool(task["status"] == "claimed" and task["lease_until"]
                                             and task["lease_until"] <= now_iso),
                       "attempts": task["attempts"], "max_attempts": task["max_attempts"],
                       "acceptance": task["acceptance"], "summary": task["summary"],
                       "verdict": task["verdict"]} for task in selected],
        }


def next_tasks(data_dir: str, *, swarm_id: str, role: str | None = None, limit: int = 5,
               now: str | None = None, lease_seconds: int | None = None,
               services: Any = None) -> dict[str, Any]:
    """Ready tasks as claimable briefs: description, acceptance, dependency results, notes."""
    now_iso = iso(parse_now(now))
    limit = int(limit or 5)
    if limit < 1 or limit > 20:
        raise SwarmError("limit must be between 1 and 20", "validation_error")
    lease = lease_default(services) if lease_seconds is None else int(lease_seconds)
    if not MIN_LEASE_SECONDS <= lease <= MAX_LEASE_SECONDS:
        raise SwarmError("lease_seconds must be between 1 and 86400", "validation_error")
    with db.session(data_dir) as conn:
        swarm = get_swarm(conn, swarm_id)
        tasks = all_tasks(conn, swarm["id"])
        by_id = {task["id"]: task for task in tasks}
        budget = budget_status(swarm, now_iso)
        ready = _ready_tasks(tasks)
        total_ready = len(ready)
        if role:
            ready = [task for task in ready if task["role"] == str(role).strip()]
        briefs: list[dict[str, Any]] = []
        if swarm["state"] == "active":
            for task in ready[:limit]:
                brief = _task_brief(conn, swarm, task, by_id, now_iso=now_iso, lease_seconds=lease)
                brief["claim_hint"] = (f"swarm_claim task_id={task['id']} agent=<agent> "
                                       f"lease_seconds={lease}")
                briefs.append(brief)
        return {
            "swarm_id": swarm["id"],
            "state": swarm["state"],
            "at": now_iso,
            "paused": swarm["state"] != "active",
            "halted": budget["halted"],
            "budget": budget,
            "count": len(briefs),
            "total_ready": total_ready,
            "tasks": briefs,
            "note": ("" if swarm["state"] == "active"
                     else f"swarm is {swarm['state']}; resume it with swarm_control action=resume to hand out work"),
        }


# ── claim & tick ─────────────────────────────────────────────────────────────


def claim(data_dir: str, *, task_id: str, agent: str, lease_seconds: int | None = None,
          now: str | None = None, services: Any = None) -> dict[str, Any]:
    """Lease a ready (or pending-with-deps-done) task to ``agent`` and return the brief."""
    now_dt = parse_now(now)
    now_iso = iso(now_dt)
    who = " ".join(str(agent or "").split())
    if not who:
        raise SwarmError("agent is required: the name this worker submits under", "invalid_input")
    if len(who) > 80:
        raise SwarmError("agent must be 80 characters or fewer", "validation_error")
    lease = lease_default(services) if lease_seconds is None else int(lease_seconds)
    if not MIN_LEASE_SECONDS <= lease <= MAX_LEASE_SECONDS:
        raise SwarmError("lease_seconds must be between 1 and 86400", "validation_error")
    with db.session(data_dir) as conn:
        found = _resolve_task(conn, task_id)
        swarm = get_swarm(conn, found["swarm_id"])
        if swarm["state"] != "active":
            raise SwarmError(f"swarm {swarm['id']} is {swarm['state']}; claim needs an active swarm",
                             "invalid_state", state=swarm["state"], swarm_id=swarm["id"])
        recycled = recycle_expired(conn, swarm["id"], now_iso)
        task = _resolve_task(conn, f"{swarm['id']}:{found['id']}")
        tasks = all_tasks(conn, swarm["id"])
        by_id = {item["id"]: item for item in tasks}
        if task["status"] == "claimed":
            raise SwarmError(
                f"task {task['id']!r} is already claimed by {task['claimed_by']} until {task['lease_until']}",
                "invalid_state", commit=bool(recycled), cause="already_claimed",
                claimed_by=task["claimed_by"], lease_until=task["lease_until"],
            )
        if task["status"] in TERMINAL_TASK:
            raise SwarmError(f"task {task['id']!r} is {task['status']}; it cannot be claimed again",
                             "invalid_state", commit=bool(recycled), cause=f"task_{task['status']}")
        if task["status"] == "blocked" or _blocking_deps(task, by_id):
            blockers = _blocking_deps(task, by_id) or [d for d in task["depends_on"]
                                                       if by_id.get(d, {}).get("status") != "done"]
            raise SwarmError(f"task {task['id']!r} is blocked by {', '.join(blockers)}",
                             "invalid_state", commit=bool(recycled), cause="blocked",
                             blocked_by=", ".join(blockers))
        if not _deps_done(task, by_id):
            waiting = [dep for dep in task["depends_on"] if by_id.get(dep, {}).get("status") != "done"]
            raise SwarmError(f"task {task['id']!r} is not ready: waiting on {', '.join(waiting)}",
                             "invalid_state", commit=bool(recycled), cause="not_ready",
                             waiting_on=", ".join(waiting))
        attempt = task["attempts"] + 1
        lease_until = iso(now_dt + timedelta(seconds=lease))
        _set_task(conn, swarm["id"], task["id"], now_iso, status="claimed", claimed_by=who,
                  lease_until=lease_until, attempts=attempt)
        db.record_event(conn, swarm["id"], now_iso, "task_claimed", actor=who, task_id=task["id"],
                        detail={"attempt": attempt, "lease_seconds": lease, "lease_until": lease_until})
        task.update({"status": "claimed", "claimed_by": who, "lease_until": lease_until,
                     "attempts": attempt})
        brief = _task_brief(conn, swarm, task, by_id, now_iso=now_iso, lease_seconds=lease,
                            lease_until=lease_until)
        return {
            "task_id": task["id"],
            "swarm_id": swarm["id"],
            "status": "claimed",
            "claimed_by": who,
            "lease_seconds": lease,
            "lease_until": lease_until,
            "attempt": attempt,
            "max_attempts": task["max_attempts"],
            "recycled": [item["task_id"] for item in recycled],
            "budget": budget_status(swarm, now_iso),
            "brief": brief,
        }


def tick(data_dir: str, *, swarm_id: str, services: Any = None, now: str | None = None,
         use_llm: bool | None = None) -> dict[str, Any]:
    """Advance a swarm: recycle expired leases, promote ready tasks, block dependents,
    and optionally ask the model to triage the ready list (recorded as decisions)."""
    now_iso = iso(parse_now(now))
    with db.session(data_dir) as conn:
        swarm = get_swarm(conn, swarm_id)
        if swarm["state"] == "archived":
            raise SwarmError(f"swarm {swarm['id']} is archived; it cannot be ticked",
                             "invalid_state", state="archived", swarm_id=swarm["id"])
        budget = budget_status(swarm, now_iso)
        tasks = all_tasks(conn, swarm["id"])
        result: dict[str, Any] = {
            "swarm_id": swarm["id"], "at": now_iso, "state": swarm["state"],
            "paused": swarm["state"] != "active", "halted": budget["halted"],
            "halt_reason": budget["halt_reason"], "lease_expired": [], "newly_ready": [],
            "newly_blocked": [], "released": [], "ready": [], "counts": {}, "budget": budget,
            "llm": {"used": False, "reason": "paused"}, "decisions": [],
        }
        if swarm["state"] != "active":
            result["counts"] = _counts(tasks)
            result["ready"] = [{"task_id": task["id"], "title": task["title"], "role": task["role"],
                                "priority": task["priority"], "depends_on": task["depends_on"]}
                               for task in _ready_tasks(tasks)]
            result["next"] = f"swarm is {swarm['state']}; resume it with swarm_control action=resume"
            return result

        recycled = recycle_expired(conn, swarm["id"], now_iso)
        moved = refresh(conn, swarm["id"], now_iso)
        tasks = all_tasks(conn, swarm["id"])
        ready = _ready_tasks(tasks)
        result.update({
            "lease_expired": recycled,
            "newly_ready": moved["newly_ready"],
            "newly_blocked": moved["newly_blocked"],
            "released": moved["released"],
            "ready": [{"task_id": task["id"], "title": task["title"], "role": task["role"],
                       "priority": task["priority"], "depends_on": task["depends_on"]}
                      for task in ready],
            "counts": _counts(tasks),
        })

        llm_info: dict[str, Any]
        decisions: list[dict[str, Any]] = []
        if use_llm is False:
            llm_info = {"used": False, "reason": "disabled"}
        elif budget["halted"]:
            llm_info = {"used": False, "reason": "budget_exhausted", "halt_reason": budget["halt_reason"]}
        elif not llm.llm_enabled(services):
            llm_info = {"used": False, "reason": "llm_off"}
        elif not ready:
            llm_info = {"used": False, "reason": "no_ready_tasks"}
        elif services is None:
            llm_info = {"used": False, "reason": "unavailable"}
        else:
            triaged = llm.triage(services, swarm=swarm, ready=ready, allow=True)
            if triaged.get("ok"):
                usage = dict(swarm["usage"])
                usage["llm_calls"] = int(usage.get("llm_calls", 0)) + 1
                conn.execute("UPDATE swarms SET usage = ?, updated_at = ? WHERE id = ?",
                             (dumps(usage), now_iso, swarm["id"]))
                swarm["usage"] = usage
                actor = f"llm:{triaged.get('model') or 'model'}"
                for item in triaged["triage"]:
                    conn.execute(
                        "INSERT INTO decisions (swarm_id, task_id, ts, kind, actor, verdict, reason, detail) "
                        "VALUES (?, ?, ?, 'triage', ?, NULL, ?, ?)",
                        (swarm["id"], item["task_id"], now_iso, actor, item["next_action"],
                         dumps({"priority": item["priority"], "note": item["note"],
                                "model": triaged.get("model"), "provider": triaged.get("provider")})),
                    )
                    decisions.append(item)
                llm_info = {"used": True, "model": triaged.get("model"),
                            "provider": triaged.get("provider"), "decisions": len(decisions)}
                result["budget"] = budget_status(swarm, now_iso)
            else:
                llm_info = {"used": False, "reason": triaged.get("reason", "unavailable"),
                            "detail": triaged.get("detail")}
        result["llm"] = llm_info
        result["decisions"] = decisions
        result["next"] = ("ready tasks: " + ", ".join(item["task_id"] for item in result["ready"])
                          if result["ready"] else
                          ("all tasks done" if result["counts"]["done"] == result["counts"]["total"]
                           else "no ready tasks; check blockers with swarm_status"))
        return result


# ── submit & acceptance ──────────────────────────────────────────────────────


def _combined_text(summary: str, artifacts: list[dict[str, Any]], evidence: list[str]) -> str:
    parts = [summary]
    parts.extend(str(item.get("text") or "") for item in artifacts if item.get("type") == "text")
    parts.extend(evidence)
    return "\n".join(parts).lower()


def evaluate_criteria(criteria: list[str], *, summary: str, artifacts: list[dict[str, Any]],
                      evidence: list[str]) -> list[dict[str, Any]]:
    """Apply the deterministic acceptance checks.

    ``contains: <text>`` — summary, evidence or text artifacts must contain the text
    (case-insensitive); ``requires-evidence`` — at least one evidence item; ``min-evidence:N``
    — at least N evidence items. Any other criterion is advisory (recorded, left to review).
    """
    haystack = _combined_text(summary, artifacts, evidence)
    checks: list[dict[str, Any]] = []
    for raw in criteria or []:
        line = str(raw).strip()
        low = line.lower()
        if not line:
            continue
        if low.startswith("contains:"):
            needle = line.split(":", 1)[1].strip()
            if not needle:
                checks.append({"criterion": line, "kind": "contains", "ok": False,
                               "detail": "contains: needs text after the colon"})
                continue
            ok = needle.lower() in haystack
            checks.append({"criterion": line, "kind": "contains", "ok": ok,
                           "detail": f"{'found' if ok else 'missing'} {needle!r} in the summary/evidence/artifacts"})
        elif low in ("requires-evidence", "requires evidence"):
            ok = bool(evidence)
            checks.append({"criterion": line, "kind": "requires-evidence", "ok": ok,
                           "detail": f"{len(evidence)} evidence item(s)"})
        elif low.startswith("min-evidence:"):
            raw_n = line.split(":", 1)[1].strip()
            try:
                needed = int(raw_n)
            except ValueError:
                checks.append({"criterion": line, "kind": "min-evidence", "ok": False,
                               "detail": f"min-evidence needs a number, got {raw_n!r}"})
                continue
            ok = len(evidence) >= needed
            checks.append({"criterion": line, "kind": "min-evidence", "ok": ok,
                           "detail": f"{len(evidence)} evidence item(s), need {needed}"})
        else:
            checks.append({"criterion": line, "kind": "advisory", "ok": True,
                           "detail": "not a deterministic check; left to the reviewer"})
    return checks


def _artifact_entry(services: Any, raw: str) -> dict[str, Any]:
    """A text artifact, or a hashed file when the string names an existing policy-allowed file."""
    text = str(raw).strip()
    entry: dict[str, Any] = {"type": "text", "text": text[:MAX_ARTIFACT_TEXT]}
    if len(text) > MAX_ARTIFACT_TEXT:
        entry["truncated"] = True
    if not text or "\n" in text or len(text) >= 1024:
        return entry
    try:
        path = Path(text).expanduser()
        if not path.is_file():
            return entry
        if path.stat().st_size > MAX_ARTIFACT_BYTES:
            entry["note"] = "file not hashed: larger than 50 MiB"
            return entry
        resolved = str(path.resolve())
        policy = getattr(services, "policy", None)
        if policy is not None:
            denial = policy.check_read(resolved)
            if denial:
                entry["policy_denied"] = True
                entry["note"] = f"file not hashed: Eva's read policy refused it ({denial})"
                return entry
        digest, size = hash_file(resolved)
        return {"type": "file", "path": resolved, "sha256": digest, "size": size}
    except OSError:
        return entry


def submit(data_dir: str, *, task_id: str, agent: str, summary: str,
           artifacts: list[str] | None = None, evidence: list[str] | None = None,
           services: Any = None, now: str | None = None) -> dict[str, Any]:
    """Submit a claimed task: hash artifacts, apply acceptance checks, pass or rework it."""
    now_dt = parse_now(now)
    now_iso = iso(now_dt)
    who = " ".join(str(agent or "").split())
    if not who:
        raise SwarmError("agent is required: the name the task is claimed under", "invalid_input")
    body = str(summary or "").strip()
    if not body:
        raise SwarmError("summary is required: what did the agent do?", "validation_error")
    artifact_items = [_artifact_entry(services, str(item)) for item in (artifacts or [])
                      if str(item).strip()]
    evidence_items = [" ".join(str(item).split())[:1000] for item in (evidence or [])
                      if str(item).strip()]
    with db.session(data_dir) as conn:
        found = _resolve_task(conn, task_id)
        swarm = get_swarm(conn, found["swarm_id"])
        if swarm["state"] != "active":
            raise SwarmError(f"swarm {swarm['id']} is {swarm['state']}; submit needs an active swarm",
                             "invalid_state", state=swarm["state"], swarm_id=swarm["id"])
        task = found
        if task["status"] != "claimed":
            raise SwarmError(
                f"task {task['id']!r} is {task['status']}, not claimed; claim it before submitting",
                "invalid_state", cause="not_claimed", status=task["status"],
            )
        if task["lease_until"] and task["lease_until"] <= now_iso:
            _set_task(conn, swarm["id"], task["id"], now_iso, status="pending", claimed_by=None, lease_until=None)
            db.record_event(conn, swarm["id"], now_iso, "lease_expired", actor=task["claimed_by"],
                            task_id=task["id"],
                            detail={"attempts": task["attempts"], "lease_until": task["lease_until"]})
            raise SwarmError(
                f"lease on task {task['id']!r} expired at {task['lease_until']}; it is back to pending — claim it again",
                "invalid_state", commit=True, cause="lease_expired", lease_until=task["lease_until"],
            )
        if task["claimed_by"] != who:
            raise SwarmError(f"task {task['id']!r} is claimed by {task['claimed_by']}, not {who}",
                             "invalid_state", cause="not_claimed_by_agent", claimed_by=task["claimed_by"])
        checks = evaluate_criteria(task["acceptance"], summary=body, artifacts=artifact_items,
                                   evidence=evidence_items)
        failed = [check for check in checks if not check["ok"]]
        budget = budget_status(swarm, now_iso)
        reasons: list[str] = []
        llm_info: dict[str, Any]
        verdict = "pass"
        if failed:
            verdict = "rework"
            reasons = [f"acceptance criterion not met: {check['criterion']} ({check['detail']})"
                       for check in failed]
            llm_info = {"used": False, "reason": "deterministic_failed"}
        elif budget["halted"]:
            llm_info = {"used": False, "reason": "budget_exhausted", "halt_reason": budget["halt_reason"]}
        elif not llm.llm_enabled(services):
            llm_info = {"used": False, "reason": "llm_off"}
        elif services is None:
            llm_info = {"used": False, "reason": "unavailable"}
        else:
            judged = llm.verdict(services, task=task, swarm=swarm, summary=body,
                                 artifacts=artifact_items, evidence=evidence_items)
            if judged.get("ok"):
                verdict = judged["verdict"]
                reasons = judged["reasons"]
                usage = dict(swarm["usage"])
                usage["llm_calls"] = int(usage.get("llm_calls", 0)) + 1
                conn.execute("UPDATE swarms SET usage = ?, updated_at = ? WHERE id = ?",
                             (dumps(usage), now_iso, swarm["id"]))
                swarm["usage"] = usage
                actor = f"llm:{judged.get('model') or 'model'}"
                conn.execute(
                    "INSERT INTO decisions (swarm_id, task_id, ts, kind, actor, verdict, reason, detail) "
                    "VALUES (?, ?, ?, 'acceptance', ?, ?, ?, ?)",
                    (swarm["id"], task["id"], now_iso, actor, verdict, "; ".join(reasons)[:500],
                     dumps({"model": judged.get("model"), "provider": judged.get("provider")})),
                )
                llm_info = {"used": True, "verdict": verdict, "model": judged.get("model"),
                            "provider": judged.get("provider")}
            else:
                verdict = "pass"
                llm_info = {"used": False, "reason": judged.get("reason", "unavailable"),
                            "detail": judged.get("detail")}

        record = {"summary": body, "artifacts": artifact_items, "evidence": evidence_items,
                  "checks": checks, "verdict": verdict, "reasons": reasons,
                  "submitted_by": who, "submitted_at": now_iso}
        unblocked: list[str] = []
        escalations: list[dict[str, Any]] = []
        decision_id: int | None = None
        stored_verdict = verdict
        if verdict == "pass":
            _set_task(conn, swarm["id"], task["id"], now_iso, status="done", claimed_by=None,
                      lease_until=None, summary=body, artifacts=dumps(artifact_items),
                      evidence=dumps(evidence_items), verdict="pass", verdict_reason=None,
                      result=dumps(record), completed_at=now_iso)
            db.record_event(conn, swarm["id"], now_iso, "task_done", actor=who, task_id=task["id"],
                            detail={"attempts": task["attempts"], "artifacts": len(artifact_items),
                                    "evidence": len(evidence_items)})
            moved = refresh(conn, swarm["id"], now_iso)
            unblocked = moved["newly_ready"] + moved["released"]
            status_after = "done"
            hint = "done: dependents are unblocked" if unblocked else "done"
        elif task["attempts"] < task["max_attempts"]:
            _set_task(conn, swarm["id"], task["id"], now_iso, status="pending", claimed_by=None,
                      lease_until=None, summary=body, artifacts=dumps(artifact_items),
                      evidence=dumps(evidence_items), verdict=stored_verdict,
                      verdict_reason="; ".join(reasons)[:500], result=dumps(record))
            db.record_event(conn, swarm["id"], now_iso, "task_rework", actor=who, task_id=task["id"],
                            detail={"verdict": verdict, "attempts": task["attempts"],
                                    "max_attempts": task["max_attempts"], "reasons": reasons[:5]})
            status_after = "pending"
            hint = (f"rework: {task['max_attempts'] - task['attempts']} attempt(s) left — "
                    f"claim it again when the fixes are in")
        else:
            _set_task(conn, swarm["id"], task["id"], now_iso, status="dead_letter", claimed_by=None,
                      lease_until=None, summary=body, artifacts=dumps(artifact_items),
                      evidence=dumps(evidence_items), verdict=stored_verdict,
                      verdict_reason="; ".join(reasons)[:500], result=dumps(record))
            db.record_event(conn, swarm["id"], now_iso, "task_dead_letter", actor=who,
                            task_id=task["id"],
                            detail={"verdict": verdict, "attempts": task["attempts"],
                                    "reasons": reasons[:5]})
            cursor = conn.execute(
                "INSERT INTO decisions (swarm_id, task_id, ts, kind, actor, verdict, reason, detail) "
                "VALUES (?, ?, ?, 'escalation', 'system:swarm-ops', ?, ?, ?)",
                (swarm["id"], task["id"], now_iso, verdict, "; ".join(reasons)[:500],
                 dumps({"attempts": task["attempts"], "max_attempts": task["max_attempts"]})),
            )
            decision_id = int(cursor.lastrowid)
            escalations = [{"task_id": task["id"], "title": task["title"], "role": task["role"],
                            "attempts": task["attempts"], "max_attempts": task["max_attempts"],
                            "verdict": verdict, "reasons": reasons}]
            moved = refresh(conn, swarm["id"], now_iso)
            unblocked = moved["released"]
            status_after = "dead_letter"
            hint = ("dead_letter: max attempts reached — escalate with swarm_verify "
                    "verdict=pass|rework|fail or start a new swarm")
        return {
            "swarm_id": swarm["id"],
            "task_id": task["id"],
            "verdict": verdict,
            "status": status_after,
            "attempts": task["attempts"],
            "max_attempts": task["max_attempts"],
            "checks": checks,
            "reasons": reasons,
            "llm": llm_info,
            "artifacts": artifact_items,
            "evidence_count": len(evidence_items),
            "unblocked": unblocked,
            "escalations": escalations,
            "decision_id": decision_id,
            "budget": budget_status(swarm, now_iso),
            "next": hint,
        }


def verify(data_dir: str, *, task_id: str, verdict: str, reason: str, reviewer: str,
           now: str | None = None) -> dict[str, Any]:
    """Explicit override: record the reviewer's decision and force pass/rework/fail."""
    now_iso = iso(parse_now(now))
    choice = str(verdict or "").strip().lower()
    if choice not in ("pass", "rework", "fail"):
        raise SwarmError("verdict must be pass, rework or fail", "validation_error")
    who = " ".join(str(reviewer or "").split())
    why = " ".join(str(reason or "").split())
    if not who:
        raise SwarmError("reviewer is required: who made this call", "invalid_input")
    if not why:
        raise SwarmError("reason is required: why this verdict?", "validation_error")
    with db.session(data_dir) as conn:
        task = _resolve_task(conn, task_id)
        swarm = get_swarm(conn, task["swarm_id"])
        if swarm["state"] == "archived":
            raise SwarmError(f"swarm {swarm['id']} is archived; it is read-only",
                             "invalid_state", state="archived", swarm_id=swarm["id"])
        cursor = conn.execute(
            "INSERT INTO decisions (swarm_id, task_id, ts, kind, actor, verdict, reason, detail) "
            "VALUES (?, ?, ?, 'verify', ?, ?, ?, ?)",
            (swarm["id"], task["id"], now_iso, who, choice, why[:1000],
             dumps({"previous_status": task["status"], "attempts": task["attempts"]})),
        )
        decision_id = int(cursor.lastrowid)
        if choice == "pass":
            new_status = "done"
            _set_task(conn, swarm["id"], task["id"], now_iso, status="done", claimed_by=None,
                      lease_until=None, verdict="pass", verdict_reason=why[:500],
                      completed_at=task["completed_at"] or now_iso)
        elif choice == "rework":
            new_status = "pending"
            _set_task(conn, swarm["id"], task["id"], now_iso, status="pending", claimed_by=None,
                      lease_until=None, verdict="rework", verdict_reason=why[:500])
        else:
            new_status = "failed"
            _set_task(conn, swarm["id"], task["id"], now_iso, status="failed", claimed_by=None,
                      lease_until=None, verdict="fail", verdict_reason=why[:500])
        db.record_event(conn, swarm["id"], now_iso, "task_verified", actor=who, task_id=task["id"],
                        detail={"verdict": choice, "status": new_status, "reason": why[:200]})
        moved = refresh(conn, swarm["id"], now_iso) if new_status in ("done", "failed") else {
            "newly_ready": [], "newly_blocked": [], "released": []}
    return {
        "swarm_id": swarm["id"],
        "task_id": task["id"],
        "verdict": choice,
        "status": new_status,
        "reviewer": who,
        "reason": why,
        "decision_id": decision_id,
        "unblocked": moved["newly_ready"] + moved["released"],
        "blocked": moved["newly_blocked"],
    }


# ── control ──────────────────────────────────────────────────────────────────


def control(data_dir: str, *, swarm_id: str, action: str, note: str | None = None,
            by: str | None = None, now: str | None = None, services: Any = None) -> dict[str, Any]:
    """pause | resume | archive a swarm."""
    now_iso = iso(parse_now(now))
    act = str(action or "").strip().lower()
    if act not in ("pause", "resume", "archive"):
        raise SwarmError("action must be pause, resume or archive", "validation_error")
    actor = " ".join(str(by or "").split()) or "orchestrator"
    with db.session(data_dir) as conn:
        swarm = get_swarm(conn, swarm_id)
        previous = swarm["state"]
        changed = False
        unblocked: list[str] = []
        autopilot_disabled = False
        if act == "pause":
            new_state = "paused"
            if previous == "archived":
                raise SwarmError(f"swarm {swarm['id']} is archived; it cannot be paused",
                                 "invalid_state", state="archived", swarm_id=swarm["id"])
            if previous != "paused":
                changed = True
                db.record_event(conn, swarm["id"], now_iso, "swarm_paused", actor=actor,
                                detail={"note": note} if note else {})
        elif act == "resume":
            if previous == "archived":
                raise SwarmError(
                    f"swarm {swarm['id']} is archived; archived swarms cannot be resumed — create a new swarm",
                    "invalid_state", state="archived", swarm_id=swarm["id"])
            new_state = "active"
            if previous != "active":
                changed = True
                db.record_event(conn, swarm["id"], now_iso, "swarm_resumed", actor=actor,
                                detail={"note": note} if note else {})
        else:
            new_state = "archived"
            if previous != "archived":
                changed = True
                db.record_event(conn, swarm["id"], now_iso, "swarm_archived", actor=actor,
                                detail={"note": note} if note else {})
        if changed:
            conn.execute("UPDATE swarms SET state = ?, updated_at = ? WHERE id = ?",
                         (new_state, now_iso, swarm["id"]))
            swarm["state"] = new_state
        if new_state == "active" and changed:
            moved = refresh(conn, swarm["id"], now_iso)
            unblocked = moved["newly_ready"] + moved["released"]
        if act == "archive" and (swarm["autopilot"] or {}).get("enabled"):
            # Archived swarms are read-only: drop the autopilot job and clear the flag.
            ap = dict(swarm["autopilot"] or {})
            old_job_id = ap.get("job_id")
            ap.update({"enabled": False, "job_id": None, "schedule": None, "updated_at": now_iso})
            conn.execute("UPDATE swarms SET autopilot = ?, updated_at = ? WHERE id = ?",
                         (dumps(ap), now_iso, swarm["id"]))
            autopilot_disabled = True
            _remove_cron_jobs(services, swarm["id"], [str(old_job_id)] if old_job_id else [])
        return {
            "swarm_id": swarm["id"], "action": act, "state": new_state,
            "previous_state": previous, "changed": changed, "note": note or "",
            "unblocked": unblocked, "autopilot_disabled": autopilot_disabled,
        }


# ── autopilot (Eva cron via services.cron) ───────────────────────────────────


def autopilot_name(swarm_id: str) -> str:
    return f"{CRON_NAME_PREFIX}{swarm_id}"


def autopilot_prompt(swarm: dict[str, Any]) -> str:
    return (
        f"Swarm Ops autopilot tick for swarm {swarm['id']} ({swarm['name']}): run "
        f"`eva swarm tick {swarm['id']}` in the terminal, then report only exceptions — "
        f"dead-lettered tasks, expired leases, a budget halt or a paused swarm. Do not claim, "
        f"submit or verify tasks from this job."
    )


def _cron_probe(services: Any) -> Any:
    """The cron service when it actually answers, else None (FakeServices without cron raises)."""
    cron = getattr(services, "cron", None)
    if cron is None:
        return None
    try:
        cron.list()
        return cron
    except Exception:
        return None


def _cron_call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except SwarmError:
        raise
    except PermissionError as exc:
        raise SwarmError(f"Eva's cron service refused the job: {exc}", "not_configured") from exc
    except RuntimeError as exc:
        raise SwarmError(f"Eva's cron service is not available: {exc}", "not_configured") from exc
    except ValueError as exc:
        raise SwarmError(f"Eva's cron service rejected the job: {exc}", "validation_error") from exc


def _remove_cron_jobs(services: Any, swarm_id: str, job_ids: list[str] | None = None) -> list[str]:
    """Best-effort removal of this swarm's autopilot job(s); returns the ids removed."""
    cron = _cron_probe(services)
    if cron is None:
        return []
    name = autopilot_name(swarm_id)
    ids: list[str] = [str(job) for job in (job_ids or []) if job]
    try:
        for job in cron.list():
            if str(getattr(job, "name", "")) == name and str(job.id) not in ids:
                ids.append(str(job.id))
    except Exception:
        pass
    removed: list[str] = []
    for job_id in ids:
        try:
            cron.remove(job_id)
            removed.append(job_id)
        except LookupError:
            continue
        except Exception:
            continue
    return removed


def _autopilot_job_view(services: Any, job_id: str | None) -> dict[str, Any] | None:
    cron = _cron_probe(services)
    if cron is None or not job_id:
        return None
    try:
        job = cron.get(str(job_id))
    except Exception:
        return None
    if job is None:
        return None
    return {"id": str(job.id), "name": str(getattr(job, "name", "") or ""),
            "schedule": str(getattr(job, "schedule", "") or ""),
            "state": str(getattr(job, "state", "") or ""),
            "next_run_at": getattr(job, "next_run_at", None)}


def autopilot(data_dir: str, *, swarm_id: str, action: str, services: Any = None,
              minutes: int | None = None, now: str | None = None) -> dict[str, Any]:
    """status | enable | disable the Eva cron job that ticks this swarm every N minutes."""
    now_iso = iso(parse_now(now))
    act = str(action or "").strip().lower()
    if act not in ("status", "enable", "disable"):
        raise SwarmError("action must be status, enable or disable", "validation_error")
    with db.session(data_dir) as conn:
        swarm = get_swarm(conn, swarm_id)
        ap = dict(swarm["autopilot"] or {})
        name = autopilot_name(swarm["id"])
        if act == "status":
            cron = _cron_probe(services)
            return {"swarm_id": swarm["id"], "action": "status", "enabled": bool(ap.get("enabled")),
                    "minutes": ap.get("minutes"), "job_name": name,
                    "job": _autopilot_job_view(services, ap.get("job_id")),
                    "cron_available": cron is not None,
                    "budget": budget_status(swarm, now_iso)}
        if act == "enable":
            if swarm["state"] == "archived":
                raise SwarmError(f"swarm {swarm['id']} is archived; autopilot cannot be enabled",
                                 "invalid_state", state="archived", swarm_id=swarm["id"])
            if minutes is None:
                minutes = ap.get("minutes") or _setting(services, "autopilot_minutes", 15)
            try:
                minutes = int(minutes)
            except (TypeError, ValueError) as exc:
                raise SwarmError("minutes must be an integer between 1 and 1440", "validation_error") from exc
            if not 1 <= minutes <= 1440:
                raise SwarmError("minutes must be between 1 and 1440", "validation_error")
            cron = getattr(services, "cron", None)
            if cron is None:
                raise SwarmError(
                    "Eva's cron service is not available in this runtime; autopilot was not enabled",
                    "not_configured", swarm_id=swarm["id"])
            schedule = f"every {minutes}m"
            job = _cron_call(cron.ensure_named, name, schedule, autopilot_prompt(swarm), deliver="local")
            if str(getattr(job, "schedule", "") or "") != schedule:
                job = _cron_call(cron.update, job.id, schedule=schedule)
            job_id = str(job.id)
            ap.update({"enabled": True, "minutes": minutes, "job_id": job_id,
                       "schedule": schedule, "updated_at": now_iso})
            conn.execute("UPDATE swarms SET autopilot = ?, updated_at = ? WHERE id = ?",
                         (dumps(ap), now_iso, swarm["id"]))
            db.record_event(conn, swarm["id"], now_iso, "autopilot_enabled", actor="orchestrator",
                            detail={"minutes": minutes, "job_id": job_id, "name": name})
            return {"swarm_id": swarm["id"], "action": "enable", "enabled": True,
                    "minutes": minutes, "job_name": name, "schedule": schedule,
                    "job": _autopilot_job_view(services, job_id), "cron_available": True}
        # disable
        cron = getattr(services, "cron", None)
        if cron is None:
            raise SwarmError(
                "Eva's cron service is not available; the autopilot job cannot be removed here",
                "not_configured", swarm_id=swarm["id"])
        _cron_call(cron.list)  # maps a refused/unavailable service to not_configured before touching the flag
        removed = _remove_cron_jobs(services, swarm["id"], [str(ap.get("job_id"))] if ap.get("job_id") else [])
        ap.update({"enabled": False, "job_id": None, "schedule": None, "updated_at": now_iso})
        conn.execute("UPDATE swarms SET autopilot = ?, updated_at = ? WHERE id = ?",
                     (dumps(ap), now_iso, swarm["id"]))
        db.record_event(conn, swarm["id"], now_iso, "autopilot_disabled", actor="orchestrator",
                        detail={"removed_job_ids": removed})
        return {"swarm_id": swarm["id"], "action": "disable", "enabled": False,
                "minutes": ap.get("minutes"), "job_name": name, "removed_job_ids": removed,
                "cron_available": True}
