"""Plain-text CLI summaries for whatsapp-tools."""

from __future__ import annotations

from datetime import datetime
from typing import Any

__all__ = ["export_written_summary", "parse_summary", "stats_summary"]


def _format_label(value: Any) -> str:
    return {"android": "Android export", "ios": "iOS export"}.get(str(value or "").lower(), "chat export")


def _short(envelope: Any) -> str:
    try:
        return datetime.fromisoformat(str(envelope)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return str(envelope)


def _window_text(window: dict[str, Any]) -> str:
    parts: list[str] = []
    if window.get("since"):
        parts.append(f"since {window['since']}")
    if window.get("until"):
        parts.append(f"until {window['until']}")
    first, last = window.get("first"), window.get("last")
    if first and last:
        parts.append(f"{_short(first)} → {_short(last)}")
    elif first:
        parts.append(f"from {_short(first)}")
    elif last:
        parts.append(f"through {_short(last)}")
    return "; ".join(parts) or "all messages"


def parse_summary(result: dict[str, Any]) -> str:
    counts = result.get("counts") or {}
    authored = counts.get("text", 0) + counts.get("media", 0) + counts.get("deleted", 0)
    lines = [
        f"File: {result.get('path')}",
        f"Format: {_format_label(result.get('format'))} (date order {result.get('date_order')}, "
        f"timezone {result.get('timezone')})",
    ]
    count_line = (
        f"Messages: {result.get('message_count')} ({authored} authored: "
        f"text {counts.get('text', 0)}, media {counts.get('media', 0)}, deleted {counts.get('deleted', 0)}; "
        f"{counts.get('system', 0)} system; {counts.get('edited', 0)} edited)"
    )
    if result.get("truncated"):
        count_line += f" — truncated from {result.get('total_messages')} (max_messages limit)"
    lines.append(count_line)
    participants = result.get("participants") or []
    participant_counts = result.get("participant_counts") or {}
    if participants:
        lines.append(
            "Participants: " + ", ".join(f"{name} ({participant_counts.get(name, 0)})" for name in participants)
        )
    else:
        lines.append("Participants: none")
    date_range = result.get("date_range") or {}
    if date_range.get("first"):
        lines.append(f"Date range: {date_range.get('first')} → {date_range.get('last')}")
    if result.get("preamble"):
        lines.append(f"Preamble: {result['preamble']}")
    for warning in result.get("warnings") or []:
        lines.append(f"Warning: {warning}")
    return "\n".join(lines)


def stats_summary(result: dict[str, Any]) -> str:
    counts = result.get("counts") or {}
    lines = [
        f"File: {result.get('path')}",
        f"Format: {_format_label(result.get('format'))} (date order {result.get('date_order')}, "
        f"timezone {result.get('timezone')})",
    ]
    message_line = (
        f"Messages: {result.get('message_count')} ({result.get('authored_count', 0)} authored, "
        f"{counts.get('system', 0)} system); days: {result.get('day_count', 0)}"
    )
    if result.get("truncated"):
        message_line += f" — truncated from {result.get('total_messages')} (max_messages limit)"
    lines.append(message_line)
    date_range = result.get("date_range") or {}
    if date_range.get("first"):
        lines.append(f"Date range: {date_range.get('first')} → {date_range.get('last')}")

    rows = result.get("per_participant") or []
    if rows:
        lines.append("Participants:")
        width = max(len(str(row.get("name") or "")) for row in rows)
        for row in rows:
            share = float(row.get("share") or 0.0) * 100
            lines.append(
                f"  {str(row.get('name') or ''):<{width}}  {row.get('messages', 0):>4}  "
                f"({share:.1f}%) — text {row.get('text', 0)}, media {row.get('media', 0)}, "
                f"deleted {row.get('deleted', 0)}, edited {row.get('edited', 0)}"
            )
    else:
        lines.append("Participants: none")

    days = result.get("per_day") or []
    if days:
        lines.append("Per day:")
        for day in days:
            weekday = f" ({day.get('weekday')})" if day.get("weekday") else ""
            lines.append(
                f"  {day.get('date')}{weekday}: {day.get('messages', 0)} authored, "
                f"{day.get('system', 0)} system"
            )

    hours = result.get("busiest_hours") or []
    if hours:
        lines.append(
            "Busiest hours: "
            + ", ".join(f"{int(item['hour']):02d}:00 ({item['messages']})" for item in hours)
        )
    busiest_day = result.get("busiest_day")
    if busiest_day:
        lines.append(f"Busiest day: {busiest_day.get('date')} ({busiest_day.get('messages')})")
    media = result.get("media") or {}
    media_kinds = media.get("by_kind") or {}
    media_line = f"Media: {media.get('total', 0)}"
    if media_kinds:
        media_line += " — " + ", ".join(f"{kind} {count}" for kind, count in media_kinds.items())
    lines.append(media_line)
    for warning in result.get("warnings") or []:
        lines.append(f"Warning: {warning}")
    return "\n".join(lines)


def export_written_summary(result: dict[str, Any]) -> str:
    lines = [
        f"Wrote Markdown: {result.get('path')} ({result.get('markdown_bytes')} bytes)",
        f"Wrote JSON: {result.get('json_path')} ({result.get('json_bytes')} bytes)",
        f"Messages: {result.get('message_count')} ({result.get('authored_count')} authored, "
        f"{result.get('system_count')} system), days: {result.get('day_count')}",
        f"Window: {_window_text(result.get('window') or {})}",
    ]
    if result.get("truncated"):
        lines.append("Note: export truncated at the max_messages limit.")
    return "\n".join(lines)