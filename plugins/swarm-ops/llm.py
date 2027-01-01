"""Optional LLM helpers: tick triage, acceptance verdict and blueprint drafting.

Every call goes through ``services.llm.structured`` with a strict JSON schema (and
``purpose="swarm_ops_*"``) so Eva's configured provider handles routing and billing. Nothing
here is required: callers check the swarm budget first and every failure comes back as
``{"ok": False, "reason": ...}`` so the deterministic path continues unchanged.
"""

from __future__ import annotations

import json
from typing import Any

from .blueprints import PRIORITIES, ROLE_KINDS

_PURPOSE_TRIAGE = "swarm_ops_tick_triage"
_PURPOSE_VERDICT = "swarm_ops_acceptance"
_PURPOSE_FACTORY = "swarm_ops_factory"

TRIAGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "triage": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string"},
                    "next_action": {"type": "string"},
                    "priority": {"type": "string", "enum": list(PRIORITIES)},
                    "note": {"type": "string"},
                },
                "required": ["task_id", "next_action", "priority", "note"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["triage"],
    "additionalProperties": False,
}

VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "rework", "fail"]},
        "reasons": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["verdict", "reasons"],
    "additionalProperties": False,
}

FACTORY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "description": {"type": "string"},
        "roles": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "kind": {"type": "string", "enum": list(ROLE_KINDS)},
                },
                "required": ["name", "kind"],
                "additionalProperties": False,
            },
        },
        "tasks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "role": {"type": "string"},
                    "depends_on": {"type": "array", "items": {"type": "string"}},
                    "acceptance": {"type": "array", "items": {"type": "string"}},
                    "priority": {"type": "string", "enum": list(PRIORITIES)},
                },
                "required": ["id", "title", "description", "role", "depends_on", "acceptance", "priority"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["title", "description", "roles", "tasks"],
    "additionalProperties": False,
}


def llm_enabled(services: Any) -> bool:
    """The plugin setting ``llm_assist`` (default ``auto``) can switch LLM assist off entirely."""
    if services is None:
        return False
    try:
        value = services.settings.get("llm_assist", "auto")
    except Exception:
        value = "auto"
    return str(value or "auto").strip().lower() != "off"


def _completion(services: Any, instructions: str, inputs: list[str], schema: dict[str, Any], *,
                purpose: str, system: str, max_tokens: int) -> tuple[dict[str, Any] | None, str | None]:
    try:
        completion = services.llm.structured(
            instructions, inputs, schema=schema, system=system, purpose=purpose,
            temperature=0.0, max_tokens=max_tokens,
        )
    except Exception as exc:  # no provider, provider error, schema mismatch
        return None, f"{type(exc).__name__}: {exc}"[:200]
    data = getattr(completion, "data", None)
    if data is None:
        text = str(getattr(completion, "text", "") or "").strip()
        try:
            data = json.loads(text)
        except ValueError:
            return None, "invalid_response"
    if not isinstance(data, dict):
        return None, "invalid_response"
    return {
        "data": data,
        "model": str(getattr(completion, "model", "") or ""),
        "provider": str(getattr(completion, "provider", "") or ""),
    }, None


def triage(services: Any, *, swarm: dict[str, Any], ready: list[dict[str, Any]],
           allow: bool = True) -> dict[str, Any]:
    """Ask for a next_action / priority / note per ready task."""
    if not allow or not llm_enabled(services):
        return {"ok": False, "reason": "llm_off"}
    lines = [f"Swarm: {swarm['name']} ({swarm['id']}), blueprint {swarm['blueprint']}."]
    lines.append("Ready tasks:")
    for task in ready:
        lines.append(
            f"- task_id={task['id']} | role={task['role']} | priority={task['priority']} | "
            f"attempts={task['attempts']}/{task['max_attempts']} | depends_on={','.join(task['depends_on']) or '-'} | "
            f"title={task['title']} | acceptance={'; '.join(task['acceptance']) or '-'}"
        )
    result, error = _completion(
        services,
        "Triage the ready tasks of this swarm. For each task_id return the single best "
        "next_action (one imperative sentence), a priority of high, medium or low, and a short "
        "note explaining the ordering. Return one entry per ready task_id and nothing else.",
        ["\n".join(lines)],
        TRIAGE_SCHEMA,
        purpose=_PURPOSE_TRIAGE,
        system="You are a swarm orchestrator triaging a task graph. Answer with JSON only.",
        max_tokens=700,
    )
    if result is None:
        return {"ok": False, "reason": "unavailable" if error and ":" in error else (error or "unavailable"),
                "detail": error}
    items = result["data"].get("triage")
    if not isinstance(items, list):
        return {"ok": False, "reason": "invalid_response", "detail": "triage is not a list"}
    known = {task["id"]: task for task in ready}
    decisions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        task_id = str(item.get("task_id") or "").strip()
        if task_id not in known or task_id in seen:
            continue
        seen.add(task_id)
        priority = str(item.get("priority") or "").strip().lower()
        if priority not in PRIORITIES:
            priority = known[task_id]["priority"]
        decisions.append({
            "task_id": task_id,
            "next_action": str(item.get("next_action") or "").strip()[:300],
            "priority": priority,
            "note": str(item.get("note") or "").strip()[:400],
        })
    if not decisions:
        return {"ok": False, "reason": "invalid_response", "detail": "no ready task ids in the triage"}
    return {"ok": True, "triage": decisions, "model": result["model"], "provider": result["provider"]}


def verdict(services: Any, *, task: dict[str, Any], swarm: dict[str, Any], summary: str,
            artifacts: list[dict[str, Any]], evidence: list[str]) -> dict[str, Any]:
    """Ask for a strict pass/rework/fail acceptance verdict on a submission."""
    if not llm_enabled(services):
        return {"ok": False, "reason": "llm_off"}
    artifact_lines = []
    for item in artifacts:
        if item.get("type") == "file":
            artifact_lines.append(f"- file {item.get('path')} (sha256 {str(item.get('sha256'))[:16]}…, {item.get('size')} bytes)")
        else:
            artifact_lines.append(f"- text: {str(item.get('text') or '')[:400]}")
    evidence_lines = [f"- {item[:400]}" for item in evidence] or ["- none"]
    prompt = "\n".join([
        f"Swarm: {swarm['name']} ({swarm['id']}), blueprint {swarm['blueprint']}.",
        f"Task: {task['id']} — {task['title']} (role {task['role']}, attempt {task['attempts']}/{task['max_attempts']})",
        f"Description: {task['description']}",
        "Acceptance criteria:",
        *([f"- {item}" for item in task["acceptance"]] or ["- none beyond a complete submission"]),
        "Submission summary:",
        summary[:2000],
        "Artifacts:",
        *(artifact_lines or ["- none"]),
        "Evidence:",
        *evidence_lines,
    ])
    result, error = _completion(
        services,
        "Judge this task submission against its acceptance criteria. Return pass when the "
        "criteria are met and the evidence supports the summary, rework when the work can be "
        "fixed with another attempt, fail when it cannot succeed. Give short concrete reasons.",
        [prompt],
        VERDICT_SCHEMA,
        purpose=_PURPOSE_VERDICT,
        system="You are a strict, fair verifier of task submissions. Answer with JSON only.",
        max_tokens=500,
    )
    if result is None:
        return {"ok": False, "reason": "unavailable" if error and ":" in error else (error or "unavailable"),
                "detail": error}
    data = result["data"]
    choice = str(data.get("verdict") or "").strip().lower()
    if choice not in ("pass", "rework", "fail"):
        return {"ok": False, "reason": "invalid_response", "detail": f"verdict {choice!r} is not pass/rework/fail"}
    raw_reasons = data.get("reasons") or []
    if isinstance(raw_reasons, str):
        raw_reasons = [raw_reasons]
    reasons = [" ".join(str(item).split())[:300] for item in raw_reasons if str(item).strip()][:6]
    return {"ok": True, "verdict": choice, "reasons": reasons, "model": result["model"],
            "provider": result["provider"]}


def draft_blueprint(services: Any, spec: str, slug: str) -> dict[str, Any] | None:
    """Ask for a blueprint draft from a one-line spec; ``None`` when no model answers."""
    if not llm_enabled(services):
        return None
    result, _error = _completion(
        services,
        "Turn this one-line spec into a small task-graph blueprint: 4-6 roles chosen from "
        "planner, researcher, worker, verifier, critic, scribe; 4-6 tasks forming a DAG with "
        "lower_snake_case ids, depends_on references and acceptance criteria drawn from "
        "'contains: <text>', 'requires-evidence' and 'min-evidence:N' where useful.",
        [f"Spec: {spec}"],
        FACTORY_SCHEMA,
        purpose=_PURPOSE_FACTORY,
        system="You design compact, realistic task graphs. Answer with JSON only.",
        max_tokens=1200,
    )
    if result is None:
        return None
    data = result["data"]
    if not isinstance(data.get("roles"), list) or not isinstance(data.get("tasks"), list):
        return None
    return {"id": slug, "title": str(data.get("title") or "").strip() or slug.replace("-", " ").title(),
            "description": str(data.get("description") or "").strip(),
            "roles": data["roles"], "tasks": data["tasks"]}
