"""Digest builder: window resolution, input discovery, merging and aggregation.

``build_digest`` reads the export files (never the network), applies the UTC
date window, merges events by day, counts per source/participant/hour, extracts
highlights and minutes action items (with a carry-over list), and renders the
Markdown form. ``write_digest`` renders Markdown, print-ready HTML or plain text
and saves it under ``services.data_dir`` (plus any policy-checked path given).
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from . import parsers, render, store
from .parsers import SUPPORTED_SUFFIXES, DigestError, iso_z, parse_ts

DIGEST_SCHEMA = "eva.comms-digest/1"
MAX_INPUT_FILES = 500
MAX_ITEMS_LIMIT = 5000
DEFAULT_LOOKBACK_DAYS = 1
DEFAULT_MAX_ITEMS = 200
DEFAULT_TITLE = "Comms digest"
DISCLOSURE = (
    "Built deterministically from the export files supplied to this plugin (nothing was fetched from "
    "the network, no model was called and no text was rewritten). The digest reflects only those files; "
    "check the source services for authoritative message state and treat action items as notes, not "
    "assignments. Not legal advice."
)

_DONE_STATUSES = frozenset({"done", "closed", "completed", "cancelled", "canceled", "resolved"})
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_IN_TEXT_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_FORMAT_EXTENSIONS = {"markdown": ".md", "html": ".html", "text": ".txt"}


# ── settings ────────────────────────────────────────────────────────────────


def _raw_setting(services: Any, key: str, default: object) -> object:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _int_setting(services: Any, key: str, default: int, low: int, high: int) -> int:
    value = _raw_setting(services, key, default)
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _str_setting(services: Any, key: str, default: str) -> str:
    value = _raw_setting(services, key, default)
    text = str(value).strip()
    return text or default


def _clock_now(clock: object = None) -> datetime:
    if callable(clock):
        moment = clock()
    elif isinstance(clock, datetime):
        moment = clock
    else:
        moment = datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _parse_date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    match = _DATE_IN_TEXT_RE.search(value)
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(1))
    except ValueError:
        return None


def _clip(text: object, limit: int) -> str:
    single = " ".join(str(text or "").split())
    if len(single) <= limit:
        return single
    return single[: max(1, limit - 1)].rstrip() + "…"


# ── window ──────────────────────────────────────────────────────────────────


def parse_bound(value: object, label: str, *, end: bool) -> tuple[datetime | None, bool]:
    """Parse a since/until bound. Date-only values expand to start/end of UTC day."""
    if value is None:
        return None, False
    text = str(value).strip()
    if not text:
        return None, False
    if _DATE_ONLY_RE.fullmatch(text):
        try:
            parsed_day = date.fromisoformat(text)
        except ValueError as exc:
            raise DigestError(f"{label} must be YYYY-MM-DD or an ISO-8601 datetime.", "invalid_input") from exc
        clock = time(23, 59, 59) if end else time(0, 0, 0)
        return datetime.combine(parsed_day, clock).replace(tzinfo=timezone.utc), True
    moment = parse_ts(text)
    if moment is None:
        raise DigestError(f"{label} must be YYYY-MM-DD or an ISO-8601 datetime.", "invalid_input")
    return moment, False


def resolve_window(since: object, until: object, lookback_days: int, now: datetime) -> tuple[dict[str, Any], datetime, datetime]:
    """Resolve the UTC window dictionary and its inclusive start/end datetimes."""
    since_dt, since_date_only = parse_bound(since, "since", end=False)
    until_dt, _until_date_only = parse_bound(until, "until", end=True)
    span = max(0, int(lookback_days) - 1)
    if since_dt is None and until_dt is None:
        end_date = now.date()
        start_date = end_date - timedelta(days=span)
        since_dt = datetime.combine(start_date, time(0, 0, 0)).replace(tzinfo=timezone.utc)
        until_dt = datetime.combine(end_date, time(23, 59, 59)).replace(tzinfo=timezone.utc)
    elif since_dt is None:
        end_date = until_dt.date()
        start_date = end_date - timedelta(days=span)
        since_dt = datetime.combine(start_date, time(0, 0, 0)).replace(tzinfo=timezone.utc)
    elif until_dt is None:
        if since_date_only:
            until_dt = datetime.combine(since_dt.date(), time(23, 59, 59)).replace(tzinfo=timezone.utc)
        else:
            until_dt = max(now, since_dt) if since_dt <= now else since_dt
    if since_dt > until_dt:
        raise DigestError("since must be on or before until.", "invalid_input")
    window = {
        "since": iso_z(since_dt),
        "until": iso_z(until_dt),
        "since_date": since_dt.date().isoformat(),
        "until_date": until_dt.date().isoformat(),
        "timezone": "UTC",
        "label": (
            f"{since_dt.strftime('%Y-%m-%d %H:%M')} UTC → {until_dt.strftime('%Y-%m-%d %H:%M')} UTC"
        ),
        "lookback_days": int(lookback_days),
        "days": (until_dt.date() - since_dt.date()).days + 1,
    }
    return window, since_dt, until_dt


# ── inputs ──────────────────────────────────────────────────────────────────


def default_inbox(services: Any) -> Path:
    """The plugin's default inbox folder under its data directory."""
    return Path(services.data_dir) / "inbox"


def _read_denial(services: Any, path: Path) -> str | None:
    try:
        denial = services.policy.check_read(str(path))
    except Exception as exc:  # policy failures are treated as refusals
        return f"policy error: {exc}"
    return str(denial) if denial else None


def collect_input_files(services: Any, inputs: object = None, inbox: object = None) -> tuple[list[Path], list[str]]:
    """Expand input files/directories (or the default inbox) into a sorted file list."""
    raw: list[str] = []
    if isinstance(inputs, (list, tuple)):
        for item in inputs:
            if isinstance(item, str) and item.strip():
                raw.append(item.strip())
    elif isinstance(inputs, str) and inputs.strip():
        raw.append(inputs.strip())
    if isinstance(inbox, str) and inbox.strip():
        raw.append(inbox.strip())
    default_used = not raw
    if default_used:
        raw.append(str(default_inbox(services)))
    warnings: list[str] = []
    files: list[Path] = []
    seen: set[Path] = set()
    capped = False
    for entry in raw:
        target = Path(os.path.expanduser(entry))
        try:
            target = target.resolve()
        except OSError:
            pass
        if not target.exists():
            if default_used and len(raw) == 1:
                warnings.append(f"Default inbox folder not found: {target}")
            else:
                warnings.append(f"Input path not found: {entry}")
            continue
        if target.is_dir():
            denial = _read_denial(services, target)
            if denial:
                warnings.append(f"Read denied for directory {target}: {denial}")
                continue
            try:
                children = sorted(target.iterdir(), key=lambda item: item.name.lower())
            except OSError as exc:
                warnings.append(f"Could not list {target}: {exc.strerror or type(exc).__name__}")
                continue
            for child in children:
                if not child.is_file() or child.name.startswith("."):
                    continue
                if child.suffix.lower() not in SUPPORTED_SUFFIXES:
                    continue
                try:
                    resolved = child.resolve()
                except OSError:
                    resolved = child
                if resolved in seen:
                    continue
                seen.add(resolved)
                files.append(resolved)
                if len(files) >= MAX_INPUT_FILES:
                    warnings.append(f"Input file limit ({MAX_INPUT_FILES}) reached; extra files were ignored.")
                    capped = True
                    break
        elif target.is_file():
            try:
                resolved = target.resolve()
            except OSError:
                resolved = target
            if resolved not in seen:
                seen.add(resolved)
                files.append(resolved)
        if capped:
            break
    files.sort(key=lambda item: (0 if item.suffix.lower() == ".json" else 1, item.name.lower(), str(item)))
    return files, warnings


# ── build ───────────────────────────────────────────────────────────────────


def build_digest(
    services: Any,
    *,
    inputs: object = None,
    inbox: object = None,
    since: object = None,
    until: object = None,
    max_items: int | None = None,
    title: str | None = None,
    clock: object = None,
) -> dict[str, Any]:
    """Build the digest from export files and return {markdown, json, sources, counts, window}."""
    lookback = _int_setting(services, "lookback_days", DEFAULT_LOOKBACK_DAYS, 1, 365)
    configured_max = _int_setting(services, "max_items", DEFAULT_MAX_ITEMS, 1, MAX_ITEMS_LIMIT)
    configured_title = _str_setting(services, "title", DEFAULT_TITLE)
    cap = configured_max if max_items is None else max(1, min(int(max_items), MAX_ITEMS_LIMIT))
    resolved_title = (title or "").strip() or configured_title
    now = _clock_now(clock)
    window, since_dt, until_dt = resolve_window(since, until, lookback, now)
    since_date, until_date = since_dt.date(), until_dt.date()

    files, input_warnings = collect_input_files(services, inputs, inbox)
    warnings = list(input_warnings)
    if not files:
        denied_warning = next((item for item in input_warnings if "Read denied" in item), None)
        if denied_warning:
            raise DigestError(denied_warning, "read_denied")
        raise DigestError(
            "No input files found. Pass inputs (export files or directories) or an inbox folder, "
            "or put exports in the plugin's inbox folder under its data directory.",
            "no_inputs",
        )

    parsed_sources: list[dict[str, Any]] = []
    for path in files:
        denial = _read_denial(services, path)
        if denial:
            entry = parsers._empty_parsed(path)
            entry["error"] = "read_denied"
            entry["warnings"].append(f"Read denied: {denial}")
            parsed_sources.append(entry)
            warnings.append(f"{path.name}: read denied: {denial}")
            continue
        parsed = parsers.parse_file(path, max_items=cap)
        parsed_sources.append(parsed)
        for message in parsed.get("warnings") or []:
            warnings.append(f"{path.name}: {message}")
    detected = [src for src in parsed_sources if src.get("detected")]
    if not detected:
        denied = [src for src in parsed_sources if src.get("error") == "read_denied"]
        if denied and len(denied) == len(parsed_sources):
            detail = denied[0]["warnings"][0] if denied[0]["warnings"] else "policy refusal"
            raise DigestError(f"Read denied for every input file: {detail}", "read_denied")
        raise DigestError(
            "No recognized export files among the inputs. Use digest_sources to see what each file matched.",
            "no_sources",
        )

    # ── events: window, sort, dedupe ────────────────────────────────────────
    all_events: list[dict[str, Any]] = []
    for src in detected:
        for event in src.get("events") or []:
            moment = event.get("ts")
            if moment is None:
                continue
            all_events.append(
                {
                    "ts": moment,
                    "author": event.get("author") or "unknown",
                    "text": event.get("text") or "",
                    "system": bool(event.get("system")),
                    "thread_reply": bool(event.get("thread_reply")),
                    "conversation": event.get("conversation"),
                    "source": src["source"],
                    "source_file": src["file"],
                    "source_path": src["path"],
                }
            )
    in_window = [event for event in all_events if since_dt <= event["ts"] <= until_dt]
    outside = len(all_events) - len(in_window)
    in_window.sort(
        key=lambda event: (
            event["ts"],
            event["source"],
            event.get("conversation") or "",
            event["author"],
            event["text"],
        )
    )
    seen: set[tuple[object, ...]] = set()
    deduped: list[dict[str, Any]] = []
    duplicates = 0
    for event in in_window:
        key = (
            event["source"],
            iso_z(event["ts"]),
            event["author"].lower(),
            " ".join(str(event["text"]).split()).lower(),
            event.get("conversation") or "",
        )
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        deduped.append(event)
    if outside:
        warnings.append(f"{outside} event(s) fell outside the digest window and were left out.")
    if duplicates:
        warnings.append(f"{duplicates} duplicate event(s) were merged across files.")

    # ── minutes: meetings, actions, decisions, notes ────────────────────────
    meetings: list[dict[str, Any]] = []
    meeting_keys: set[tuple[str, str]] = set()
    action_keys: set[tuple[str, str, str, str]] = set()
    closed_keys: set[tuple[str, str, str, str]] = set()
    closed_count = 0
    decision_keys: set[tuple[str, str]] = set()
    decisions: list[dict[str, Any]] = []
    notes: list[dict[str, Any]] = []
    action_file_counts: dict[str, int] = {}
    decision_file_counts: dict[str, int] = {}

    for src in detected:
        file_name = src["file"]
        file_key = src["path"]
        for meeting in src.get("meetings") or []:
            key = (str(meeting.get("title") or "").strip().lower(), str(meeting.get("date") or ""))
            if key in meeting_keys:
                continue
            meeting_keys.add(key)
            meetings.append(
                {
                    "title": meeting.get("title") or "Untitled minutes",
                    "date": meeting.get("date"),
                    "time": meeting.get("time"),
                    "attendees": list(meeting.get("attendees") or []),
                    "summary": meeting.get("summary"),
                    "decisions": int(meeting.get("decisions") or 0),
                    "actions": int(meeting.get("actions") or 0),
                    "questions": int(meeting.get("questions") or 0),
                    "open_actions": 0,
                    "source": file_name,
                    "source_path": file_key,
                    "parser": src.get("parser"),
                }
            )
        for raw_action in src.get("actions") or []:
            action = dict(raw_action)
            action["source"] = file_name
            action["source_path"] = file_key
            action["source_kind"] = src["source"]
            status = str(action.get("status") or "open").strip() or "open"
            action["status"] = status
            key = (
                str(action.get("action") or "").strip().lower(),
                str(action.get("owner") or "").strip().lower(),
                str(action.get("due") or ""),
                str(action.get("meeting_date") or ""),
            )
            if status.lower() in _DONE_STATUSES:
                if key not in closed_keys:
                    closed_keys.add(key)
                    closed_count += 1
                continue
            if not key[0] or key in action_keys:
                continue
            action_keys.add(key)
            action_file_counts[file_key] = action_file_counts.get(file_key, 0) + 1
        for raw_decision in src.get("decisions") or []:
            decision = dict(raw_decision)
            decision["source"] = file_name
            decision["source_path"] = file_key
            decision["source_kind"] = src["source"]
            key = (str(decision.get("decision") or "").strip().lower(), str(decision.get("meeting_date") or ""))
            if not key[0] or key in decision_keys:
                continue
            decision_keys.add(key)
            decisions.append(decision)
            decision_file_counts[file_key] = decision_file_counts.get(file_key, 0) + 1
        for note in src.get("notes") or []:
            note_date = note.get("date")
            if note_date:
                parsed_note_date = _parse_date(str(note_date))
                if parsed_note_date is not None and not (since_date <= parsed_note_date <= until_date):
                    continue
            notes.append(
                {
                    "text": note.get("text") or "",
                    "date": note_date,
                    "title": note.get("title") or src.get("title"),
                    "source": file_name,
                    "source_path": file_key,
                }
            )

    # Resolve open actions: open vs carry-over, overdue flags, meeting counts.
    open_actions: list[dict[str, Any]] = []
    carry_over: list[dict[str, Any]] = []
    meetings_by_key = {
        (str(item.get("title") or "").strip().lower(), str(item.get("date") or "")): item for item in meetings
    }
    seen_actions: set[tuple[str, str, str, str]] = set()
    for src in detected:
        for raw_action in src.get("actions") or []:
            action = dict(raw_action)
            action["source"] = src["file"]
            action["source_path"] = src["path"]
            action["source_kind"] = src["source"]
            status = str(action.get("status") or "open").strip() or "open"
            if status.lower() in _DONE_STATUSES:
                continue
            key = (
                str(action.get("action") or "").strip().lower(),
                str(action.get("owner") or "").strip().lower(),
                str(action.get("due") or ""),
                str(action.get("meeting_date") or ""),
            )
            if not key[0] or key in seen_actions or key not in action_keys:
                continue
            seen_actions.add(key)
            enriched = {
                "id": action.get("id"),
                "action": action.get("action"),
                "owner": action.get("owner"),
                "due": action.get("due"),
                "status": status,
                "source": src["file"],
                "meeting": action.get("meeting"),
                "meeting_date": action.get("meeting_date"),
            }
            due_date = _parse_date(action.get("due"))
            origin_date = _parse_date(action.get("meeting_date"))
            enriched["overdue"] = bool(due_date and due_date < until_date)
            if origin_date and origin_date < since_date:
                enriched["age_days"] = (since_date - origin_date).days
                carry_over.append(enriched)
            else:
                open_actions.append(enriched)
            meeting = meetings_by_key.get(
                (str(action.get("meeting") or "").strip().lower(), str(action.get("meeting_date") or ""))
            )
            if meeting is not None:
                meeting["open_actions"] += 1
            else:
                for item in meetings:
                    if str(item.get("title") or "").strip().lower() == str(action.get("meeting") or "").strip().lower():
                        item["open_actions"] += 1
                        break

    open_actions.sort(
        key=lambda item: (
            str(item.get("due") or "9999-99-99"),
            str(item.get("owner") or "~"),
            str(item.get("action") or ""),
        )
    )
    carry_over.sort(
        key=lambda item: (
            str(item.get("meeting_date") or ""),
            str(item.get("due") or "9999-99-99"),
            str(item.get("action") or ""),
        )
    )

    # ── participants, per-source counts, hours, days ────────────────────────
    non_system = [event for event in deduped if not event["system"]]
    system_count = len(deduped) - len(non_system)
    participant_counts: dict[str, dict[str, Any]] = {}
    for event in non_system:
        name = event["author"] or "unknown"
        bucket = participant_counts.setdefault(name, {"name": name, "count": 0, "sources": set()})
        bucket["count"] += 1
        bucket["sources"].add(event["source"])
    by_participant = [
        {"name": bucket["name"], "count": bucket["count"], "sources": sorted(bucket["sources"])}
        for bucket in participant_counts.values()
    ]
    by_participant.sort(key=lambda item: (-item["count"], item["name"].lower()))

    source_kinds: dict[str, dict[str, Any]] = {}
    for src in detected:
        kind = src["source"]
        bucket = source_kinds.setdefault(
            kind, {"files": 0, "events": 0, "messages": 0, "system": 0, "participants": set()}
        )
        bucket["files"] += 1
    file_stats: dict[str, dict[str, Any]] = {
        src["path"]: {"events": 0, "system": 0, "participants": set()} for src in detected
    }
    for event in deduped:
        kind = event["source"]
        bucket = source_kinds.setdefault(
            kind, {"files": 0, "events": 0, "messages": 0, "system": 0, "participants": set()}
        )
        bucket["events"] += 1
        if event["system"]:
            bucket["system"] += 1
        else:
            bucket["messages"] += 1
            bucket["participants"].add(event["author"])
        stats = file_stats.setdefault(
            event["source_path"], {"events": 0, "system": 0, "participants": set()}
        )
        stats["events"] += 1
        if event["system"]:
            stats["system"] += 1
        else:
            stats["participants"].add(event["author"])

    by_source: dict[str, dict[str, int]] = {}
    for kind in sorted(source_kinds):
        bucket = source_kinds[kind]
        by_source[kind] = {
            "files": bucket["files"],
            "events": bucket["events"],
            "messages": bucket["messages"],
            "system": bucket["system"],
            "participants": len(bucket["participants"]),
        }

    day_counts: dict[str, dict[str, int]] = {}
    hour_counts: dict[int, int] = {}
    day_events: dict[str, list[dict[str, Any]]] = {}
    for event in deduped:
        day_key = event["ts"].date().isoformat()
        bucket = day_counts.setdefault(day_key, {"count": 0, "messages": 0, "system": 0})
        bucket["count"] += 1
        if event["system"]:
            bucket["system"] += 1
        else:
            bucket["messages"] += 1
            hour_counts[event["ts"].hour] = hour_counts.get(event["ts"].hour, 0) + 1
        day_events.setdefault(day_key, []).append(event)
    by_day = [
        {"date": day_key, "count": value["count"], "messages": value["messages"], "system": value["system"]}
        for day_key, value in sorted(day_counts.items())
    ]
    by_hour = [{"hour": f"{hour:02d}:00", "count": count} for hour, count in sorted(hour_counts.items())]
    timeline: list[dict[str, Any]] = []
    for day_key in sorted(day_events):
        events = day_events[day_key]
        timeline.append(
            {
                "date": day_key,
                "weekday": date.fromisoformat(day_key).strftime("%A"),
                "count": len(events),
                "events": [
                    {
                        "ts": iso_z(event["ts"]),
                        "date": day_key,
                        "time": event["ts"].strftime("%H:%M"),
                        "source": event["source"],
                        "conversation": event.get("conversation") or "",
                        "author": event["author"],
                        "text": event["text"],
                        "system": bool(event["system"]),
                        "thread_reply": bool(event["thread_reply"]),
                    }
                    for event in events
                ],
            }
        )

    top_senders = [
        {"name": item["name"], "count": item["count"]}
        for item in by_participant
        if item["name"].lower() != "unknown"
    ][:5]
    if not top_senders and by_participant:
        top_senders = [{"name": by_participant[0]["name"], "count": by_participant[0]["count"]}]
    busiest_hours = sorted(by_hour, key=lambda item: (-item["count"], item["hour"]))[:3]
    busiest_day = None
    if by_day:
        best = sorted(by_day, key=lambda item: (-item["messages"], item["date"]))[0]
        if best["messages"] > 0:
            busiest_day = {"date": best["date"], "count": best["messages"]}
    recent_messages = [
        {
            "ts": iso_z(event["ts"]),
            "date": event["ts"].date().isoformat(),
            "time": event["ts"].strftime("%H:%M"),
            "source": event["source"],
            "conversation": event.get("conversation") or "",
            "author": event["author"],
            "text": _clip(event["text"], 240),
        }
        for event in non_system[-10:]
    ]
    highlights = {
        "top_senders": top_senders,
        "busiest_hours": busiest_hours,
        "busiest_day": busiest_day,
        "recent_messages": recent_messages,
    }

    source_entries: list[dict[str, Any]] = []
    for src in parsed_sources:
        if not src.get("detected"):
            source_entries.append(
                {
                    "file": src["file"],
                    "path": src["path"],
                    "source": None,
                    "parser": None,
                    "kind": "unknown",
                    "title": src.get("title"),
                    "conversation": None,
                    "events": 0,
                    "system_events": 0,
                    "participants": 0,
                    "actions": 0,
                    "decisions": 0,
                    "notes": 0,
                    "omitted": int(src.get("omitted") or 0),
                    "truncated": bool(src.get("truncated")),
                    "detected": False,
                    "error": src.get("error") or "unrecognized",
                    "warnings": list(src.get("warnings") or []),
                }
            )
            continue
        stats = file_stats.get(src["path"], {"events": 0, "system": 0, "participants": set()})
        source_entries.append(
            {
                "file": src["file"],
                "path": src["path"],
                "source": src["source"],
                "parser": src["parser"],
                "kind": src["kind"],
                "title": src["title"],
                "conversation": src.get("conversation"),
                "events": stats["events"],
                "system_events": stats["system"],
                "participants": len(stats["participants"]),
                "actions": action_file_counts.get(src["path"], 0),
                "decisions": decision_file_counts.get(src["path"], 0),
                "notes": sum(1 for note in notes if note.get("source_path") == src["path"]),
                "omitted": int(src.get("omitted") or 0),
                "truncated": bool(src.get("truncated")),
                "detected": True,
                "error": None,
                "warnings": list(src.get("warnings") or []),
            }
        )

    counts = {
        "files": len(files),
        "parsed": len(detected),
        "events": len(deduped),
        "messages": len(non_system),
        "system_messages": system_count,
        "participants": len(by_participant),
        "meetings": len(meetings),
        "decisions": len(decisions),
        "notes": len(notes),
        "actions_open": len(open_actions),
        "actions_carry_over": len(carry_over),
        "actions_closed": closed_count,
        "by_source": by_source,
        "by_participant": by_participant,
        "by_day": by_day,
        "by_hour": by_hour,
    }
    doc: dict[str, Any] = {
        "schema": DIGEST_SCHEMA,
        "title": resolved_title,
        "generated_at": iso_z(now),
        "timezone": "UTC",
        "window": window,
        "sources": source_entries,
        "counts": counts,
        "highlights": highlights,
        "timeline": timeline,
        "actions": {
            "open": open_actions,
            "carry_over": carry_over,
            "decisions": decisions,
            "closed_count": closed_count,
        },
        "meetings": meetings,
        "notes": notes,
        "warnings": warnings,
        "disclosure": DISCLOSURE,
    }
    markdown = render.render_markdown(doc)
    return {
        "markdown": markdown,
        "json": doc,
        "sources": source_entries,
        "counts": counts,
        "window": window,
    }


# ── sources inspection ──────────────────────────────────────────────────────


def inspect_sources(services: Any, *, inputs: object = None, inbox: object = None) -> dict[str, Any]:
    """List input files with the parser each one matched."""
    configured_max = _int_setting(services, "max_items", DEFAULT_MAX_ITEMS, 1, MAX_ITEMS_LIMIT)
    files, warnings = collect_input_files(services, inputs, inbox)
    default_dir = default_inbox(services)
    explicit = bool(
        (isinstance(inputs, (list, tuple)) and any(str(item).strip() for item in inputs))
        or (isinstance(inputs, str) and inputs.strip())
        or (isinstance(inbox, str) and inbox.strip())
    )
    entries: list[dict[str, Any]] = []
    for path in files:
        denial = _read_denial(services, path)
        if denial:
            entries.append(
                {
                    "file": path.name,
                    "path": str(path),
                    "size": None,
                    "detected": False,
                    "source": None,
                    "parser": None,
                    "kind": "unknown",
                    "title": path.stem,
                    "events": 0,
                    "actions": 0,
                    "notes": 0,
                    "warnings": [f"Read denied: {denial}"],
                    "error": "read_denied",
                }
            )
            warnings.append(f"{path.name}: read denied: {denial}")
            continue
        parsed = parsers.parse_file(path, max_items=configured_max)
        entries.append(
            {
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
                "warnings": list(parsed.get("warnings") or []),
                "error": parsed.get("error"),
            }
        )
    if not explicit:
        listing = [str(default_dir)]
        inbox_value: str | None = str(default_dir)
        exists = default_dir.is_dir()
    else:
        listing = [str(item) for item in inputs] if isinstance(inputs, (list, tuple)) else (
            [inputs] if isinstance(inputs, str) and inputs.strip() else []
        )
        if isinstance(inbox, str) and inbox.strip():
            listing.append(inbox)
            inbox_value = str(Path(os.path.expanduser(inbox)).resolve())
        else:
            inbox_value = None
        exists = bool(files)
    return {
        "inputs": listing,
        "inbox": inbox_value,
        "exists": exists,
        "files": entries,
        "count": len(entries),
        "detected": sum(1 for entry in entries if entry["detected"]),
        "warnings": warnings,
    }


# ── write ───────────────────────────────────────────────────────────────────


def normalize_digest_doc(value: object) -> dict[str, Any]:
    """Accept a digest document or a digest_build result and return the document."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise DigestError("digest is not valid JSON.", "invalid_input") from exc
    if not isinstance(value, Mapping):
        raise DigestError("digest must be the object returned by digest_build.", "invalid_input")
    if isinstance(value.get("json"), Mapping) and value["json"].get("schema") == DIGEST_SCHEMA:
        value = value["json"]
    if value.get("schema") != DIGEST_SCHEMA:
        raise DigestError(
            "digest must be the json document from digest_build (schema eva.comms-digest/1).",
            "invalid_input",
        )
    if not isinstance(value.get("counts"), Mapping) or not isinstance(value.get("sources"), list):
        raise DigestError("digest is missing counts/sources; pass the json returned by digest_build.", "invalid_input")
    return dict(value)


def write_digest(
    services: Any,
    *,
    digest: object = None,
    digest_json: object = None,
    inputs: object = None,
    inbox: object = None,
    since: object = None,
    until: object = None,
    max_items: int | None = None,
    title: str | None = None,
    fmt: str = "markdown",
    path: str | None = None,
    clock: object = None,
) -> dict[str, Any]:
    """Render the digest (given or freshly built) and write it to a policy-checked path."""
    format_name = str(fmt or "markdown").strip().lower()
    if format_name not in _FORMAT_EXTENSIONS:
        raise DigestError("format must be markdown, html or text.", "invalid_input")
    has_digest = digest is not None or digest_json is not None
    has_inputs = bool(
        (isinstance(inputs, (list, tuple)) and any(str(item).strip() for item in inputs))
        or (isinstance(inputs, str) and inputs.strip())
        or (isinstance(inbox, str) and inbox.strip())
    )
    if digest is not None and digest_json is not None:
        raise DigestError("Give either digest or digest_json, not both.", "invalid_input")
    if has_digest and has_inputs:
        raise DigestError("Give either digest or inputs/inbox, not both.", "invalid_input")

    now = _clock_now(clock)
    if has_digest:
        doc = normalize_digest_doc(digest if digest is not None else digest_json)
        if isinstance(title, str) and title.strip():
            doc["title"] = title.strip()
    else:
        built = build_digest(
            services,
            inputs=inputs,
            inbox=inbox,
            since=since,
            until=until,
            max_items=max_items,
            title=title,
            clock=clock,
        )
        doc = built["json"]

    if format_name == "markdown":
        content = render.render_markdown(doc)
    elif format_name == "html":
        content = render.render_html(doc)
    else:
        content = render.render_text(doc)
    markdown = content if format_name == "markdown" else render.render_markdown(doc)
    data = content.encode("utf-8")
    extension = _FORMAT_EXTENSIONS[format_name]

    external: Path | None = None
    if isinstance(path, str) and path.strip():
        target = Path(os.path.expanduser(path.strip()))
        try:
            target = target.resolve()
        except OSError:
            pass
        if target.exists() and target.is_dir():
            target = target / f"digest{extension}"
        elif not target.suffix:
            target = target.with_suffix(extension)
        denial = services.policy.check_write(str(target))
        if denial:
            raise DigestError(f"Write denied for {target}: {denial}", "write_denied")
        external = target

    root = store.digests_root(services)
    root.mkdir(parents=True, exist_ok=True)
    ident = store.allocate_id(root, now)
    saved_dir = root / ident
    saved_dir.mkdir(parents=True, exist_ok=False)

    if external is not None:
        try:
            external.parent.mkdir(parents=True, exist_ok=True)
            external.write_bytes(data)
        except OSError as exc:
            raise DigestError(
                f"Could not write {external}: {exc.strerror or type(exc).__name__}", "write_failed"
            ) from exc
        artifact = external
    else:
        artifact = saved_dir / f"digest{extension}"
        try:
            artifact.write_bytes(data)
        except OSError as exc:
            raise DigestError(
                f"Could not write {artifact}: {exc.strerror or type(exc).__name__}", "write_failed"
            ) from exc

    record = store.save_record(
        services,
        digest=doc,
        ident=ident,
        saved_dir=saved_dir,
        fmt=format_name,
        content=content,
        markdown=markdown,
        artifact_path=artifact,
        saved_at=now,
    )
    return {
        "written": True,
        "format": format_name,
        "path": str(artifact),
        "bytes": len(data),
        "title": doc.get("title") or "",
        "generated_at": doc.get("generated_at") or "",
        "id": ident,
        "saved": True,
        "saved_path": str(saved_dir / "saved.json"),
        "latest_path": str(root / "latest.json"),
        "saved_at": record.get("saved_at"),
        "events": int((doc.get("counts") or {}).get("events", 0)),
        "sources": len(doc.get("sources") or []),
    }


def latest_digest(services: Any) -> dict[str, Any]:
    """Return the newest saved digest record (``found: False`` when none exists)."""
    return store.load_latest(services)


__all__ = [
    "DIGEST_SCHEMA",
    "DISCLOSURE",
    "build_digest",
    "collect_input_files",
    "default_inbox",
    "inspect_sources",
    "latest_digest",
    "normalize_digest_doc",
    "resolve_window",
    "write_digest",
]