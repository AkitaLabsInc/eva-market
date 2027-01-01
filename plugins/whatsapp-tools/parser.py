"""WhatsApp "Export chat" .txt parser (Android and iOS layouts).

WhatsApp's export has no official specification and follows the phone's regional
settings. The parser recognises the two header families and the markers people
actually receive in English-language exports:

* Android: ``12/31/26, 9:15 PM - Alice: text`` (dash before the author, usually no
  seconds; also ``14/03/2026 09:41 -``, ``14/03/2026 à 09:41 -``, ``14.03.26, 21:15 -``).
* iOS: ``[12/31/26, 9:15:30 PM] Alice: text`` (bracketed timestamp, seconds).

It handles 12-hour (AM/PM, a.m./p.m., vorm./nachm.) and 24-hour clocks, ``/``,
``.`` and ``-`` date separators, year-first ISO dates, two- or four-digit years,
system notices, media placeholders (``<Media omitted>``, ``image omitted``,
``<attached: …>``, ``… (file attached)``), deleted and edited notes, multiline
messages and the invisible bidi marks iOS puts before system lines and
attachment tags.

Exit timestamps are local wall-clock times without a zone; they are interpreted
in the configured timezone and emitted as ISO 8601 with that offset plus a Unix
``ts``. Numeric date order is decided for the whole file (any day above 12 proves
it); with no evidence it defaults to month/day and the result carries a warning.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .errors import WhatsAppError

__all__ = [
    "DATE_ORDERS",
    "FORMATS",
    "apply_limit",
    "parse_export_text",
    "summarize_messages",
]

DATE_ORDERS = ("auto", "mdy", "dmy")
FORMATS = ("auto", "android", "ios")

_MESSAGE_TYPES = ("text", "media", "system", "deleted")

# iOS writes U+200E around system lines and attachment tags; some exports carry a
# BOM per line. Strip these before matching (and from text so consumers see clean
# strings). ZWNJ/ZWJ are left alone so Arabic/Indic text keeps its joining forms.
_INVISIBLE_RE = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_SPACE_RE = re.compile(r"[\u00a0\u202f\u2007\u2009]")

_DATE = r"(?P<d1>\d{1,4})[./-](?P<d2>\d{1,2})[./-](?P<d3>\d{2,4})"
_FILLER = r"(?:\s*,\s*|\s+(?:à|às|a\s+las|a\s+les|um|at)\s+|\s+)"
_TIME = (
    r"(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::(?P<second>\d{2}))?"
    r"(?:\s*(?P<ampm>[AaPp]\.?\s*[Mm]\.?|vorm\.?|nachm\.?))?"
)
_STAMP = _DATE + _FILLER + _TIME

_IOS_HEADER_RE = re.compile(rf"^\[(?P<stamp>{_STAMP})\]\s?(?P<rest>.*)$", re.IGNORECASE)
_ANDROID_HEADER_RE = re.compile(
    rf"^(?P<stamp>{_STAMP})\s+[-\u2013\u2014]\s+(?P<rest>.*)$", re.IGNORECASE
)

_SENDER_RE = re.compile(r"^(?P<sender>[^:\n]{1,80}?):[ \t]?(?P<text>.*)$", re.DOTALL)
_DELETED_RE = re.compile(r"^(?:this message was deleted|you deleted this message)\.?$", re.IGNORECASE)
_EDITED_TAG_RE = re.compile(r"\s*<\s*This message was edited\.?\s*>\s*$", re.IGNORECASE)
_EDITED_PAREN_RE = re.compile(r"\s+\(edited\)\s*$", re.IGNORECASE)

_OMITTED_RE = re.compile(
    r"^<?\s*(?P<kind>media|image|photo|video|audio|voice note|voice message|sticker|"
    r"document|gif|contact card|contact|location)\s+omitted\s*>?\.?$",
    re.IGNORECASE,
)
_BRACKET_MEDIA_RE = re.compile(
    r"^\[\s*(?P<kind>media|image|photo|video|audio|sticker|document|gif|contact card|contact|location)\s*\]$",
    re.IGNORECASE,
)
_ATTACHED_TAG_RE = re.compile(r"<attached:\s*(?P<name>[^<>]+?)\s*>", re.IGNORECASE)
_FILE_ATTACHED_RE = re.compile(r"\(file attached\)\s*$", re.IGNORECASE)

_SYSTEM_SENDER_HINTS = (
    "changed the subject", "changed this group", "changed their phone", "changed their name",
    "created group", "added ", "removed ", "joined ", "left", "deleted this message",
    "deleted the message", "pinned a message", "security code", "messages and calls",
    "you were", "you added", "you joined", "you left", "you changed", "you created",
    "you blocked", "you unblocked", "disappearing messages",
)

_MEDIA_KIND_ALIASES = {
    "photo": "image",
    "img": "image",
    "picture": "image",
    "voice note": "audio",
    "voice message": "audio",
    "contact card": "contact",
    "contact": "contact",
    "location": "location",
}
_EXTENSION_KINDS = {
    "jpg": "image", "jpeg": "image", "png": "image", "webp": "image", "heic": "image",
    "heif": "image", "bmp": "image",
    "mp4": "video", "3gp": "video", "mov": "video", "mkv": "video", "webm": "video", "avi": "video",
    "opus": "audio", "ogg": "audio", "mp3": "audio", "m4a": "audio", "aac": "audio",
    "amr": "audio", "wav": "audio",
    "pdf": "document", "doc": "document", "docx": "document", "xls": "document",
    "xlsx": "document", "ppt": "document", "pptx": "document", "txt": "document",
    "csv": "document", "zip": "document",
    "gif": "gif",
    "vcf": "contact",
}


def _clean_line(value: str) -> str:
    """Remove bidi marks and normalise the unicode spaces WhatsApp puts in headers."""
    return _SPACE_RE.sub(" ", _INVISIBLE_RE.sub("", value))


def _clean_text(value: str) -> str:
    return _clean_line(value).strip()


def _parse_moment(match: re.Match[str], order: str, tz: ZoneInfo) -> datetime | None:
    d1s, d2s, d3s = match.group("d1"), match.group("d2"), match.group("d3")
    if len(d1s) == 4:  # year-first: YYYY-MM-DD / YYYY.MM.DD
        year, month, day = int(d1s), int(d2s), int(d3s)
    else:
        if len(d1s) > 2 or len(d3s) == 3:
            return None
        year = int(d3s) + (2000 if len(d3s) == 2 else 0)
        if order == "dmy":
            day, month = int(d1s), int(d2s)
        else:
            month, day = int(d1s), int(d2s)
    hour = int(match.group("hour"))
    minute = int(match.group("minute"))
    second = int(match.group("second") or 0)
    ampm = match.group("ampm")
    if ampm:
        token = re.sub(r"[.\s]", "", ampm).lower()
        if token == "vorm":
            token = "am"
        elif token == "nachm":
            token = "pm"
        if token not in ("am", "pm") or not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if token == "pm" else 0)
    elif not 0 <= hour <= 23:
        return None
    if not (0 <= minute <= 59 and 0 <= second <= 59):
        return None
    try:
        return datetime(year, month, day, hour, minute, second, tzinfo=tz)
    except (ValueError, OverflowError):
        return None


def _resolve_date_order(candidates: list[tuple[int, re.Match[str]]], requested: str) -> tuple[str, list[str]]:
    if requested in ("mdy", "dmy"):
        return requested, []
    day_first = month_first = ambiguous = False
    for _line, match in candidates:
        d1s = match.group("d1")
        if len(d1s) == 4:
            continue
        d1, d2 = int(d1s), int(match.group("d2"))
        if d1 > 12 and d2 <= 12:
            day_first = True
        elif d2 > 12 and d1 <= 12:
            month_first = True
        elif d1 <= 12 and d2 <= 12:
            ambiguous = True
    if day_first and not month_first:
        return "dmy", []
    if month_first and not day_first:
        return "mdy", []
    if day_first and month_first:
        return "mdy", [
            "Conflicting date order evidence in the export; reading dates as month/day."
        ]
    warnings: list[str] = []
    if ambiguous:
        warnings.append(
            "All numeric dates are ambiguous; reading them as month/day. "
            "Set date_order to dmy for day-first exports."
        )
    return "mdy", warnings


def _canonical_kind(kind: str) -> str:
    key = " ".join(str(kind or "").lower().split())
    return _MEDIA_KIND_ALIASES.get(key, key or "media")


def _kind_for_name(name: str) -> str:
    base = str(name or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    if not base:
        return "media"
    if "photo-" in base or base.startswith(("img-", "img_")):
        return "image"
    if "vid-" in base or base.startswith(("vid-", "vid_", "video-")):
        return "video"
    if "ptt-" in base or "audio-" in base or base.startswith(("aud-", "aud_")):
        return "audio"
    if "sticker-" in base or base.startswith("sticker"):
        return "sticker"
    ext = base.rsplit(".", 1)[-1] if "." in base else ""
    return _EXTENSION_KINDS.get(ext, "media")


def _split_file_attached(text: str) -> tuple[str, str] | None:
    match = _FILE_ATTACHED_RE.search(text)
    if match is None:
        return None
    head = text[: match.start()].rstrip()
    token = re.search(r"(?P<name>[^\s]+)\s*$", head)
    if token and "." in token.group("name"):
        return token.group("name"), head[: token.start()].rstrip()
    return "", head


def detect_media(body: str) -> dict[str, Any] | None:
    """Return media details when ``body`` is a WhatsApp media placeholder/attachment."""
    text = body.strip()
    if not text:
        return None
    names = [name.strip() for name in _ATTACHED_TAG_RE.findall(text) if name.strip()]
    if names:
        caption = _ATTACHED_TAG_RE.sub("", text).strip()
        return {"kind": _kind_for_name(names[0]), "caption": caption, "attachments": names}
    attached = _split_file_attached(text)
    if attached is not None:
        name, caption = attached
        return {
            "kind": _kind_for_name(name) if name else "media",
            "caption": caption,
            "attachments": [name] if name else [],
        }
    match = _OMITTED_RE.match(text)
    if match:
        return {"kind": _canonical_kind(match.group("kind")), "caption": "", "attachments": []}
    match = _BRACKET_MEDIA_RE.match(text)
    if match:
        return {"kind": _canonical_kind(match.group("kind")), "caption": "", "attachments": []}
    # A caption on the first lines followed by an "image omitted" placeholder line.
    lines = text.split("\n")
    if len(lines) > 1:
        match = _OMITTED_RE.match(lines[-1].strip())
        if match:
            caption = "\n".join(lines[:-1]).strip()
            if caption:
                return {
                    "kind": _canonical_kind(match.group("kind")),
                    "caption": caption,
                    "attachments": [],
                }
    return None


def _strip_edited(text: str) -> tuple[str, bool]:
    match = _EDITED_TAG_RE.search(text)
    if match:
        return text[: match.start()].rstrip(), True
    match = _EDITED_PAREN_RE.search(text)
    if match:
        rest = text[: match.start()].rstrip()
        if rest:
            return rest, True
    return text, False


def _looks_like_system_sender(sender: str) -> bool:
    lowered = sender.lower()
    return any(hint in lowered for hint in _SYSTEM_SENDER_HINTS)


def _build_message(moment: datetime, raw_body: str) -> dict[str, Any]:
    body = _clean_text(raw_body)
    sender: str | None = None
    text = body
    kind = "text"
    media: str | None = None
    attachments: list[str] = []
    edited = False

    split = _SENDER_RE.match(body)
    if split is None or _looks_like_system_sender(split.group("sender").strip()):
        kind = "system"
        text = body
    else:
        sender = split.group("sender").strip()
        text = split.group("text").strip()
        text, edited = _strip_edited(text)
        if _DELETED_RE.match(text):
            kind = "deleted"
            text = ""
        else:
            found = detect_media(text)
            if found is not None:
                kind = "media"
                media = found["kind"]
                attachments = found["attachments"]
                text = found["caption"]

    return {
        "index": 0,  # filled in after ordering
        "ts": int(moment.timestamp()),
        "iso": moment.isoformat(),
        "date": moment.strftime("%Y-%m-%d"),
        "time": moment.strftime("%H:%M"),
        "sender": sender,
        "text": text,
        "type": kind,
        "media": media,
        "attachments": attachments,
        "edited": bool(edited),
    }


def summarize_messages(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts, participants and date range for a message list."""
    counts: dict[str, int] = {
        "total": len(messages), "text": 0, "media": 0, "system": 0, "deleted": 0, "edited": 0,
    }
    participant_counts: dict[str, int] = {}
    for message in messages:
        kind = message.get("type") or "text"
        if kind in _MESSAGE_TYPES:
            counts[kind] += 1
        if message.get("edited"):
            counts["edited"] += 1
        sender = message.get("sender")
        if sender and kind != "system":
            participant_counts[sender] = participant_counts.get(sender, 0) + 1
    participants = sorted(participant_counts, key=lambda name: (-participant_counts[name], name.casefold()))
    first = min(messages, key=lambda m: (m["ts"], m["index"])) if messages else None
    last = max(messages, key=lambda m: (m["ts"], m["index"])) if messages else None
    return {
        "counts": counts,
        "participants": participants,
        "participant_counts": {name: participant_counts[name] for name in participants},
        "date_range": {
            "first": first["iso"] if first else None,
            "last": last["iso"] if last else None,
            "first_date": first["date"] if first else None,
            "last_date": last["date"] if last else None,
        },
    }


def apply_limit(parsed: dict[str, Any], max_messages: int | None) -> dict[str, Any]:
    """Cap a parsed result at the first ``max_messages`` messages, preserving totals."""
    if max_messages is None:
        return parsed
    if max_messages < 1:
        raise WhatsAppError("max_messages must be at least 1.", "invalid_arguments")
    messages = parsed.get("messages") or []
    if len(messages) <= max_messages:
        return parsed
    kept = messages[:max_messages]
    summary = summarize_messages(kept)
    out = dict(parsed)
    out["messages"] = kept
    out["message_count"] = len(kept)
    out["truncated"] = True
    out["counts"] = summary["counts"]
    out["participants"] = summary["participants"]
    out["participant_counts"] = summary["participant_counts"]
    out["date_range"] = summary["date_range"]
    out["warnings"] = list(parsed.get("warnings") or []) + [
        f"Truncated to the first {max_messages} of {parsed.get('total_messages', len(messages))} messages (max_messages limit)."
    ]
    return out


def parse_export_text(
    text: str,
    *,
    timezone_name: str = "UTC",
    date_order: str = "auto",
    format: str = "auto",
    max_messages: int | None = None,
) -> dict[str, Any]:
    """Parse a WhatsApp export file's text into structured messages.

    Raises :class:`WhatsAppError` with reason ``empty_file``, ``unparseable``,
    ``invalid_timezone`` or ``invalid_arguments``.
    """
    if not isinstance(text, str):
        raise WhatsAppError("Export text must be a string.", "invalid_arguments")
    if date_order not in DATE_ORDERS:
        raise WhatsAppError("date_order must be one of auto, mdy or dmy.", "invalid_arguments")
    if format not in FORMATS:
        raise WhatsAppError("format must be one of auto, android or ios.", "invalid_arguments")
    if max_messages is not None and max_messages < 1:
        raise WhatsAppError("max_messages must be at least 1.", "invalid_arguments")
    zone_name = str(timezone_name or "UTC").strip() or "UTC"
    try:
        tz = ZoneInfo(zone_name)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise WhatsAppError(f"Unknown timezone: {zone_name}. Use an IANA name such as UTC or Europe/Berlin.", "invalid_timezone") from exc

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if normalized.startswith("\ufeff"):
        normalized = normalized[1:]
    if not normalized.strip():
        raise WhatsAppError("The export file is empty.", "empty_file")
    lines = normalized.split("\n")

    warnings: list[str] = []
    ios_candidates: list[tuple[int, re.Match[str], str]] = []
    android_candidates: list[tuple[int, re.Match[str], str]] = []
    for line_number, raw in enumerate(lines):
        clean = _clean_line(raw)
        match = _IOS_HEADER_RE.match(clean)
        if match is not None:
            ios_candidates.append((line_number, match, match.group("rest")))
            continue
        match = _ANDROID_HEADER_RE.match(clean)
        if match is not None:
            android_candidates.append((line_number, match, match.group("rest")))

    if format == "ios":
        chosen, detected = ios_candidates, "ios"
    elif format == "android":
        chosen, detected = android_candidates, "android"
    elif not ios_candidates and not android_candidates:
        raise WhatsAppError(
            "No WhatsApp message headers were recognised (expected Android 'date, time - Name: text' "
            "or iOS '[date, time] Name: text' lines).",
            "unparseable",
        )
    elif ios_candidates and (not android_candidates or len(ios_candidates) >= len(android_candidates)):
        chosen, detected = ios_candidates, "ios"
        if android_candidates:
            warnings.append("Both bracket (iOS) and dash (Android) headers were found; parsed using the iOS layout.")
    else:
        chosen, detected = android_candidates, "android"
        if ios_candidates:
            warnings.append("Both bracket (iOS) and dash (Android) headers were found; parsed using the Android layout.")

    if not chosen:
        raise WhatsAppError(
            f"No {detected} message headers were recognised in the export.", "unparseable"
        )

    order, order_warnings = _resolve_date_order([(ln, m) for ln, m, _rest in chosen], date_order)
    warnings.extend(order_warnings)

    headers: dict[int, dict[str, Any]] = {}
    invalid_lines: list[int] = []
    for line_number, match, rest in chosen:
        moment = _parse_moment(match, order, tz)
        if moment is None:
            invalid_lines.append(line_number + 1)
            continue
        headers[line_number] = {"moment": moment, "rest": rest}
    if invalid_lines:
        warnings.append(
            f"{len(invalid_lines)} timestamped line(s) had an invalid date or time and were treated as "
            f"message text (first at line {invalid_lines[0]})."
        )
    if not headers:
        raise WhatsAppError("No valid timestamps were found in the export.", "unparseable")

    messages: list[dict[str, Any]] = []
    preamble_lines: list[str] = []
    current: dict[str, Any] | None = None
    for line_number, raw in enumerate(lines):
        header = headers.get(line_number)
        if header is not None:
            if current is not None:
                messages.append(_build_message(current["moment"], "\n".join([current["first"], *current["more"]])))
            current = {"moment": header["moment"], "first": header["rest"], "more": []}
        elif current is None:
            preamble_lines.append(_clean_line(raw).rstrip())
        else:
            current["more"].append(_clean_line(raw).rstrip())
    if current is not None:
        messages.append(_build_message(current["moment"], "\n".join([current["first"], *current["more"]])))

    for number, message in enumerate(messages, 1):
        message["index"] = number

    preamble = "\n".join(preamble_lines).strip()
    if preamble:
        skipped = sum(1 for line in preamble_lines if line.strip())
        warnings.append(f"Skipped {skipped} line(s) before the first timestamped message.")

    parsed: dict[str, Any] = {
        "format": detected,
        "date_order": order,
        "timezone": zone_name,
        "message_count": len(messages),
        "total_messages": len(messages),
        "truncated": False,
        **summarize_messages(messages),
        "messages": messages,
        "preamble": preamble or None,
        "warnings": warnings,
    }
    return apply_limit(parsed, max_messages)