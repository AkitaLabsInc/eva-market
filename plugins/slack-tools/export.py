"""Slack mrkdwn → clean Markdown conversion and channel-export rendering.

The export document is plain JSON (schema ``eva.slack-export/1``) grouped by day in the
configured timezone, with user names resolved and each message available both as raw
Slack mrkdwn (``text``) and as converted Markdown (``markdown``). The Markdown export is
a clean transcript that can be handed straight to the minutes plugin: day headings group
the messages, and each message line follows the ``**Name** (HH:MM): text`` chat-log shape
that minutes' chat-log parser understands.
"""

from __future__ import annotations

import html
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo

EXPORT_SCHEMA = "eva.slack-export/1"

_SLACK_TOKEN_RE = re.compile(r"<([^<>|\n]+)(?:\|([^<>\n]*))?>")
_BOLD_RE = re.compile(r"(?<![\w*])\*([^\s*](?:[^*\n]*?[^\s*])?)\*(?![\w*])")
_STRIKE_RE = re.compile(r"(?<![\w~])~([^\s~](?:[^~\n]*?[^\s~])?)~(?![\w~])")
_BULLET_RE = re.compile(r"(?m)^([ \t]*)•[ \t]+")
_FENCE_RE = re.compile(r"```[\s\S]*?```")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_PLACEHOLDER_RE = re.compile(r"\x00(\d+)\x00")


def _unescape(text: str) -> str:
    return html.unescape(text)


def _render_token(inner: str, label: str | None, users: Mapping[str, str]) -> str:
    raw_label = _unescape(label) if label is not None else None
    if inner.startswith("@"):
        user_id = inner[1:]
        name = users.get(user_id) or raw_label or user_id
        return f"@{name}"
    if inner.startswith("#"):
        channel_id = inner[1:]
        name = raw_label or channel_id
        return f"#{name}"
    if inner.startswith("!"):
        command = inner[1:]
        if command in ("channel", "here", "everyone"):
            return f"@{command}"
        if raw_label:
            return raw_label
        return f"@{command}"
    if inner.startswith(("http://", "https://", "mailto:")):
        url = _unescape(inner)
        if raw_label:
            return f"[{raw_label}]({url})"
        if url.startswith("mailto:"):
            return url[len("mailto:") :]
        return url
    if raw_label:
        return raw_label
    return f"<{_unescape(inner)}>"


def _replace_tokens(text: str, users: Mapping[str, str]) -> str:
    out: list[str] = []
    position = 0
    for match in _SLACK_TOKEN_RE.finditer(text):
        out.append(_unescape(text[position : match.start()]))
        out.append(_render_token(match.group(1), match.group(2), users))
        position = match.end()
    out.append(_unescape(text[position:]))
    return "".join(out)


def _normalize_code(segment: str) -> str:
    if not segment.startswith("```"):
        return segment
    inner = segment[3:-3]
    if "\n" not in inner:
        return "```\n" + inner.strip("\n") + "\n```"
    return segment


def slack_to_markdown(text: object, users: Mapping[str, str] | None = None) -> str:
    """Convert one Slack mrkdwn message to clean Markdown.

    Handles Slack links (``<url|label>``), user/channel/broadcast mentions, HTML entities,
    ``*bold*`` → ``**bold**``, ``~strike~`` → ``~~strike~~`` and ``•`` bullets → ``-``;
    inline code spans and fenced code blocks are left untouched.
    """
    source = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not source:
        return ""
    users = users or {}
    segments: list[str] = []

    def stash(match: re.Match[str]) -> str:
        segments.append(match.group(0))
        return f"\x00{len(segments) - 1}\x00"

    protected = _FENCE_RE.sub(stash, source)
    protected = _INLINE_CODE_RE.sub(stash, protected)

    converted = _replace_tokens(protected, users)
    converted = _BOLD_RE.sub(r"**\1**", converted)
    converted = _STRIKE_RE.sub(r"~~\1~~", converted)
    converted = _BULLET_RE.sub(r"\1- ", converted)

    def restore(match: re.Match[str]) -> str:
        index = int(match.group(1))
        if 0 <= index < len(segments):
            return _normalize_code(segments[index])
        return match.group(0)

    return _PLACEHOLDER_RE.sub(restore, converted).rstrip()


def _weekday(day: str) -> str | None:
    try:
        return date.fromisoformat(day).strftime("%A")
    except (ValueError, TypeError):
        return None


def build_export_document(
    *,
    channel: Mapping[str, Any],
    messages: list[dict[str, Any]],
    window: Mapping[str, Any],
    timezone_name: str,
    generated_at: str,
    truncated: bool,
    warnings: list[str],
) -> dict[str, Any]:
    """Group messages (already sorted oldest-first) by day and return the JSON document."""
    days: list[dict[str, Any]] = []
    by_day: dict[str, dict[str, Any]] = {}
    reply_count = 0
    for message in messages:
        day = str(message.get("date") or "unknown")
        bucket = by_day.get(day)
        if bucket is None:
            bucket = {
                "date": day,
                "weekday": _weekday(day) if day != "unknown" else None,
                "message_count": 0,
                "messages": [],
            }
            by_day[day] = bucket
            days.append(bucket)
        bucket["messages"].append(message)
        bucket["message_count"] += 1
        replies = message.get("replies")
        if isinstance(replies, list):
            reply_count += len(replies)
    return {
        "schema": EXPORT_SCHEMA,
        "generated_at": generated_at,
        "channel": dict(channel),
        "window": dict(window),
        "timezone": timezone_name,
        "message_count": len(messages) + reply_count,
        "top_level_count": len(messages),
        "reply_count": reply_count,
        "truncated": bool(truncated),
        "warnings": list(warnings),
        "days": days,
    }


def _format_window(window: Mapping[str, Any], timezone_name: str) -> str:
    oldest = window.get("oldest")
    latest = window.get("latest")

    def display(value: object) -> str:
        try:
            moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            zone = ZoneInfo(str(timezone_name))
            return moment.astimezone(zone).strftime("%Y-%m-%d %H:%M %Z")
        except Exception:  # noqa: BLE001 - display fallback
            return str(value)

    if oldest and latest:
        return f"{display(oldest)} → {display(latest)}"
    if oldest:
        return f"from {display(oldest)}"
    if latest:
        return f"through {display(latest)}"
    return "most recent messages"


def _message_block(message: Mapping[str, Any]) -> list[str]:
    speaker = message.get("user_name") or message.get("user") or "unknown"
    stamp = str(message.get("time") or "")
    header = f"**{speaker}**" + (f" ({stamp})" if stamp else "")
    body = message.get("markdown")
    if body is None:
        body = slack_to_markdown(message.get("text") or "")
    body = str(body)
    lines = body.split("\n") if body else []
    header_line = header + ":"
    if not lines:
        block = [header_line]
    elif len(lines) == 1:
        block = [f"{header_line} {lines[0]}".rstrip()]
    elif lines[0]:
        block = [f"{header_line} {lines[0]}"] + lines[1:]
    else:
        block = [header_line] + lines[1:]
    replies = message.get("replies")
    out = list(block)
    if isinstance(replies, list):
        for reply in replies:
            if not isinstance(reply, Mapping):
                continue
            quote: list[str] = []
            for line in _message_block(reply):
                quote.append(("> " + line) if line else ">")
            out.append("")
            out.extend(quote)
    return out


def render_markdown(doc: Mapping[str, Any]) -> str:
    """Render an export document as a clean, day-grouped Markdown transcript."""
    channel = doc.get("channel") or {}
    raw_name = channel.get("name")
    channel_id = str(channel.get("id") or "")
    channel_ref_text = f"#{raw_name}" if raw_name else (channel_id or "channel")
    visibility = "private" if channel.get("is_private") else "public"
    lines: list[str] = [f"# {channel_ref_text} — Slack export", ""]
    lines.append(f"- **Channel:** {channel_ref_text} (`{channel_id}`, {visibility})")
    topic = " ".join(str(channel.get("topic") or "").split())
    if topic:
        lines.append(f"- **Topic:** {topic}")
    lines.append(f"- **Window:** {_format_window(doc.get('window') or {}, doc.get('timezone') or 'UTC')}")
    lines.append(
        f"- **Messages:** {doc.get('message_count', 0)} "
        f"({doc.get('top_level_count', 0)} top-level, {doc.get('reply_count', 0)} thread replies)"
    )
    lines.append(f"- **Timezone:** {doc.get('timezone')}")
    lines.append(f"- **Exported:** {doc.get('generated_at')}")
    if doc.get("truncated"):
        lines.append("- **Truncated:** yes — the message limit stopped the export before the end of the channel/window")
    for warning in doc.get("warnings") or []:
        lines.append(f"- **Warning:** {warning}")
    days = doc.get("days") or []
    if not days:
        lines.extend(["", "No messages in this window."])
        return "\n".join(lines).rstrip() + "\n"
    for day in days:
        if not isinstance(day, Mapping):
            continue
        weekday = day.get("weekday")
        heading = f"## {day.get('date')}" + (f" ({weekday})" if weekday else "")
        lines.extend(["", heading, ""])
        messages = day.get("messages") or []
        for index, message in enumerate(messages):
            if index:
                lines.append("")
            if isinstance(message, Mapping):
                lines.extend(_message_block(message))
    return "\n".join(lines).rstrip() + "\n"


def output_paths(path: str) -> tuple[Path, Path]:
    """Return ``(markdown_path, json_path)`` for a user-supplied export path.

    A ``.md`` path writes JSON beside it with a ``.json`` suffix; a ``.json`` path writes
    Markdown beside it with a ``.md`` suffix; a path without either suffix gets both.
    """
    if not isinstance(path, str) or not path.strip():
        raise ValueError("path must be a non-empty file path.")
    target = Path(os.path.expanduser(path.strip())).resolve()
    suffix = target.suffix.lower()
    if suffix == ".json":
        return target.with_suffix(".md"), target
    if suffix == ".md":
        return target, target.with_suffix(".json")
    return target.with_suffix(".md"), target.with_suffix(".json")
