"""Day-grouped Markdown + JSON export for WhatsApp exports (minutes-ready).

The JSON document (schema ``eva.whatsapp-export/1``) carries the flat ``events``
list and the same events grouped under ``days``. The Markdown transcript is
day-grouped and uses the ``**Name** (HH:MM): text`` chat-log shape that the
minutes plugin's parser understands (the same shape slack-tools exports use).
System notices stay in the JSON only so the transcript fed to minutes contains
real speakers and their messages.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .errors import WhatsAppError

__all__ = [
    "EXPORT_SCHEMA",
    "build_export_document",
    "filter_messages",
    "render_markdown",
]

EXPORT_SCHEMA = "eva.whatsapp-export/1"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_date(value: Any, label: str) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        raise WhatsAppError(f"{label} must be a date in YYYY-MM-DD form.", "invalid_date")
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise WhatsAppError(f"{label} is not a valid date: {text}.", "invalid_date") from exc
    return text


def _weekday(day: str) -> str | None:
    try:
        return date.fromisoformat(day).strftime("%A")
    except (ValueError, TypeError):
        return None


def filter_messages(
    messages: list[dict[str, Any]], *, since: str | None = None, until: str | None = None
) -> list[dict[str, Any]]:
    """Messages whose ``YYYY-MM-DD`` date falls inside the inclusive window."""
    return [
        message
        for message in messages
        if (since is None or str(message.get("date") or "") >= since)
        and (until is None or str(message.get("date") or "") <= until)
    ]


def build_export_document(
    *,
    parsed: dict[str, Any],
    since: str | None = None,
    until: str | None = None,
    max_messages: int | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Filter a parsed export and build the JSON export document."""
    since_day = _validate_date(since, "since")
    until_day = _validate_date(until, "until")
    if since_day and until_day and since_day > until_day:
        raise WhatsAppError("since must not be after until.", "invalid_arguments")
    if max_messages is not None and max_messages < 1:
        raise WhatsAppError("max_messages must be at least 1.", "invalid_arguments")

    all_messages = list(parsed.get("messages") or [])
    matched = filter_messages(all_messages, since=since_day, until=until_day)
    selected = matched
    truncated = bool(parsed.get("truncated"))
    warnings = list(parsed.get("warnings") or [])
    if max_messages is not None and len(matched) > max_messages:
        selected = matched[:max_messages]
        truncated = True
        warnings.append(
            f"Export truncated at {max_messages} of {len(matched)} messages in the window (max_messages limit)."
        )

    events: list[dict[str, Any]] = []
    days: list[dict[str, Any]] = []
    by_day: dict[str, dict[str, Any]] = {}
    for number, message in enumerate(selected, 1):
        event = {
            "index": number,
            "ts": message.get("ts"),
            "iso": message.get("iso"),
            "date": message.get("date"),
            "time": message.get("time"),
            "sender": message.get("sender"),
            "text": message.get("text") or "",
            "type": message.get("type") or "text",
            "media": message.get("media"),
            "attachments": list(message.get("attachments") or []),
            "edited": bool(message.get("edited")),
        }
        events.append(event)
        day_key = str(event["date"] or "unknown")
        bucket = by_day.get(day_key)
        if bucket is None:
            bucket = {
                "date": day_key,
                "weekday": _weekday(day_key) if day_key != "unknown" else None,
                "message_count": 0,
                "authored_count": 0,
                "messages": [],
            }
            by_day[day_key] = bucket
            days.append(bucket)
        bucket["messages"].append(event)
        bucket["message_count"] += 1
        if event["type"] != "system":
            bucket["authored_count"] += 1

    authored = sum(1 for event in events if event["type"] != "system")
    system = len(events) - authored
    first_event = events[0] if events else None
    last_event = events[-1] if events else None

    return {
        "schema": EXPORT_SCHEMA,
        "generated_at": generated_at or _now(),
        "source": {
            "path": parsed.get("path"),
            "file_name": parsed.get("file_name"),
            "format": parsed.get("format"),
            "date_order": parsed.get("date_order"),
            "participants": parsed.get("participants") or [],
            "participant_counts": parsed.get("participant_counts") or {},
        },
        "window": {
            "since": since_day,
            "until": until_day,
            "first": first_event["iso"] if first_event else None,
            "last": last_event["iso"] if last_event else None,
        },
        "timezone": parsed.get("timezone") or "UTC",
        "message_count": len(events),
        "authored_count": authored,
        "system_count": system,
        "matched_count": len(matched),
        "total_in_file": parsed.get("total_messages", len(all_messages)),
        "truncated": truncated,
        "warnings": warnings,
        "days": days,
        "events": events,
    }


def _media_label(kind: Any) -> str:
    """Colon-free placeholder so minutes' chat-log parser keeps it as message text."""
    name = str(kind or "media").lower()
    labels = {
        "image": "[image omitted]",
        "video": "[video omitted]",
        "audio": "[audio omitted]",
        "sticker": "[sticker omitted]",
        "document": "[document omitted]",
        "gif": "[gif omitted]",
        "contact": "[contact card]",
        "location": "[location]",
    }
    return labels.get(name, "[media omitted]")


def _message_block(event: dict[str, Any]) -> list[str]:
    speaker = event.get("sender") or "unknown"
    stamp = str(event.get("time") or "")
    header = f"**{speaker}**" + (f" ({stamp})" if stamp else "")
    kind = event.get("type") or "text"
    if kind == "deleted":
        return [f"{header}: [deleted message]"]
    if kind == "media":
        caption = str(event.get("text") or "")
        body = caption.split("\n") if caption else []
        body.append(_media_label(event.get("media")))
    else:
        body = str(event.get("text") or "").split("\n")
    first_line = body[0] if body else ""
    rest = body[1:]
    out = [f"{header}: {first_line}" if first_line else f"{header}:"]
    out.extend(rest)
    return out


def _date_only(envelope: Any) -> str:
    text = str(envelope or "")
    return text[:10] if len(text) >= 10 and text[4] == "-" and text[7] == "-" else text


def _format_window(doc: dict[str, Any]) -> str:
    """Date-only window line: times contain colons minutes' parser could mistake for a speaker."""
    window = doc.get("window") or {}
    parts: list[str] = []
    if window.get("since"):
        parts.append(f"since {window['since']}")
    if window.get("until"):
        parts.append(f"until {window['until']}")
    first, last = _date_only(window.get("first")), _date_only(window.get("last"))
    if first and last:
        parts.append(f"{first} → {last}" if first != last else first)
    elif first:
        parts.append(f"from {first}")
    elif last:
        parts.append(f"through {last}")
    return "; ".join(parts) if parts else "all messages"


def render_markdown(doc: dict[str, Any]) -> str:
    """Render an export document as a day-grouped Markdown transcript."""
    source = doc.get("source") or {}
    file_name = source.get("file_name") or (
        Path(str(source.get("path"))).name if source.get("path") else "chat"
    )
    format_name = str(source.get("format") or "").lower()
    format_label = {"android": "Android export", "ios": "iOS export"}.get(format_name, "chat export")

    counts: dict[str, int] = {}
    order: list[str] = []
    for event in doc.get("events") or []:
        sender = event.get("sender")
        if sender and event.get("type") != "system":
            if sender not in counts:
                order.append(sender)
                counts[sender] = 0
            counts[sender] += 1
    ordered = sorted(order, key=lambda name: (-counts[name], name.casefold()))

    lines: list[str] = [f"# WhatsApp export — {file_name}", ""]
    # Metadata uses "**Label** — value" (no colon) and date-only window/export lines so
    # minutes' chat-log parser cannot read them as speaker turns; the JSON carries exact times.
    lines.append(f"- **Source** — `{file_name}` ({format_label})")
    if ordered:
        lines.append(
            "- **Participants** — " + ", ".join(f"{name} ({counts[name]})" for name in ordered)
        )
    else:
        lines.append("- **Participants** — none")
    lines.append(
        f"- **Messages** — {doc.get('authored_count', 0)} authored, "
        f"{doc.get('system_count', 0)} system notice(s) (system notices are in the JSON only)"
    )
    lines.append(f"- **Window** — {_format_window(doc)}")
    lines.append(f"- **Timezone** — {doc.get('timezone')}")
    lines.append(f"- **Exported** — {_date_only(doc.get('generated_at'))}")
    if doc.get("truncated"):
        lines.append("- **Truncated** — yes — the message limit stopped the export before the end of the window")
    for warning in doc.get("warnings") or []:
        lines.append(f"- **Warning** — {warning}")

    days = doc.get("days") or []
    rendered_days = 0
    for day in days:
        authored_msgs = [
            message for message in day.get("messages") or [] if message.get("type") != "system"
        ]
        if not authored_msgs:
            continue
        weekday = day.get("weekday")
        heading = f"## {day.get('date')}" + (f" ({weekday})" if weekday else "")
        lines.extend(["", heading, ""])
        blocks = ["\n".join(_message_block(message)) for message in authored_msgs]
        lines.append("\n\n".join(blocks))
        rendered_days += 1
    if not rendered_days:
        lines.extend(["", "No messages in this window."])
    return "\n".join(lines).rstrip() + "\n"