"""Dry-run check of routines an import just created as cron jobs: read-only, nothing runs.

For each imported routine it reads the stored job back through Eva's cron service and says, before
the user resumes it: whether it can fire now, when it would next run (in its own pinned zone and in
this computer's local time), where results would go, and what it needs that is not set up here
(accounts left in the source product, skills the routine names that were not imported).  It never
resumes, runs or edits a job, and never touches the source product.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def rehearse(report: dict[str, Any], cron) -> list[dict[str, Any]]:
    """One row per routine the import created; empty when it created none."""
    items = report.get("items", [])
    jobs = [i for i in items if i.get("kind") == "routine" and i.get("status") == "imported" and i.get("job_id")]
    if not jobs or cron is None:
        return []

    target = Path(report.get("target") or ".")
    rows = []
    for item in jobs:
        job = cron.get(str(item["job_id"]))
        rows.append({
            "routine": item.get("job_name") or getattr(job, "name", None) or item.get("destination"),
            "job_id": item["job_id"],
            "armed": bool(job is not None and getattr(job, "state", "") == "scheduled"),
            "zone": (getattr(job, "timezone", None) or ""),
            "next": _next_occurrence(cron, job),
            "deliver": str(getattr(job, "deliver", None) or "local"),
            "output": str(getattr(job, "output_dir", "") or target / "cron" / "output" / str(item["job_id"])),
            "accounts": _unconnected_accounts(items, item.get("bot_source")),
            "missing_skills": list(item.get("missing_skills") or []),
        })
    return rows


def _next_occurrence(cron, job) -> Optional[datetime]:
    """When the job would fire if resumed now, in the job's pinned zone."""
    if job is None:
        return None
    value = cron.next_run(job)
    if not value:
        return None
    # An interval or a one-shot comes back in the profile's zone, not the pinned one it is labelled with.
    try:
        nxt, zone = datetime.fromisoformat(str(value)), getattr(job, "timezone", None)
    except ValueError:
        return None
    try:
        return nxt.astimezone(ZoneInfo(zone)) if zone else nxt
    except (ZoneInfoNotFoundError, ValueError):
        return nxt


def _unconnected_accounts(items: list[dict[str, Any]], bot_source: Optional[str]) -> list[str]:
    """Apps the routine's own Bot left behind because their login lives in the source product."""
    return [name for i in items if i.get("kind") == "apps" and i.get("status") == "skipped"
            and bot_source and i.get("source") == bot_source for name in i.get("apps") or []]


def format_rows(rows: list[dict[str, Any]]) -> list[str]:
    """The rehearsal as plain lines for the import's next-steps report."""
    lines = []
    for row in rows:
        lines.append(f"{row['routine']}:")
        state = "ACTIVE: it can fire" if row["armed"] else "paused: nothing fires until you resume it"
        lines.append(f"  state: {state}")
        nxt = row["next"]
        if nxt is None:
            lines.append("  next run if resumed now: none (no further occurrence)")
        else:
            local = nxt.astimezone()
            zone = f" ({row['zone']})" if row["zone"] else ""
            lines.append(f"  next run if resumed now: {nxt:%a %Y-%m-%d %H:%M}{zone}"
                         f" = {local:%a %Y-%m-%d %H:%M} {local.tzname()} on this computer")
        if row["deliver"] == "local":
            lines.append(f"  results go to: {row['output']}/ (no messaging channel set up in this profile)")
        else:
            lines.append(f"  results go to: {row['deliver']} (this profile's home channel)")
        if row["accounts"]:
            lines.append("  not connected here (sign in before resuming if the routine uses them): "
                         + ", ".join(row["accounts"]))
        if row["missing_skills"]:
            lines.append("  skills it names that were not imported: " + ", ".join(row["missing_skills"]))
    return lines
