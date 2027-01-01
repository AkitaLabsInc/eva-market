"""Auto-detect and parse comms export files for the comms-digest plugin.

Every parser returns the same normalized *parsed source* dictionary:

``source`` / ``parser`` / ``kind`` describe what matched (``kind`` is ``chat``,
``minutes`` or ``notes``); ``events`` holds timestamped chat events, ``actions``
and ``decisions`` come from minutes, ``meetings`` holds meeting records, and
``notes`` holds plain-note bullets. Detection is by JSON schema/shape or by the
document's Markdown headers, never by file name alone (the name is only a
fallback title). Recognized shapes:

- slack-tools export JSON (``schema: eva.slack-export/1``, ``days[].messages[]``)
  and the day-grouped Slack export Markdown
- teams-tools events JSON (``events[]`` with ``created``/``from``/``text``) and
  the day-grouped Teams export Markdown
- telegram-tools events JSON (``events[]`` with ``ts``/``iso``/``chat``/``user``)
  and the day-grouped Telegram export Markdown
- minutes JSON (raw meeting spec, canonical ``eva.minutes/1`` or a build result)
  and rendered minutes Markdown (action items table, decisions, attendees)
- whatsapp-tools-style chat export JSON (``messages[]`` or ``events[]`` with
  ``ts``/``from``/``text``)
- IRC export JSON (``messages[]`` with ``ts``/``nick``/``kind``/``text``)
- generic events JSON (``events[]`` with timestamp/sender/text fields)
- plain Markdown notes (optional dated sections and timed speaker lines)
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any, Mapping

MAX_FILE_BYTES = 10 * 1024 * 1024
SUPPORTED_SUFFIXES = (".json", ".md", ".markdown", ".txt")

_EPOCH_RE = re.compile(r"^\d{9,}(?:\.\d+)?$")
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
_DATE_IN_TEXT_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_FILENAME_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")

_SLACK_SYSTEM_SUBTYPES = frozenset(
    {
        "channel_join",
        "channel_leave",
        "channel_topic",
        "channel_purpose",
        "channel_name",
        "channel_archive",
        "channel_unarchive",
        "group_join",
        "group_leave",
        "group_topic",
        "group_purpose",
        "group_name",
        "group_archive",
        "group_unarchive",
        "channel_convert",
        "bot_add",
        "bot_remove",
        "tombstone",
    }
)
_SYSTEM_TEXT_RE = re.compile(
    r"(has joined the (channel|group|chat|conversation)"
    r"|has left the (channel|group|chat|conversation)"
    r"|joined the channel"
    r"|added (?:<@[^>]+>|someone|\S+) to the channel"
    r"|removed (?:<@[^>]+>|someone|\S+) from the channel"
    r"|changed the (topic|channel name|subject)"
    r"|set the (topic|channel purpose))",
    re.IGNORECASE,
)

_TURN_PATTERNS = (
    re.compile(
        r"^\s*\[(?P<time>\d{1,2}:\d{2}(?::\d{2})?)\]\s*(?P<speaker>[^:\n]{1,80}?)\s*:\s*(?P<text>.*)$"
    ),
    re.compile(
        r"^\s*(?P<time>\d{1,2}:\d{2}(?::\d{2})?)\s*[-\u2013\u2014]\s*(?P<speaker>[^:\n]{1,80}?)\s*:\s*(?P<text>.*)$"
    ),
    re.compile(
        r"^\s*\*\*(?P<speaker>[^*\n]{1,80}?)\*\*\s*(?:\((?P<time>\d{1,2}:\d{2}(?::\d{2})?)\))?\s*:\s*(?P<text>.*)$"
    ),
    re.compile(
        r"^\s*(?P<speaker>[A-Za-z][^:\n()]{0,60}?)\s*\((?P<time>\d{1,2}:\d{2}(?::\d{2})?)\)\s*:\s*(?P<text>.*)$"
    ),
)

_TIMELINE_TS_RE = re.compile(
    r"^-\s+`(?P<time>\d{1,2}:\d{2}(?::\d{2})?)`\s+\*\*(?P<speaker>[^*]+?):\*\*\s*(?P<text>.*)$"
)
_TIMELINE_PLAIN_RE = re.compile(
    r"^-\s+\*\*(?P<speaker>[^*]+?):\*\*\s*(?P<text>.*)$"
)

_DAY_MESSAGE_RE = re.compile(r"^-\s+(\d{1,2}:\d{2})\s+(.+?):\s?(.*)$")
_SLACK_MD_MSG_RE = re.compile(r"^>\s*\*\*(.+?)\*\*\s+\((\d{1,2}:\d{2})\):\s?(.*)$")
_SLACK_MD_MSG_PLAIN_RE = re.compile(r"^\*\*(.+?)\*\*\s+\((\d{1,2}:\d{2})\):\s?(.*)$")
_MD_BULLET_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+")


class DigestError(Exception):
    """An expected failure with a stable reason code for ToolError details."""

    def __init__(self, message: str, reason: str = "invalid_input") -> None:
        super().__init__(message)
        self.reason = reason


# ── time helpers ─────────────────────────────────────────────────────────────


def iso_z(moment: datetime) -> str:
    """Format an aware datetime as UTC ISO-8601 seconds (``2027-01-01T00:00:00Z``)."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _from_epoch(seconds: float) -> datetime | None:
    try:
        if abs(seconds) > 1e11:  # millisecond epochs
            seconds /= 1000.0
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def parse_ts(value: object) -> datetime | None:
    """Parse an epoch (seconds/ms), ISO-8601 string or common date string as UTC."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        return _from_epoch(float(value))
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if _EPOCH_RE.fullmatch(text):
        try:
            return _from_epoch(float(text))
        except ValueError:
            return None
    candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    moment: datetime | None = None
    try:
        moment = datetime.fromisoformat(candidate)
    except ValueError:
        moment = None
    if moment is None:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M", "%d %b %Y %H:%M"):
            try:
                moment = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def parse_time_of_day(value: object) -> time | None:
    """Parse ``HH:MM`` / ``HH:MM:SS`` (seconds optional) into a time."""
    if not isinstance(value, str):
        return None
    match = _TIME_RE.fullmatch(value.strip())
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    second = int(match.group(3) or 0)
    if hour > 23 or minute > 59 or second > 59:
        return None
    return time(hour, minute, second)


def combine_day_time(day: object, clock: object = "00:00") -> datetime | None:
    """Combine a ``YYYY-MM-DD`` date with an ``HH:MM`` clock as a UTC datetime."""
    if not isinstance(day, str) or not _DATE_ONLY_RE.fullmatch(day.strip()):
        return None
    try:
        parsed_day = date.fromisoformat(day.strip())
    except ValueError:
        return None
    parsed_time = parse_time_of_day(clock) or time(0, 0, 0)
    return datetime.combine(parsed_day, parsed_time).replace(tzinfo=timezone.utc)


# ── small field helpers ─────────────────────────────────────────────────────


def _first_str(mapping: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = mapping.get(key)
        if value is None:
            continue
        if isinstance(value, str):
            text = value.strip()
            if text:
                return text
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
    return None


def _clean_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        value = value.get("content") or value.get("text") or value.get("body") or ""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    return text.strip()


def _looks_system(text: str) -> bool:
    return bool(text and _SYSTEM_TEXT_RE.search(text))


def _display_name(value: object) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, Mapping):
        for key in ("displayName", "display_name", "name", "username", "title", "id"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
    return None


def _union_keys(items: list[Any]) -> set[str]:
    keys: set[str] = set()
    checked = 0
    for item in items:
        if isinstance(item, Mapping):
            keys.update(str(k).lower() for k in item.keys())
            checked += 1
            if checked >= 8:
                break
    return keys


def _empty_parsed(path: Path) -> dict[str, Any]:
    return {
        "path": str(path),
        "file": path.name,
        "size": None,
        "source": None,
        "parser": None,
        "kind": "unknown",
        "title": path.stem,
        "conversation": None,
        "events": [],
        "actions": [],
        "decisions": [],
        "questions": [],
        "attendees": [],
        "meetings": [],
        "notes": [],
        "warnings": [],
        "truncated": False,
        "omitted": 0,
        "detected": False,
        "error": None,
    }


def _event(
    moment: datetime,
    author: object,
    text: object,
    *,
    system: bool = False,
    thread_reply: bool = False,
    conversation: str | None = None,
) -> dict[str, Any]:
    name = str(author).strip() if isinstance(author, str) else ""
    return {
        "ts": moment,
        "author": name or "unknown",
        "text": _clean_text(text),
        "system": bool(system),
        "thread_reply": bool(thread_reply),
        "conversation": conversation,
    }


def _add_event(
    parsed: dict[str, Any],
    moment: datetime | None,
    author: object,
    text: object,
    *,
    system: bool = False,
    thread_reply: bool = False,
    conversation: str | None = None,
) -> dict[str, Any] | None:
    if moment is None:
        parsed["omitted_undated"] = int(parsed.get("omitted_undated", 0)) + 1
        return None
    event = _event(
        moment,
        author,
        text,
        system=system,
        thread_reply=thread_reply,
        conversation=conversation or parsed.get("conversation"),
    )
    parsed["events"].append(event)
    return event


# ── file entry points ────────────────────────────────────────────────────────


def parse_file(path: object, *, max_bytes: int = MAX_FILE_BYTES, max_items: int | None = None) -> dict[str, Any]:
    """Read one file and return its parsed source (never raises for bad content)."""
    target = Path(path)
    parsed = _empty_parsed(target)
    try:
        size = target.stat().st_size
    except OSError as exc:
        parsed["warnings"].append(f"Could not stat {target.name}: {exc.strerror or type(exc).__name__}")
        parsed["error"] = "unreadable"
        return parsed
    parsed["size"] = size
    if size > max_bytes:
        parsed["warnings"].append(f"File is {size} bytes (limit {max_bytes}); skipped.")
        parsed["error"] = "too_large"
        return parsed
    try:
        raw = target.read_bytes()
    except OSError as exc:
        parsed["warnings"].append(f"Could not read {target.name}: {exc.strerror or type(exc).__name__}")
        parsed["error"] = "unreadable"
        return parsed
    if b"\x00" in raw:
        parsed["warnings"].append("File looks binary (contains NUL bytes); skipped.")
        parsed["error"] = "binary"
        return parsed
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        parsed["warnings"].append("File is not valid UTF-8 text; skipped.")
        parsed["error"] = "encoding"
        return parsed
    parse_text(text, parsed=parsed, filename=target.name, suffix=target.suffix.lower())
    _finish(parsed, max_items)
    return parsed


def parse_text(text: str, *, parsed: dict[str, Any] | None = None, filename: str = "input",
               suffix: str = "") -> dict[str, Any]:
    """Parse already-loaded text; used by tests and :func:`parse_file`."""
    if parsed is None:
        parsed = _empty_parsed(Path(filename))
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    look = normalized.lstrip()
    is_json = suffix == ".json" or (suffix not in (".md", ".markdown", ".txt") and look[:1] in ("{", "["))
    if is_json:
        try:
            data = json.loads(normalized)
        except ValueError as exc:
            parsed["warnings"].append(f"Invalid JSON: {exc}")
            parsed["error"] = "invalid_json"
            return parsed
        try:
            _parse_json_root(data, parsed, filename=filename)
        except DigestError as exc:
            parsed["warnings"].append(str(exc))
            parsed["error"] = exc.reason
        _mark_ready(parsed)
        return parsed
    try:
        _parse_markdown_root(normalized, parsed, filename=filename)
    except DigestError as exc:
        parsed["warnings"].append(str(exc))
        parsed["error"] = exc.reason
    _mark_ready(parsed)
    return parsed


def _mark_ready(parsed: dict[str, Any]) -> None:
    parsed["detected"] = parsed.get("source") is not None
    parsed["events"].sort(key=lambda item: item["ts"])


def _finish(parsed: dict[str, Any], max_items: int | None) -> None:
    if parsed.get("omitted_undated"):
        parsed["warnings"].append(
            f"{parsed['omitted_undated']} event(s) had no parseable timestamp and were left out of the timeline."
        )
    # normalise conversation on every event
    for event in parsed["events"]:
        if not event.get("conversation"):
            event["conversation"] = parsed.get("conversation")
    if max_items is not None and len(parsed["events"]) > max_items:
        parsed["events"].sort(key=lambda item: item["ts"])
        omitted = len(parsed["events"]) - max_items
        parsed["events"] = parsed["events"][-max_items:]
        parsed["omitted"] = int(parsed.get("omitted", 0)) + omitted
        parsed["truncated"] = True
        parsed["warnings"].append(
            f"max_items={max_items} kept the most recent {max_items} event(s); {omitted} older event(s) omitted."
        )
    else:
        parsed["events"].sort(key=lambda item: item["ts"])
    parsed["detected"] = parsed.get("source") is not None


# ── JSON dispatch ────────────────────────────────────────────────────────────


def _parse_json_root(data: object, parsed: dict[str, Any], *, filename: str = "input") -> None:
    if isinstance(data, list):
        _parse_event_list(data, parsed, source="events", parser="events-json")
        return
    if not isinstance(data, Mapping):
        raise DigestError("JSON root is not an object or list.", "unrecognized_input")
    schema = str(data.get("schema") or "").strip().lower()
    messages = data.get("messages")
    events = data.get("events")

    # WhatsApp Tools writes the same messages twice, as flat events and as
    # days[].messages[]. The grouped view alone looks like a Slack export.
    if schema.startswith("eva.whatsapp"):
        rows = events if isinstance(events, list) else messages
        if isinstance(rows, list):
            _parse_whatsapp(rows, data, parsed)
            return

    if schema == "eva.slack-export/1" or _looks_like_slack_export(data):
        _parse_slack_export(data, parsed)
        return
    if schema.startswith("eva.minutes") or _looks_like_minutes(data):
        _parse_minutes_obj(data, parsed)
        return
    if isinstance(events, list):
        _parse_events_container(data, events, parsed)
        return
    if isinstance(messages, list):
        keys = _union_keys(messages)
        if "nick" in keys:
            _parse_irc(list(messages), data, parsed)
            return
        if _looks_like_whatsapp(data):
            _parse_whatsapp(list(messages), data, parsed)
            return
        if "from" in keys or "sender" in keys or "author" in keys or "body" in keys:
            _parse_whatsapp(list(messages), data, parsed)
            return
        _parse_event_list(list(messages), parsed, source="chat", parser="messages-json")
        return
    raise DigestError("Unrecognized JSON shape (no known schema, days, events, messages or minutes fields).",
                      "unrecognized_input")


def _looks_like_slack_export(data: Mapping[str, Any]) -> bool:
    days = data.get("days")
    if not isinstance(days, list):
        return False
    return any(isinstance(day, Mapping) and isinstance(day.get("messages"), list) for day in days)


_MINUTES_MARKER_KEYS = (
    "actions", "decisions", "attendees", "agenda", "risks", "questions", "chat_log", "event",
)


def _looks_like_minutes(data: Mapping[str, Any]) -> bool:
    inner = data.get("minutes")
    if isinstance(inner, Mapping) and ("title" in inner or "schema" in inner):
        return True
    if "title" in data and any(key in data for key in _MINUTES_MARKER_KEYS):
        return True
    return False


def _looks_like_whatsapp(data: Mapping[str, Any]) -> bool:
    if "chat" in data and isinstance(data.get("chat"), (str, Mapping)):
        return True
    return "whatsapp" in str(data.get("schema") or "").lower()


# ── Slack export JSON ────────────────────────────────────────────────────────


def _parse_slack_export(data: Mapping[str, Any], parsed: dict[str, Any]) -> None:
    channel = data.get("channel") if isinstance(data.get("channel"), Mapping) else {}
    name = str(channel.get("name") or "").strip()
    channel_id = str(channel.get("id") or "").strip()
    conversation = f"#{name}" if name else (channel_id or "slack")
    parsed.update(
        source="slack",
        parser="slack-export-json",
        kind="chat",
        title=f"{conversation} — Slack export",
        conversation=conversation,
    )
    for warning in data.get("warnings") or []:
        if isinstance(warning, str) and warning.strip():
            parsed["warnings"].append(warning.strip())
    if data.get("truncated"):
        parsed["truncated"] = True
    for day in data.get("days") or []:
        if not isinstance(day, Mapping):
            continue
        day_date = str(day.get("date") or "").strip() or None
        for message in day.get("messages") or []:
            if not isinstance(message, Mapping):
                continue
            _slack_message(message, parsed, conversation, day_date)
            replies = message.get("replies")
            if isinstance(replies, list):
                for reply in replies:
                    if isinstance(reply, Mapping):
                        _slack_message(reply, parsed, conversation, day_date, thread_reply=True)


def _slack_message(message: Mapping[str, Any], parsed: dict[str, Any], conversation: str,
                   day_date: str | None, *, thread_reply: bool = False) -> None:
    moment = parse_ts(message.get("datetime")) or parse_ts(message.get("ts"))
    if moment is None and day_date:
        moment = combine_day_time(day_date, message.get("time") or "00:00")
    if moment is None:
        parsed["omitted_undated"] = int(parsed.get("omitted_undated", 0)) + 1
        return
    author = _first_str(message, "user_name", "user", "username", "bot_id") or "unknown"
    text = message.get("markdown")
    if not isinstance(text, str) or not text.strip():
        text = message.get("text") or ""
    subtype = str(message.get("subtype") or "")
    system = subtype in _SLACK_SYSTEM_SUBTYPES or _looks_system(str(text or ""))
    is_reply = bool(thread_reply or message.get("is_thread_reply"))
    if not is_reply:
        parent_ts = message.get("thread_ts")
        own_ts = message.get("ts")
        is_reply = bool(parent_ts and own_ts and str(parent_ts) != str(own_ts))
    _add_event(parsed, moment, author, text, system=system, thread_reply=is_reply,
               conversation=conversation)


# ── Teams / Telegram / WhatsApp / IRC / generic events ──────────────────────


def _event_author(item: Mapping[str, Any]) -> str:
    for key in ("from", "user", "user_name", "sender", "author", "nick", "display_name"):
        if key in item:
            name = _display_name(item.get(key))
            if name:
                return name
    return "unknown"


def _event_text(item: Mapping[str, Any]) -> str:
    for key in ("text", "markdown", "message", "body", "content"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value
        if isinstance(value, Mapping):
            inner = _clean_text(value)
            if inner:
                return inner
    return ""


def _event_system(item: Mapping[str, Any], text: str) -> bool:
    for key in ("system", "is_system"):
        if bool(item.get(key)):
            return True
    if item.get("isSystem"):
        return True
    kind = str(item.get("subtype") or item.get("type") or item.get("kind") or "").lower()
    if kind in _SLACK_SYSTEM_SUBTYPES or kind in ("system", "join", "part", "quit", "kick", "topic", "mode"):
        return True
    return _looks_system(text)


def _event_timestamp(item: Mapping[str, Any]) -> datetime | None:
    for key in ("created", "createdDateTime", "created_at", "iso", "datetime", "timestamp", "ts", "when", "time"):
        moment = parse_ts(item.get(key))
        if moment is not None:
            return moment
    date_value = item.get("date")
    time_value = item.get("time")
    if date_value and time_value:
        return combine_day_time(str(date_value), str(time_value))
    return parse_ts(date_value)


def _parse_events_container(data: Mapping[str, Any], events: list[Any], parsed: dict[str, Any]) -> None:
    source, parser = _classify_events(data, events)
    rows = [item for item in events if isinstance(item, Mapping)]
    if source == "teams":
        _parse_teams_events(data, rows, parsed)
    elif source == "telegram":
        _parse_telegram_events(data, rows, parsed)
    elif source == "whatsapp":
        _parse_whatsapp(rows, data, parsed)
    elif source == "irc":
        _parse_irc(rows, data, parsed)
    else:
        _parse_event_list(rows, parsed, source=source, parser=parser)


def _classify_events(data: Mapping[str, Any], events: list[Any]) -> tuple[str, str]:
    keys = _union_keys(events)
    container = {str(key).lower() for key in data.keys()}
    schema = str(data.get("schema") or "").lower()
    if schema.startswith("eva.teams") or "created" in keys or "createddatetime" in keys:
        return "teams", "teams-events-json"
    if "nick" in keys or "kind" in keys:
        return "irc", "irc-events-json"
    if "iso" in keys and "ts" in keys and ("chat" in keys or "chat" in container):
        return "telegram", "telegram-events-json"
    if "team" in container or "channel" in container and isinstance(data.get("channel"), Mapping):
        return "teams", "teams-events-json"
    if "chat" in keys or "chat_id" in keys or "chat" in container:
        if "user" in keys or "user_name" in keys:
            return "telegram", "telegram-events-json"
        if "from" in keys or "sender" in keys or "author" in keys:
            return "whatsapp", "whatsapp-export-json"
    if "created" in container or "createddatetimes" in container:
        return "teams", "teams-events-json"
    return "events", "events-json"


def _parse_teams_events(data: Mapping[str, Any], events: list[Mapping[str, Any]], parsed: dict[str, Any]) -> None:
    team_name = _display_name(data.get("team")) or _first_str(data, "team_name", "teamName", "team_id")
    channel_name = _display_name(data.get("channel")) or _first_str(data, "channel_name", "channelName")
    conversation = " / ".join(part for part in (team_name, channel_name) if part) or "Teams"
    parsed.update(
        source="teams",
        parser="teams-events-json",
        kind="chat",
        title=f"{conversation} — Teams export",
        conversation=conversation,
    )
    for item in events:
        moment = _event_timestamp(item)
        if moment is None:
            parsed["omitted_undated"] = int(parsed.get("omitted_undated", 0)) + 1
            continue
        text = _event_text(item)
        author = _event_author(item)
        is_reply = bool(item.get("reply_to") or item.get("replyToId"))
        _add_event(parsed, moment, author, text, system=_event_system(item, text),
                   thread_reply=is_reply, conversation=conversation)


def _parse_telegram_events(data: Mapping[str, Any], events: list[Mapping[str, Any]], parsed: dict[str, Any]) -> None:
    first_chat = next((str(item.get("chat")) for item in events if item.get("chat")), None)
    conversation = first_chat or _display_name(data.get("chat")) or _first_str(data, "chat_title", "chat") or "Telegram"
    parsed.update(
        source="telegram",
        parser="telegram-events-json",
        kind="chat",
        title=f"{conversation} — Telegram export",
        conversation=conversation,
    )
    for item in events:
        moment = _event_timestamp(item)
        if moment is None:
            parsed["omitted_undated"] = int(parsed.get("omitted_undated", 0)) + 1
            continue
        text = _event_text(item)
        author = _event_author(item)
        chat = str(item.get("chat") or conversation)
        _add_event(parsed, moment, author, text, system=_event_system(item, text),
                   thread_reply=bool(item.get("reply_to")), conversation=chat)


def _parse_whatsapp(messages: list[Mapping[str, Any]], data: Mapping[str, Any], parsed: dict[str, Any]) -> None:
    chat_value = data.get("chat")
    if isinstance(chat_value, Mapping):
        chat = _display_name(chat_value) or str(chat_value.get("id") or "WhatsApp")
    elif isinstance(chat_value, str) and chat_value.strip():
        chat = chat_value.strip()
    else:
        chat = _first_str(data, "chat_name", "chatName", "group", "group_name") or "WhatsApp"
    parsed.update(
        source="whatsapp",
        parser="whatsapp-export-json",
        kind="chat",
        title=f"{chat} — WhatsApp export",
        conversation=chat,
    )
    for item in messages:
        if not isinstance(item, Mapping):
            continue
        moment = _event_timestamp(item)
        if moment is None:
            parsed["omitted_undated"] = int(parsed.get("omitted_undated", 0)) + 1
            continue
        text = _event_text(item)
        author = _event_author(item)
        system = _event_system(item, text) or str(item.get("type") or "").lower() in ("gp2", "system")
        _add_event(parsed, moment, author, text, system=system,
                   conversation=str(item.get("chat") or chat))


def _parse_irc(messages: list[Mapping[str, Any]], data: Mapping[str, Any], parsed: dict[str, Any]) -> None:
    channel = _display_name(data.get("channel")) or _first_str(data, "channel_name") or "IRC"
    parsed.update(
        source="irc",
        parser="irc-export-json",
        kind="chat",
        title=f"{channel} — IRC export",
        conversation=channel,
    )
    for item in messages:
        if not isinstance(item, Mapping):
            continue
        moment = _event_timestamp(item)
        if moment is None:
            parsed["omitted_undated"] = int(parsed.get("omitted_undated", 0)) + 1
            continue
        text = _event_text(item)
        author = _event_author(item)
        kind = str(item.get("kind") or "message").lower()
        system = kind not in ("message", "privmsg", "say", "chat", "text", "action", "me", "notice")
        _add_event(parsed, moment, author, text, system=system,
                   conversation=str(item.get("channel") or channel))


def _parse_event_list(events: list[Any], parsed: dict[str, Any], *, source: str, parser: str) -> None:
    rows = [item for item in events if isinstance(item, Mapping)]
    parsed.update(
        source=source,
        parser=parser,
        kind="chat",
        title=f"{parsed.get('title') or 'export'} — {source} events",
        conversation=source,
    )
    for item in rows:
        moment = _event_timestamp(item)
        if moment is None:
            parsed["omitted_undated"] = int(parsed.get("omitted_undated", 0)) + 1
            continue
        text = _event_text(item)
        _add_event(parsed, moment, _event_author(item), text, system=_event_system(item, text),
                   thread_reply=bool(item.get("thread_reply") or item.get("is_thread_reply") or item.get("reply_to")),
                   conversation=str(item.get("chat") or item.get("channel") or parsed.get("conversation") or source))


# ── minutes JSON ─────────────────────────────────────────────────────────────


def _attendee_name(value: object) -> str | None:
    if isinstance(value, str):
        text = re.sub(r"\s*<[^>]*>\s*$", "", value.strip())
        text = re.sub(r"\s*\([^)]*\)\s*$", "", text).strip()
        return text or None
    if isinstance(value, Mapping):
        return _first_str(value, "name", "display_name", "email")
    return None


def _normalize_action(raw: object, *, meeting: str, meeting_date: str | None) -> dict[str, Any] | None:
    if isinstance(raw, Mapping):
        action = _first_str(raw, "action", "task", "item", "text", "title", "description")
        owner = _first_str(raw, "owner", "assignee", "assigned_to", "who", "responsible")
        due = _first_str(raw, "due", "deadline", "due_date", "by", "date")
        status = _first_str(raw, "status") or "open"
        ident = _first_str(raw, "id")
    elif isinstance(raw, str):
        action = raw.strip()
        owner = None
        due = None
        status = "open"
        ident = None
    else:
        return None
    if not action:
        return None
    return {
        "id": ident,
        "action": action,
        "owner": owner,
        "due": due,
        "status": status,
        "meeting": meeting,
        "meeting_date": meeting_date,
    }


def _normalize_decision(raw: object, *, meeting: str, meeting_date: str | None) -> dict[str, Any] | None:
    if isinstance(raw, Mapping):
        decision = _first_str(raw, "decision", "text", "title", "item")
        rationale = _first_str(raw, "rationale", "reason", "why")
        owner = _first_str(raw, "owner", "assignee", "who")
        ident = _first_str(raw, "id")
    elif isinstance(raw, str):
        decision = raw.strip()
        rationale = None
        owner = None
        ident = None
    else:
        return None
    if not decision:
        return None
    return {
        "id": ident,
        "decision": decision,
        "rationale": rationale,
        "owner": owner,
        "meeting": meeting,
        "meeting_date": meeting_date,
    }


def _normalize_question(raw: object) -> str | None:
    if isinstance(raw, Mapping):
        return _first_str(raw, "question", "text", "title", "item")
    if isinstance(raw, str):
        return raw.strip() or None
    return None


def _minutes_date(inner: Mapping[str, Any]) -> tuple[str | None, str | None]:
    event = inner.get("event") if isinstance(inner.get("event"), Mapping) else {}
    raw_date = _first_str(inner, "date") or _first_str(event, "date")
    raw_time = _first_str(inner, "time") or _first_str(event, "time")
    date_str = None
    if raw_date:
        match = _DATE_IN_TEXT_RE.search(raw_date)
        if match:
            date_str = match.group(1)
    time_str = None
    if raw_time:
        match = re.match(r"^(\d{1,2}:\d{2})", raw_time)
        if match:
            time_str = match.group(1)
    return date_str, time_str


def _parse_minutes_obj(data: Mapping[str, Any], parsed: dict[str, Any]) -> None:
    inner = data.get("minutes") if isinstance(data.get("minutes"), Mapping) else data
    title = _first_str(inner, "title") or _first_str(data, "title") or parsed["title"] or "Untitled minutes"
    date_str, time_str = _minutes_date(inner)
    parsed.update(
        source="minutes",
        parser="minutes-json",
        kind="minutes",
        title=title,
        conversation=title,
    )
    attendees: list[str] = []
    for raw in inner.get("attendees") or []:
        name = _attendee_name(raw)
        if name and name not in attendees:
            attendees.append(name)
    actions: list[dict[str, Any]] = []
    for raw in inner.get("actions") or []:
        action = _normalize_action(raw, meeting=title, meeting_date=date_str)
        if action:
            actions.append(action)
    decisions: list[dict[str, Any]] = []
    for raw in inner.get("decisions") or []:
        decision = _normalize_decision(raw, meeting=title, meeting_date=date_str)
        if decision:
            decisions.append(decision)
    questions = [text for raw in inner.get("questions") or [] if (text := _normalize_question(raw))]
    parsed["attendees"].extend(attendees)
    parsed["actions"].extend(actions)
    parsed["decisions"].extend(decisions)
    parsed["questions"].extend(questions)

    # chat turns: canonical timeline first, else chat_log / transcript text
    turns: list[dict[str, Any]] = []
    timeline = inner.get("timeline")
    if isinstance(timeline, list):
        for item in timeline:
            if not isinstance(item, Mapping):
                continue
            text = _clean_text(item.get("text"))
            if not text:
                continue
            turns.append(
                {
                    "time": str(item.get("timestamp") or item.get("time") or "").strip() or None,
                    "speaker": _first_str(item, "speaker", "author", "name"),
                    "text": text,
                }
            )
    if not turns:
        chat_text = inner.get("chat_log") or inner.get("transcript")
        if isinstance(chat_text, str) and chat_text.strip():
            turns = _parse_chat_lines(chat_text)
    if turns:
        if date_str:
            for turn in turns:
                clock = turn.get("time") or time_str or "00:00"
                moment = combine_day_time(date_str, clock)
                _add_event(parsed, moment, turn.get("speaker") or "unknown", turn.get("text"),
                           conversation=title)
        else:
            parsed["warnings"].append(
                "Minutes has chat turns but no meeting date; chat turns were not placed on the timeline."
            )

    parsed["meetings"].append(
        {
            "title": title,
            "date": date_str,
            "time": time_str,
            "attendees": attendees,
            "summary": _first_str(inner, "summary"),
            "decisions": len(decisions),
            "actions": len(actions),
            "questions": len(questions),
        }
    )


def _parse_chat_lines(text: str) -> list[dict[str, Any]]:
    turns: list[dict[str, Any]] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        line = line.strip()
        if not line:
            continue
        for pattern in _TURN_PATTERNS:
            match = pattern.match(line)
            if match:
                groups = match.groupdict()
                speaker = (groups.get("speaker") or "").strip().strip("*").strip()
                body = (groups.get("text") or "").strip()
                if speaker and body:
                    turns.append(
                        {
                            "time": (groups.get("time") or "").strip() or None,
                            "speaker": speaker,
                            "text": body,
                        }
                    )
                break
    return turns


# ── Markdown dispatch and parsers ────────────────────────────────────────────


def _parse_markdown_root(text: str, parsed: dict[str, Any], *, filename: str = "input") -> None:
    head = next((line.strip() for line in text.split("\n") if line.strip()), "")
    if re.match(r"^#\s+.+\s+—\s+Slack export\s*$", head):
        _parse_slack_markdown(text, parsed)
        return
    if re.match(r"^#\s+Teams export\s+—\s+", head):
        _parse_day_markdown(text, parsed, style="teams")
        return
    if re.match(r"^#\s+Telegram export(?:\s|$)", head):
        _parse_day_markdown(text, parsed, style="telegram")
        return
    if _looks_like_minutes_markdown(text):
        _parse_minutes_markdown(text, parsed, filename=filename)
        return
    if _has_day_chat_lines(text):
        _parse_day_markdown(text, parsed, style="chat", filename=filename)
        return
    _parse_notes_markdown(text, parsed, filename=filename)


def _looks_like_minutes_markdown(text: str) -> bool:
    has_actions = "## Action items" in text and "| ID | Action |" in text
    has_sections = "## Attendees" in text and ("## Decisions" in text or "**Date:**" in text)
    return has_actions or has_sections


def _has_day_chat_lines(text: str) -> bool:
    has_day = False
    has_line = False
    for line in text.split("\n"):
        stripped = line.strip()
        if re.match(r"^##\s+\d{4}-\d{2}-\d{2}", stripped):
            has_day = True
        if _DAY_MESSAGE_RE.match(stripped) or _SLACK_MD_MSG_PLAIN_RE.match(stripped):
            has_line = True
        if has_day and has_line:
            return True
    return False


def _parse_slack_markdown(text: str, parsed: dict[str, Any]) -> None:
    lines = text.replace("\r\n", "\n").split("\n")
    head = next((line.strip() for line in lines if line.strip()), "")
    match = re.match(r"^#\s+(.+?)\s+—\s+Slack export\s*$", head)
    conversation = match.group(1).strip() if match else "slack"
    parsed.update(
        source="slack",
        parser="slack-export-markdown",
        kind="chat",
        title=f"{conversation} — Slack export",
        conversation=conversation,
    )
    current_day: str | None = None
    last_event: dict[str, Any] | None = None
    for line in lines:
        stripped = line.strip()
        if not stripped:
            last_event = None
            continue
        day_match = re.match(r"^##\s+(\d{4}-\d{2}-\d{2})(?:\s+\([^)]*\))?\s*$", stripped)
        if day_match:
            current_day = day_match.group(1)
            last_event = None
            continue
        if current_day is None or stripped.startswith("#"):
            continue
        match = _SLACK_MD_MSG_RE.match(stripped)
        thread_reply = True
        if match is None:
            match = _SLACK_MD_MSG_PLAIN_RE.match(stripped)
            thread_reply = False
        if match is not None:
            last_event = _append_inline_event(parsed, current_day, match.group(2), match.group(1),
                                              match.group(3), conversation=conversation,
                                              thread_reply=thread_reply)
            continue
        if last_event is not None and not stripped.startswith("|"):
            last_event["text"] = f"{last_event['text']}\n{stripped}".strip()


def _parse_day_markdown(text: str, parsed: dict[str, Any], *, style: str,
                        filename: str = "input") -> None:
    head = next((line.strip() for line in text.split("\n") if line.strip()), "")
    if style == "teams":
        match = re.match(r"^#\s+Teams export\s+—\s+(.+?)\s+\(\d+ messages\)\s*$", head)
        conversation = match.group(1).strip() if match else "Teams"
        parsed.update(
            source="teams",
            parser="teams-export-markdown",
            kind="chat",
            title=f"{conversation} — Teams export",
            conversation=conversation,
        )
    elif style == "telegram":
        conversation = str(parsed.get("conversation") or "Telegram")
        parsed.update(
            source="telegram",
            parser="telegram-export-markdown",
            kind="chat",
            title="Telegram export",
            conversation=conversation,
        )
    else:
        title = str(parsed.get("title") or Path(filename).stem)
        parsed.update(
            source=str(parsed.get("source") or "notes"),
            parser="chat-transcript-markdown",
            kind="chat",
            title=title,
            conversation=str(parsed.get("conversation") or title),
        )
    conversation = str(parsed.get("conversation") or "")
    current_day: str | None = None
    last_event: dict[str, Any] | None = None
    for line in text.replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        if not stripped:
            last_event = None
            continue
        day_match = re.match(r"^##\s+(\d{4}-\d{2}-\d{2})(?:\s+\([^)]*\))?\s*$", stripped)
        if day_match:
            current_day = day_match.group(1)
            last_event = None
            continue
        if current_day is None or stripped.startswith("#"):
            continue
        match = _DAY_MESSAGE_RE.match(stripped)
        if match is not None:
            last_event = _append_inline_event(parsed, current_day, match.group(1), match.group(2),
                                              match.group(3), conversation=conversation)
            continue
        if last_event is not None:
            last_event["text"] = f"{last_event['text']}\n{stripped}".strip()


def _append_inline_event(parsed: dict[str, Any], day: str, clock: str, who: str, body: str,
                         *, conversation: str | None, thread_reply: bool = False) -> dict[str, Any] | None:
    line = _display_name(who) or who or "unknown"
    text = body.strip()
    moment = combine_day_time(day, clock)
    if moment is None:
        return None
    event = _event(moment, line, text, system=_looks_system(text),
                   thread_reply=thread_reply, conversation=conversation)
    parsed["events"].append(event)
    return event


def _parse_minutes_markdown(text: str, parsed: dict[str, Any], *, filename: str = "input") -> None:
    lines = text.replace("\r\n", "\n").split("\n")
    title = None
    for line in lines:
        match = re.match(r"^#\s+(.+?)\s*$", line.strip())
        if match:
            title = match.group(1).strip()
            break
    title = title or parsed.get("title") or Path(filename).stem
    date_match = re.search(r"\*\*Date:\*\*\s*(\d{4}-\d{2}-\d{2})", text)
    date_str = date_match.group(1) if date_match else None
    if date_str is None:
        file_match = _FILENAME_DATE_RE.search(Path(filename).stem)
        if file_match:
            date_str = file_match.group(1)
    time_match = re.search(r"\*\*Time:\*\*\s*(\d{1,2}:\d{2})", text)
    time_str = time_match.group(1) if time_match else None
    parsed.update(
        source="minutes",
        parser="minutes-markdown",
        kind="minutes",
        title=title,
        conversation=title,
    )
    section: str | None = None
    attendees: list[str] = []
    actions: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    current_decision: dict[str, Any] | None = None
    current_decision_indent = 0

    for line in lines:
        stripped = line.strip()
        heading = re.match(r"^##\s+(.+?)\s*$", stripped)
        if heading:
            section = heading.group(1).strip().lower()
            current_decision = None
            continue
        if section is None:
            continue
        if section == "attendees":
            if stripped.startswith("- "):
                body = stripped[2:].strip()
                bold = re.match(r"^\*\*(.+?)\*\*", body)
                name = bold.group(1) if bold else body.split(" — ")[0].split(" - ")[0]
                name = _attendee_name(name)
                if name and name not in attendees:
                    attendees.append(name)
        elif section == "decisions":
            indent = len(line) - len(line.lstrip())
            if current_decision is not None and indent > current_decision_indent:
                owner_match = re.search(r"Owner:\s*([^·]+)", stripped)
                rationale_match = re.search(r"Rationale:\s*([^·]+)", stripped)
                if owner_match and not current_decision.get("owner"):
                    current_decision["owner"] = owner_match.group(1).strip()
                if rationale_match and not current_decision.get("rationale"):
                    current_decision["rationale"] = rationale_match.group(1).strip()
                continue
            if stripped.startswith("- "):
                body = stripped[2:].strip()
                ident = None
                match = re.match(r"^\*\*(.+?)\*\*$", body)
                if match:
                    body = match.group(1).strip()
                dash = re.match(r"^([A-Z]+\d+)\s+[—–-]\s+(.*)$", body)
                if dash:
                    ident, body = dash.group(1), dash.group(2).strip()
                current_decision = _normalize_decision(
                    {"id": ident, "decision": body}, meeting=title, meeting_date=date_str
                )
                if current_decision:
                    decisions.append(current_decision)
                current_decision_indent = indent
        elif section in ("action items", "actions"):
            if not stripped.startswith("|"):
                continue
            cells = _table_cells(stripped)
            if not cells:
                continue
            if cells[0].lower() == "id" and len(cells) > 1 and "action" in cells[1].lower():
                continue
            if all(re.fullmatch(r":?-{2,}:?", cell or "") for cell in cells):
                continue
            if len(cells) < 2:
                continue
            padded = cells + [""] * (5 - len(cells))
            ident = _none_if_dash(padded[0])
            action_text = padded[1] or ""
            owner = _none_if_dash(padded[2])
            due = _none_if_dash(padded[3])
            status = _none_if_dash(padded[4]) or "open"
            action = _normalize_action(
                {"id": ident, "action": action_text, "owner": owner, "due": due, "status": status},
                meeting=title,
                meeting_date=date_str,
            )
            if action:
                actions.append(action)
        elif section in ("timeline", "discussion"):
            match = _TIMELINE_TS_RE.match(stripped)
            time_value = None
            if match:
                time_value = match.group("time")
                speaker = match.group("speaker").strip()
                body = match.group("text").strip()
            else:
                match = _TIMELINE_PLAIN_RE.match(stripped)
                if match:
                    speaker = match.group("speaker").strip()
                    body = match.group("text").strip()
                else:
                    if parsed.get("_last_event") is not None and (line.startswith("  ") or line.startswith("\t")):
                        last = parsed["_last_event"]
                        last["text"] = f"{last['text']}\n{stripped}".strip()
                    continue
            if date_str:
                moment = combine_day_time(date_str, time_value or time_str or "00:00")
                event = _add_event(parsed, moment, speaker, body, conversation=title)
                parsed["_last_event"] = event
            else:
                parsed["_last_event"] = None

    parsed.pop("_last_event", None)
    parsed["attendees"].extend(attendees)
    parsed["actions"].extend(actions)
    parsed["decisions"].extend(decisions)
    parsed["meetings"].append(
        {
            "title": title,
            "date": date_str,
            "time": time_str,
            "attendees": attendees,
            "summary": None,
            "decisions": len(decisions),
            "actions": len(actions),
            "questions": 0,
        }
    )
    if date_str is None and parsed.get("events"):
        parsed["warnings"].append("Minutes Markdown has no date; chat turns were not placed on the timeline.")


def _table_cells(row: str) -> list[str]:
    body = row.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", body)]


def _none_if_dash(value: str) -> str | None:
    text = value.strip()
    if text in ("", "-", "—", "–", "None", "none", "null"):
        return None
    return text


def _parse_notes_markdown(text: str, parsed: dict[str, Any], *, filename: str = "input") -> None:
    lines = text.replace("\r\n", "\n").split("\n")
    title: str | None = None
    for line in lines:
        match = re.match(r"^#\s+(.+?)\s*$", line.strip())
        if match:
            title = match.group(1).strip()
            break
    title = title or parsed.get("title") or Path(filename).stem
    date_str: str | None = None
    for line in lines[:20]:
        match = re.match(r"^##\s+(\d{4}-\d{2}-\d{2})\b", line.strip())
        if match:
            date_str = match.group(1)
            break
        match = re.match(r"^(?i:date)\s*:\s*(\d{4}-\d{2}-\d{2})\b", line.strip())
        if match:
            date_str = match.group(1)
            break
    if date_str is None:
        file_match = _FILENAME_DATE_RE.search(Path(filename).stem)
        if file_match:
            date_str = file_match.group(1)
    if date_str is None:
        for line in lines[:20]:
            match = _DATE_IN_TEXT_RE.search(line)
            if match:
                date_str = match.group(1)
                break
    parsed.update(
        source="notes",
        parser="markdown-notes",
        kind="notes",
        title=title,
        conversation=title,
    )
    current_date = date_str
    event: dict[str, Any] | None = None
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            heading = re.match(r"^##\s+(\d{4}-\d{2}-\d{2})\b", stripped)
            if heading:
                current_date = heading.group(1)
            elif re.match(r"^#\s+", stripped) and title and stripped.lstrip("# ").strip() == title:
                pass
            continue
        if re.match(r"^(?i:date)\s*:\s*\d{4}-\d{2}-\d{2}\b", stripped):
            continue
        slack_like = _SLACK_MD_MSG_PLAIN_RE.match(stripped)
        bullet_like = _DAY_MESSAGE_RE.match(stripped)
        if slack_like and current_date:
            event = _append_inline_event(parsed, current_date, slack_like.group(2), slack_like.group(1),
                                         slack_like.group(3), conversation=title)
            continue
        if bullet_like and current_date:
            event = _append_inline_event(parsed, current_date, bullet_like.group(1), bullet_like.group(2),
                                         bullet_like.group(3), conversation=title)
            continue
        if event is not None and line.startswith((" ", "\t")) and not stripped.startswith("#"):
            event["text"] = f"{event['text']}\n{stripped}".strip()
            continue
        note_text = _MD_BULLET_RE.sub("", stripped).strip()
        if note_text:
            parsed["notes"].append({"text": note_text, "date": current_date, "title": title})
        event = None


def parse_source_metadata(path: object) -> dict[str, Any]:
    """Cheap parse for listing: returns parser/source/kind and counts."""
    parsed = parse_file(path)
    return {
        "file": parsed["file"],
        "path": parsed["path"],
        "size": parsed["size"],
        "detected": bool(parsed.get("detected")),
        "source": parsed["source"],
        "parser": parsed["parser"],
        "kind": parsed["kind"],
        "title": parsed["title"],
        "events": len(parsed["events"]),
        "actions": len(parsed["actions"]),
        "notes": len(parsed["notes"]),
        "warnings": list(parsed["warnings"]),
        "error": parsed.get("error"),
    }


__all__ = [
    "DigestError",
    "MAX_FILE_BYTES",
    "SUPPORTED_SUFFIXES",
    "combine_day_time",
    "iso_z",
    "parse_file",
    "parse_source_metadata",
    "parse_text",
    "parse_time_of_day",
    "parse_ts",
]