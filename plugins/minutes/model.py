"""Canonical Minutes model: structured-field coercion, normalisation and build.

The agent supplies the reasoning (summary, decisions, action items); this module
only structures, validates, deduplicates and counts what it is given. Nothing
here calls a model or the network.
"""

from __future__ import annotations

import copy
import json
import re
import time
from collections.abc import Mapping
from datetime import date as _date
from typing import Any

from .errors import MinutesError
from .textparse import parse_discussion_text
from .yamlmini import YamlDslError, parse_yaml

__all__ = [
    "DISCLOSURE",
    "GENERATOR",
    "SCHEMA",
    "VERSION",
    "build_minutes",
    "coerce_structured",
    "load_minutes",
    "normalize_attendees",
    "normalize_minutes",
    "parse_document",
    "parse_spec",
]

SCHEMA = "eva.minutes/1"
VERSION = "0.1.0"
GENERATOR = f"Eva Minutes {VERSION}"
DISCLOSURE = (
    "Generated deterministically by Eva Minutes from content supplied by the user or "
    "agent. Minutes does not summarise, verify or interpret facts and is not legal advice."
)

_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")
_ANGLE_EMAIL_RE = re.compile(r"<([^<>@\s]+@[^<>@\s]+)>")
_RESERVED_WORDS = {
    "note", "notes", "action", "actions", "decision", "decisions", "summary",
    "agenda", "todo", "to do", "risk", "risks", "question", "questions", "next",
    "next steps", "http", "https", "www", "re", "fwd", "fw", "date", "time",
    "location", "subject", "from", "to", "cc", "bcc", "meeting", "minutes",
}

_PREFIXES = {"decisions": "D", "actions": "A", "risks": "R", "questions": "Q"}


# ── document parsing (JSON or the YAML subset) ───────────────────────────────


def parse_document(text: str, what: str = "input") -> Any:
    """Parse JSON first, then the supported YAML subset; raise MinutesError."""
    if not isinstance(text, str):
        raise MinutesError(f"{what} must be text.", "invalid_input")
    stripped = text.strip()
    if not stripped:
        raise MinutesError(f"{what} is empty.", "invalid_input")
    try:
        return json.loads(stripped)
    except json.JSONDecodeError as json_exc:
        try:
            return parse_yaml(stripped)
        except YamlDslError as yaml_exc:
            raise MinutesError(
                f"{what} is neither valid JSON ({json_exc.msg} at line {json_exc.lineno}) "
                f"nor supported YAML ({yaml_exc}).",
                "invalid_input",
            ) from yaml_exc


def coerce_structured(value: Any, field: str) -> Any:
    """Accept a JSON/YAML string, list, dict or None for a structured field."""
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        return parse_document(stripped, field)
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (int, float, bool)):
        return value
    raise MinutesError(f"{field} must be JSON/YAML text, a list or an object.", "invalid_input")


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return None


def _first_text(mapping: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        if key in mapping:
            text = _text(mapping.get(key))
            if text:
                return text
    return None


def _as_items(value: Any, field: str) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, Mapping):
        for key in (field, "items", "list", "entries"):
            inner = value.get(key)
            if isinstance(inner, list):
                return list(inner)
        return [dict(value)]
    if isinstance(value, str):
        return [value]
    raise MinutesError(f"{field} must be a list or mapping.", "invalid_input")


def _int_value(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        match = re.search(r"\d+", value)
        if match:
            return int(match.group(0))
    return None


def _auto_id(prefix: str, used: set[str]) -> str:
    number = 1
    while f"{prefix}{number}" in used:
        number += 1
    identifier = f"{prefix}{number}"
    used.add(identifier)
    return identifier


def _preferred_id(raw: Any, prefix: str, used: set[str]) -> str:
    preferred = _text(raw)
    if preferred and preferred not in used:
        used.add(preferred)
        return preferred
    return _auto_id(prefix, used)


# ── attendees ────────────────────────────────────────────────────────────────


def _attendee_from_string(raw: str) -> dict[str, Any] | None:
    text = raw.strip().lstrip("-*• ").strip()
    if not text:
        return None
    email = None
    angle = _ANGLE_EMAIL_RE.search(text)
    if angle:
        email = angle.group(1).strip()
        text = (text[: angle.start()] + text[angle.end() :]).strip()
    role = None
    paren = re.search(r"\(([^()]*)\)\s*$", text)
    if paren:
        inner = paren.group(1).strip()
        if "@" in inner and "." in inner and email is None:
            email = inner
        elif inner:
            role = inner
        text = text[: paren.start()].strip()
    text = text.strip(" ,;")
    if not text and email:
        text = email.split("@", 1)[0]
    if not text:
        return None
    if email is None and _EMAIL_RE.match(text):
        email = text
    return {
        "name": text,
        "email": email,
        "role": role,
        "present": True,
        "source": "listed",
        "turns": 0,
    }


def normalize_attendees(value: Any) -> list[dict[str, Any]]:
    """Normalise attendees from a string, list or mapping; de-duplicate by email/name."""
    if value is None:
        return []
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return []
        if stripped[0] in "[{-" and "\n" not in stripped or stripped.startswith(("[", "{", "- ")):
            try:
                parsed = parse_document(stripped, "attendees")
            except MinutesError:
                parsed = None
            if isinstance(parsed, (list, dict)):
                return normalize_attendees(parsed)
        parts = re.split(r"[\n,;]+", stripped)
        items: list[Any] = [part for part in parts if part.strip()]
    elif isinstance(value, Mapping):
        if isinstance(value.get("attendees"), list):
            return normalize_attendees(value["attendees"])
        if any(key in value for key in ("name", "email", "role")):
            items = [dict(value)]
        else:
            # Mapping of name -> email or name -> {email, role}
            items = []
            for name, detail in value.items():
                if isinstance(detail, Mapping):
                    entry = {"name": name, **dict(detail)}
                elif isinstance(detail, str):
                    entry = {"name": name, "email": detail}
                elif detail is None:
                    entry = {"name": name}
                else:
                    entry = {"name": name}
                items.append(entry)
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise MinutesError("attendees must be a list, object or text.", "invalid_input")

    result: list[dict[str, Any]] = []
    index: dict[str, dict[str, Any]] = {}
    for item in items:
        if isinstance(item, str):
            entry = _attendee_from_string(item)
        elif isinstance(item, Mapping):
            name = _first_text(item, "name", "display", "attendee", "person")
            email = _first_text(item, "email", "mail")
            role = _first_text(item, "role", "title", "position")
            if not name and email:
                name = email.split("@", 1)[0]
            if not name and email is None:
                # Try "Name <email>" inside a lone value key
                fallback = _first_text(item, "value")
                entry = _attendee_from_string(fallback) if fallback else None
            else:
                present = item.get("present", True)
                entry = {
                    "name": name or (email or ""),
                    "email": email,
                    "role": role,
                    "present": bool(present) if isinstance(present, bool) else True,
                    "source": _text(item.get("source")) or "listed",
                    "turns": _int_value(item.get("turns")) or 0,
                }
        else:
            entry = _attendee_from_string(str(item))
        if entry is None or not entry["name"]:
            continue
        keys = []
        if entry.get("email"):
            keys.append("email:" + entry["email"].lower())
        keys.append("name:" + entry["name"].strip().lower())
        existing = next((index[key] for key in keys if key in index), None)
        if existing is not None:
            for field in ("email", "role"):
                if not existing.get(field) and entry.get(field):
                    existing[field] = entry[field]
            existing["turns"] = max(int(existing.get("turns") or 0), int(entry.get("turns") or 0))
            if existing.get("source") != entry.get("source"):
                if {existing.get("source"), entry.get("source")} == {"listed", "transcript"}:
                    existing["source"] = "both"
            continue
        result.append(entry)
        for key in keys:
            index[key] = entry
    return result


# ── structured list fields ───────────────────────────────────────────────────


def normalize_agenda(value: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for raw in _as_items(coerce_structured(value, "agenda"), "agenda"):
        if isinstance(raw, Mapping):
            item = _first_text(raw, "item", "topic", "title", "agenda", "text", "name")
            entry = {
                "item": item,
                "presenter": _first_text(raw, "presenter", "owner", "speaker", "lead"),
                "duration_minutes": _int_value(
                    raw.get("duration_minutes", raw.get("duration", raw.get("minutes")))
                ),
            }
        else:
            entry = {"item": _text(raw), "presenter": None, "duration_minutes": None}
        if entry["item"]:
            items.append(entry)
    return items


def _looks_like_owner(text: str) -> bool:
    if not text or len(text) > 40 or text.lower().rstrip(".") in _RESERVED_WORDS:
        return False
    if any(ch in text for ch in "?!"):
        return False
    words = text.split()
    if not 1 <= len(words) <= 4:
        return False
    if len(words) == 1:
        return text[0].isalpha()
    particles = {"de", "van", "der", "von", "bin", "al", "da", "di", "la"}
    return all(word[0].isupper() or word.lower() in particles for word in words)


def _split_action_string(raw: str) -> tuple[str, str | None, str | None]:
    text = raw.strip()
    owner = None
    due = None
    if ":" in text:
        left, right = text.split(":", 1)
        if _looks_like_owner(left.strip()) and right.strip():
            owner = left.strip()
            text = right.strip()
    match = re.search(
        r"\s*[\(\[]?\s*\b(?:due|by)\s+(\d{4}-\d{2}-\d{2})\s*[\)\]]?\s*$",
        text,
        re.IGNORECASE,
    )
    if match:
        due = match.group(1)
        text = text[: match.start()].strip()
    return text or raw.strip(), owner, due


def normalize_decisions(value: Any) -> list[dict[str, Any]]:
    used: set[str] = set()
    entries: list[dict[str, Any]] = []
    for raw in _as_items(coerce_structured(value, "decisions"), "decisions"):
        if isinstance(raw, Mapping):
            text = _first_text(raw, "decision", "title", "text", "summary", "item", "description")
            entry = {
                "id": _preferred_id(raw.get("id"), "D", used),
                "decision": text,
                "rationale": _first_text(raw, "rationale", "reason", "context", "notes"),
                "owner": _first_text(raw, "owner", "decided_by", "by", "lead"),
            }
        else:
            entry = {
                "id": _auto_id("D", used),
                "decision": _text(raw),
                "rationale": None,
                "owner": None,
            }
        if entry["decision"]:
            entries.append(entry)
    return entries


def normalize_actions(value: Any) -> list[dict[str, Any]]:
    used: set[str] = set()
    entries: list[dict[str, Any]] = []
    for raw in _as_items(coerce_structured(value, "actions"), "actions"):
        if isinstance(raw, Mapping):
            text = _first_text(raw, "action", "task", "item", "text", "title", "description")
            owner = _first_text(raw, "owner", "assignee", "assigned_to", "who", "responsible")
            due = _first_text(raw, "due", "deadline", "due_date", "by", "date")
            status = _first_text(raw, "status") or "open"
            entry = {
                "id": _preferred_id(raw.get("id"), "A", used),
                "action": text,
                "owner": owner,
                "due": due,
                "status": status,
            }
        else:
            text, owner, due = _split_action_string(str(raw))
            entry = {
                "id": _auto_id("A", used),
                "action": _text(text),
                "owner": owner,
                "due": due,
                "status": "open",
            }
        if entry["action"]:
            entries.append(entry)
    return entries


def normalize_risks(value: Any) -> list[dict[str, Any]]:
    used: set[str] = set()
    entries: list[dict[str, Any]] = []
    for raw in _as_items(coerce_structured(value, "risks"), "risks"):
        if isinstance(raw, Mapping):
            text = _first_text(raw, "risk", "text", "description", "title", "item")
            entry = {
                "id": _preferred_id(raw.get("id"), "R", used),
                "risk": text,
                "impact": _first_text(raw, "impact", "severity"),
                "likelihood": _first_text(raw, "likelihood", "probability", "likely"),
                "mitigation": _first_text(raw, "mitigation", "response", "mitigation_plan", "plan"),
                "owner": _first_text(raw, "owner", "assignee", "lead"),
            }
        else:
            entry = {
                "id": _auto_id("R", used),
                "risk": _text(raw),
                "impact": None,
                "likelihood": None,
                "mitigation": None,
                "owner": None,
            }
        if entry["risk"]:
            entries.append(entry)
    return entries


def normalize_questions(value: Any) -> list[dict[str, Any]]:
    used: set[str] = set()
    entries: list[dict[str, Any]] = []
    for raw in _as_items(coerce_structured(value, "questions"), "questions"):
        if isinstance(raw, Mapping):
            text = _first_text(raw, "question", "text", "item", "title")
            entry = {
                "id": _preferred_id(raw.get("id"), "Q", used),
                "question": text,
                "owner": _first_text(raw, "owner", "asked_by", "by", "assignee"),
                "status": _first_text(raw, "status") or "open",
                "answer": _first_text(raw, "answer", "response", "resolution"),
            }
        else:
            entry = {
                "id": _auto_id("Q", used),
                "question": _text(raw),
                "owner": None,
                "status": "open",
                "answer": None,
            }
        if entry["question"]:
            entries.append(entry)
    return entries


def normalize_next_steps(value: Any) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for raw in _as_items(coerce_structured(value, "next_steps"), "next_steps"):
        if isinstance(raw, Mapping):
            entry = {
                "step": _first_text(raw, "step", "action", "text", "item", "title"),
                "owner": _first_text(raw, "owner", "assignee"),
                "due": _first_text(raw, "due", "deadline", "due_date"),
            }
        else:
            entry = {"step": _text(raw), "owner": None, "due": None}
        if entry["step"]:
            entries.append(entry)
    return entries


# ── event fields ─────────────────────────────────────────────────────────────


def _normalize_date(raw: Any) -> tuple[str | None, str | None]:
    text = _text(raw)
    if not text:
        return None, None
    match = re.match(r"^(\d{4}-\d{2}-\d{2})(?:[T ](\d{1,2}:\d{2}(?::\d{2})?))?$", text)
    if match is None:
        raise ValueError("date must be YYYY-MM-DD (optionally with HH:MM after T or a space)")
    try:
        _date.fromisoformat(match.group(1))
    except ValueError as exc:
        raise ValueError("date must be a real calendar date in YYYY-MM-DD form") from exc
    return match.group(1), match.group(2)


def _normalize_time(raw: Any, field: str = "time") -> str | None:
    text = _text(raw)
    if not text:
        return None
    match = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?\s*([AaPp][Mm])?", text)
    if match is None:
        raise ValueError(f"{field} must be HH:MM (24-hour) or H:MM AM/PM")
    hour = int(match.group(1))
    minute = int(match.group(2))
    ampm = match.group(3)
    if ampm:
        if not 1 <= hour <= 12 or minute > 59:
            raise ValueError(f"{field} must be a valid time")
        hour = hour % 12 + (12 if ampm.upper() == "PM" else 0)
    elif hour > 23 or minute > 59:
        raise ValueError(f"{field} must be a valid time")
    return f"{hour:02d}:{minute:02d}"


def _normalize_event(spec: Mapping[str, Any]) -> dict[str, Any]:
    nested = spec.get("event")
    event_src: Mapping[str, Any] = nested if isinstance(nested, Mapping) else {}

    def pick(key: str) -> Any:
        value = event_src.get(key)
        return value if value not in (None, "") else spec.get(key)

    date_value, embedded_time = _normalize_date(pick("date"))
    time_value = _normalize_time(pick("time"), "time") or (
        _normalize_time(embedded_time, "time") if embedded_time else None
    )
    end_time = _normalize_time(pick("end_time"), "end_time")
    timezone = _text(pick("timezone"))
    location = _text(pick("location"))
    service = _text(pick("service"))
    organizer = _text(pick("organizer"))
    parts: list[str] = []
    if date_value:
        parts.append(date_value)
    if time_value:
        parts.append(f"{time_value}–{end_time}" if end_time else time_value)
    if timezone:
        parts.append(timezone)
    when = " ".join(parts) if parts else None
    return {
        "date": date_value,
        "time": time_value,
        "end_time": end_time,
        "timezone": timezone,
        "location": location,
        "service": service,
        "organizer": organizer,
        "when": when,
    }


# ── build ────────────────────────────────────────────────────────────────────


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time()))


def build_minutes(spec: Any, *, now: str | None = None) -> dict[str, Any]:
    """Build the canonical minutes document from a meeting spec mapping."""
    if not isinstance(spec, Mapping):
        raise MinutesError("Meeting spec must be a JSON/YAML object with at least a title.", "invalid_input")
    draft = dict(spec)
    title = _text(draft.get("title"))
    if not title:
        raise MinutesError("title is required.", "invalid_input")

    event = _normalize_event(draft)
    attendees = normalize_attendees(draft.get("attendees"))

    # ── discussion ──
    sources = []
    if draft.get("transcript"):
        sources.append(("transcript", str(draft["transcript"])))
    elif draft.get("source_text"):
        sources.append(("transcript", str(draft["source_text"])))
    if draft.get("chat_log"):
        sources.append(("chat_log", str(draft["chat_log"])))
    if draft.get("notes"):
        sources.append(("notes", str(draft["notes"])))

    timeline: list[dict[str, Any]] = []
    notes_parts: list[str] = []
    kinds_present: list[str] = []
    characters = 0
    timestamps_found = 0
    for kind, text_value in sources:
        if not text_value.strip():
            continue
        kinds_present.append(kind)
        characters += len(text_value)
        parsed = parse_discussion_text(text_value, kind)
        for turn in parsed["turns"]:
            entry = {
                "index": len(timeline) + 1,
                "timestamp": turn.get("timestamp"),
                "seconds": turn.get("seconds"),
                "speaker": turn.get("speaker"),
                "text": turn.get("text") or "",
            }
            timeline.append(entry)
            if entry["timestamp"]:
                timestamps_found += 1
        if parsed.get("notes"):
            notes_parts.append(parsed["notes"])

    speaker_counts: dict[str, int] = {}
    speaker_names: dict[str, str] = {}
    for turn in timeline:
        speaker = turn.get("speaker")
        if speaker:
            key = speaker.strip().lower()
            speaker_counts[key] = speaker_counts.get(key, 0) + 1
            speaker_names.setdefault(key, speaker.strip())
    listed_names = {item["name"].strip().lower() for item in attendees}
    for attendee in attendees:
        key = attendee["name"].strip().lower()
        if key in speaker_counts:
            attendee["turns"] = speaker_counts[key]
            if attendee.get("source") != "both":
                attendee["source"] = "both" if attendee.get("source") == "listed" else attendee.get("source")
            attendee["present"] = True
    for key, count in speaker_counts.items():
        if key not in listed_names:
            attendees.append(
                {
                    "name": speaker_names[key],
                    "email": None,
                    "role": None,
                    "present": True,
                    "source": "transcript",
                    "turns": count,
                }
            )

    discussion_kind = (
        "none" if not kinds_present else kinds_present[0] if len(kinds_present) == 1 else "mixed"
    )
    discussion = {
        "kind": discussion_kind,
        "has_timestamps": timestamps_found > 0,
        "turn_count": len(timeline),
        "notes": "\n\n".join(notes_parts).strip() or None,
    }

    # ── structured sections ──
    agenda = normalize_agenda(draft.get("agenda"))
    decisions = normalize_decisions(draft.get("decisions"))
    actions = normalize_actions(draft.get("actions"))
    risks = normalize_risks(draft.get("risks"))
    questions = normalize_questions(draft.get("questions"))
    next_steps = normalize_next_steps(draft.get("next_steps"))
    if next_steps:
        next_steps_source = "provided"
    elif actions:
        next_steps = [
            {"step": item["action"], "owner": item["owner"], "due": item["due"]}
            for item in actions
            if item.get("status", "open").lower() not in {"done", "closed", "completed", "cancelled", "canceled"}
        ]
        next_steps_source = "derived_from_actions" if next_steps else "none"
    else:
        next_steps_source = "none"

    # ── summary ──
    summary_text = _text(draft.get("summary"))
    if summary_text:
        summary, summary_source = summary_text, "provided"
    else:
        bits = [
            f"{len(attendees)} attendee(s)",
            f"{len(decisions)} decision(s)",
            f"{len(actions)} action item(s)",
            f"{len(risks)} risk(s)",
            f"{len(questions)} open question(s)",
        ]
        summary = f"{title}: " + ", ".join(bits) + "."
        if timeline:
            summary += f" Based on {len(timeline)} speaker turn(s) in the {discussion_kind}."
        elif discussion["notes"]:
            summary += " Based on raw notes."
        else:
            summary += " No source text was supplied."
        summary_source = "derived"

    warnings: list[str] = []
    if summary_source == "derived":
        warnings.append(
            "Summary was derived from counts because no summary text was supplied; "
            "Minutes does not summarise content itself."
        )
    missing_owner = sum(1 for item in actions if not item.get("owner"))
    missing_due = sum(1 for item in actions if not item.get("due"))
    if missing_owner:
        warnings.append(f"{missing_owner} action item(s) have no owner.")
    if missing_due:
        warnings.append(f"{missing_due} action item(s) have no due date.")
    if not attendees and not timeline and not discussion["notes"]:
        warnings.append("No attendees were listed and no speakers were found in the source text.")
    if not sources and not any((agenda, decisions, actions, risks, questions, next_steps)):
        warnings.append(
            "No transcript, notes, agenda, decisions, actions, risks, questions or next steps were supplied."
        )

    minutes = {
        "schema": SCHEMA,
        "title": title,
        "event": event,
        "attendees": attendees,
        "summary": summary,
        "summary_source": summary_source,
        "agenda": agenda,
        "decisions": decisions,
        "actions": actions,
        "risks": risks,
        "questions": questions,
        "next_steps": next_steps,
        "next_steps_source": next_steps_source,
        "timeline": timeline,
        "discussion": discussion,
        "source": {
            "kinds": kinds_present,
            "speaker_turns": len(timeline),
            "timestamps_found": timestamps_found,
            "characters": characters,
        },
        "counts": {},
        "warnings": warnings,
        "generated_at": now or _now_iso(),
        "generator": GENERATOR,
        "disclosure": DISCLOSURE,
    }
    minutes["counts"] = _counts(minutes)
    return minutes


def _counts(minutes: Mapping[str, Any]) -> dict[str, int]:
    return {
        "attendees": len(minutes.get("attendees") or []),
        "agenda": len(minutes.get("agenda") or []),
        "decisions": len(minutes.get("decisions") or []),
        "actions": len(minutes.get("actions") or []),
        "risks": len(minutes.get("risks") or []),
        "questions": len(minutes.get("questions") or []),
        "next_steps": len(minutes.get("next_steps") or []),
        "timeline": len(minutes.get("timeline") or []),
    }


# ── loading / normalising an existing minutes object ─────────────────────────


def normalize_minutes(obj: Mapping[str, Any]) -> dict[str, Any]:
    """Fill missing canonical keys and normalise the list sections (idempotent)."""
    minutes = copy.deepcopy(dict(obj))
    if not minutes.get("schema"):
        minutes["schema"] = SCHEMA
    schedule = dict(minutes.get("event") or {}) if isinstance(minutes.get("event"), Mapping) else {}
    event = _normalize_event({**minutes, "event": schedule})
    # _normalize_event reads nested event values first with top-level fallback.
    minutes["event"] = event
    minutes["title"] = _text(minutes.get("title")) or "Untitled minutes"
    minutes["attendees"] = normalize_attendees(minutes.get("attendees"))
    minutes["summary"] = _text(minutes.get("summary")) or ""
    minutes.setdefault("summary_source", "provided" if minutes["summary"] else "derived")
    minutes["agenda"] = normalize_agenda(minutes.get("agenda"))
    minutes["decisions"] = normalize_decisions(minutes.get("decisions"))
    minutes["actions"] = normalize_actions(minutes.get("actions"))
    minutes["risks"] = normalize_risks(minutes.get("risks"))
    minutes["questions"] = normalize_questions(minutes.get("questions"))
    minutes["next_steps"] = normalize_next_steps(minutes.get("next_steps"))
    minutes.setdefault(
        "next_steps_source",
        "provided" if minutes["next_steps"] else "none",
    )
    timeline_raw = minutes.get("timeline")
    timeline: list[dict[str, Any]] = []
    if isinstance(timeline_raw, list):
        for number, turn in enumerate(timeline_raw, 1):
            if not isinstance(turn, Mapping):
                continue
            timeline.append(
                {
                    "index": _int_value(turn.get("index")) or number,
                    "timestamp": _text(turn.get("timestamp")),
                    "seconds": _int_value(turn.get("seconds")),
                    "speaker": _text(turn.get("speaker")),
                    "text": _text(turn.get("text")) or "",
                }
            )
    minutes["timeline"] = timeline
    discussion_raw = minutes.get("discussion")
    notes = None
    kind = "none"
    if isinstance(discussion_raw, Mapping):
        kind = _text(discussion_raw.get("kind")) or "none"
        notes = _text(discussion_raw.get("notes"))
    minutes["discussion"] = {
        "kind": kind,
        "has_timestamps": any(turn.get("timestamp") for turn in timeline),
        "turn_count": len(timeline),
        "notes": notes,
    }
    minutes.setdefault("source", {})
    minutes["counts"] = _counts(minutes)
    minutes.setdefault("warnings", [])
    minutes.setdefault("generated_at", _now_iso())
    minutes.setdefault("generator", GENERATOR)
    minutes.setdefault("disclosure", DISCLOSURE)
    return minutes


def parse_spec(value: Any) -> dict[str, Any]:
    """Parse a minutes JSON/YAML string or mapping into a plain dict."""
    if isinstance(value, str):
        parsed = parse_document(value, "minutes")
    elif isinstance(value, Mapping):
        parsed = dict(value)
    else:
        raise MinutesError("minutes must be a JSON/YAML string or an object.", "invalid_input")
    if not isinstance(parsed, Mapping):
        raise MinutesError("minutes must parse to a JSON/YAML object.", "invalid_input")
    return dict(parsed)


def load_minutes(value: Any) -> dict[str, Any]:
    """Resolve a canonical minutes object, a build result, or a raw meeting spec."""
    parsed = parse_spec(value)
    if isinstance(parsed.get("minutes"), Mapping):
        inner = parsed["minutes"]
        if isinstance(inner, Mapping) and (inner.get("schema") == SCHEMA or "counts" in inner):
            return normalize_minutes(inner)
    looks_canonical = parsed.get("schema") == SCHEMA or (
        "title" in parsed and "summary" in parsed and "counts" in parsed and "event" in parsed
    )
    if looks_canonical:
        return normalize_minutes(parsed)
    return build_minutes(parsed)
