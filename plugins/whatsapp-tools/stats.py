"""Deterministic statistics over a parsed WhatsApp export."""

from __future__ import annotations

from datetime import date
from typing import Any

__all__ = ["compute_stats"]


def _weekday(day: str) -> str | None:
    try:
        return date.fromisoformat(day).strftime("%A")
    except (ValueError, TypeError):
        return None


def _empty_participant(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "messages": 0,
        "text": 0,
        "media": 0,
        "deleted": 0,
        "edited": 0,
        "chars": 0,
        "first": None,
        "last": None,
        "_first_ts": None,
        "_last_ts": None,
    }


def _hour_of(message: dict[str, Any]) -> int | None:
    stamp = str(message.get("time") or "")
    try:
        hour = int(stamp[:2])
    except (TypeError, ValueError):
        return None
    return hour if 0 <= hour <= 23 else None


def compute_stats(parsed: dict[str, Any]) -> dict[str, Any]:
    """Count messages per participant and day, busiest hours, and media totals.

    System notices have no sender: they are counted under ``system`` in
    :func:`per_day` totals and excluded from authored message counts,
    ``per_participant`` and ``by_hour``.
    """
    messages = parsed.get("messages") or []
    participants: dict[str, dict[str, Any]] = {}
    per_day: dict[str, dict[str, Any]] = {}
    by_hour = [{"hour": hour, "messages": 0} for hour in range(24)]
    media_total = 0
    media_by_kind: dict[str, int] = {}
    media_by_participant: dict[str, int] = {}
    authored_total = 0

    for message in messages:
        kind = message.get("type") or "text"
        sender = message.get("sender")
        day = str(message.get("date") or "unknown")
        bucket = per_day.get(day)
        if bucket is None:
            bucket = {
                "date": day,
                "weekday": _weekday(day) if day != "unknown" else None,
                "messages": 0,
                "text": 0,
                "media": 0,
                "deleted": 0,
                "system": 0,
                "edited": 0,
                "by_participant": {},
            }
            per_day[day] = bucket
        if kind == "system":
            bucket["system"] += 1
            continue

        authored_total += 1
        bucket["messages"] += 1
        if kind in ("text", "media", "deleted"):
            bucket[kind] += 1
        if message.get("edited"):
            bucket["edited"] += 1

        hour = _hour_of(message)
        if hour is not None:
            by_hour[hour]["messages"] += 1

        if sender:
            bucket["by_participant"][sender] = bucket["by_participant"].get(sender, 0) + 1
            entry = participants.get(sender)
            if entry is None:
                entry = _empty_participant(sender)
                participants[sender] = entry
            entry["messages"] += 1
            if kind in ("text", "media", "deleted"):
                entry[kind] += 1
            if message.get("edited"):
                entry["edited"] += 1
            entry["chars"] += len(str(message.get("text") or ""))
            ts = message.get("ts")
            if entry["_first_ts"] is None or (ts is not None and ts < entry["_first_ts"]):
                entry["_first_ts"] = ts
                entry["first"] = message.get("iso")
            if entry["_last_ts"] is None or (ts is not None and ts > entry["_last_ts"]):
                entry["_last_ts"] = ts
                entry["last"] = message.get("iso")

        if kind == "media":
            media_total += 1
            media_kind = str(message.get("media") or "media")
            media_by_kind[media_kind] = media_by_kind.get(media_kind, 0) + 1
            if sender:
                media_by_participant[sender] = media_by_participant.get(sender, 0) + 1

    participant_rows: list[dict[str, Any]] = []
    for entry in sorted(participants.values(), key=lambda item: (-item["messages"], item["name"].casefold())):
        row = {key: value for key, value in entry.items() if not key.startswith("_")}
        row_ordered = {
            "name": row["name"],
            "messages": row["messages"],
            "share": round(row["messages"] / authored_total, 4) if authored_total else 0.0,
            "text": row["text"],
            "media": row["media"],
            "deleted": row["deleted"],
            "edited": row["edited"],
            "chars": row["chars"],
            "first": row["first"],
            "last": row["last"],
        }
        participant_rows.append(row_ordered)

    daily: list[dict[str, Any]] = []
    for day in sorted(per_day):
        bucket = per_day[day]
        bucket["by_participant"] = {
            name: count
            for name, count in sorted(bucket["by_participant"].items(), key=lambda kv: (-kv[1], kv[0].casefold()))
        }
        daily.append(bucket)

    busiest_hours = sorted(
        (entry for entry in by_hour if entry["messages"] > 0),
        key=lambda entry: (-entry["messages"], entry["hour"]),
    )[:3]

    busiest_day: dict[str, Any] | None = None
    if authored_total and daily:
        top = sorted(daily, key=lambda item: (-item["messages"], item["date"]))[0]
        if top["messages"] > 0:
            busiest_day = {"date": top["date"], "messages": top["messages"]}

    return {
        "path": parsed.get("path"),
        "file_name": parsed.get("file_name"),
        "format": parsed.get("format"),
        "date_order": parsed.get("date_order"),
        "timezone": parsed.get("timezone"),
        "message_count": parsed.get("message_count", len(messages)),
        "total_messages": parsed.get("total_messages", len(messages)),
        "truncated": bool(parsed.get("truncated")),
        "participants": parsed.get("participants") or [],
        "participant_counts": parsed.get("participant_counts") or {},
        "date_range": parsed.get("date_range") or {},
        "counts": parsed.get("counts") or {},
        "authored_count": authored_total,
        "day_count": len(daily),
        "per_participant": participant_rows,
        "per_day": daily,
        "by_hour": by_hour,
        "busiest_hours": busiest_hours,
        "busiest_day": busiest_day,
        "media": {
            "total": media_total,
            "by_kind": dict(sorted(media_by_kind.items())),
            "by_participant": {
                name: count
                for name, count in sorted(
                    media_by_participant.items(), key=lambda kv: (-kv[1], kv[0].casefold())
                )
            },
        },
        "warnings": parsed.get("warnings") or [],
    }