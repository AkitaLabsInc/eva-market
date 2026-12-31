"""iCalendar (RFC 5545) and vCard (RFC 6350) helpers for the CalDAV plugin.

Standard library only: line unfolding, property parsing, date-time and TZID
resolution, recurrence expansion for the common RRULE shapes, ICS writing and
vCard reading.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Windows/Outlook TZID spellings that commonly appear in exported calendars.
_WINDOWS_TZIDS = {
    "Eastern Standard Time": "America/New_York",
    "US Eastern Standard Time": "America/Indiana/Indianapolis",
    "Central Standard Time": "America/Chicago",
    "Mountain Standard Time": "America/Denver",
    "US Mountain Standard Time": "America/Phoenix",
    "Pacific Standard Time": "America/Los_Angeles",
    "Alaskan Standard Time": "America/Anchorage",
    "Hawaiian Standard Time": "Pacific/Honolulu",
    "Atlantic Standard Time": "America/Halifax",
    "Newfoundland Standard Time": "America/St_Johns",
    "GMT Standard Time": "Europe/London",
    "W. Europe Standard Time": "Europe/Berlin",
    "Central Europe Standard Time": "Europe/Budapest",
    "Romance Standard Time": "Europe/Paris",
    "China Standard Time": "Asia/Shanghai",
    "Tokyo Standard Time": "Asia/Tokyo",
    "India Standard Time": "Asia/Kolkata",
    "AUS Eastern Standard Time": "Australia/Sydney",
    "UTC": "UTC",
    "Coordinated Universal Time": "UTC",
}

COMPONENT_KINDS = ("VEVENT", "VTODO")
_MAX_EXPANSION_STEPS = 5000


def resolve_tzid(raw: str | None) -> ZoneInfo | None:
    """Return a ZoneInfo for an iCalendar TZID value, or None when unknown."""
    if not raw:
        return None
    name = raw.strip().strip('"')
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        pass
    if name in _WINDOWS_TZIDS:
        try:
            return ZoneInfo(_WINDOWS_TZIDS[name])
        except ZoneInfoNotFoundError:
            return None
    # Some exporters prefix the zone id ("/mozilla.org/20050126_1/America/New_York").
    parts = [p for p in name.strip("/").split("/") if p]
    for i in range(len(parts)):
        candidate = "/".join(parts[i:])
        try:
            return ZoneInfo(candidate)
        except (ZoneInfoNotFoundError, ValueError):
            continue
    return None


def unfold_lines(text: str) -> list[str]:
    """Undo RFC 5545 line folding (CRLF followed by one space or tab)."""
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    return [line for line in lines if line.strip()]


def _split_line(line: str) -> tuple[str, dict[str, str], str]:
    """Split ``NAME;PARAM=value:CONTENT`` into (lowercase name, params, value)."""
    in_quotes = False
    colon = -1
    for i, ch in enumerate(line):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ":" and not in_quotes:
            colon = i
            break
    if colon < 0:
        return line.strip().lower(), {}, ""
    head, value = line[:colon], line[colon + 1 :]
    segments: list[str] = []
    current = ""
    in_quotes = False
    for ch in head:
        if ch == '"':
            in_quotes = not in_quotes
        if ch == ";" and not in_quotes:
            segments.append(current)
            current = ""
        else:
            current += ch
    segments.append(current)
    name = segments[0].strip().lower()
    params: dict[str, str] = {}
    for seg in segments[1:]:
        if "=" in seg:
            key, val = seg.split("=", 1)
            params[key.strip().lower()] = val.strip().strip('"')
    return name, params, value


def unescape_text(value: str) -> str:
    """Undo iCalendar TEXT escaping."""
    out: list[str] = []
    i = 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            if nxt in ("n", "N"):
                out.append("\n")
            elif nxt in (",", ";", "\\"):
                out.append(nxt)
            else:
                out.append(nxt)
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def escape_text(value: str) -> str:
    """Apply iCalendar TEXT escaping."""
    text = str(value).replace("\\", "\\\\")
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")
    return text.replace(";", "\\;").replace(",", "\\,")


def _parse_dt(value: str, params: dict[str, str], default_tz) -> tuple[datetime | None, bool]:
    """Parse a DATE / DATE-TIME value. Returns (datetime, all_day)."""
    raw = (value or "").strip()
    if not raw:
        return None, False
    is_date = params.get("value", "").upper() == "DATE" or (len(raw) == 8 and raw.isdigit())
    if is_date:
        try:
            day = datetime.strptime(raw[:8], "%Y%m%d").date()
        except ValueError:
            return None, False
        return datetime(day.year, day.month, day.day, tzinfo=default_tz), True
    utc = raw.endswith("Z") or raw.endswith("z")
    body = raw[:-1] if utc else raw
    parsed: datetime | None = None
    for fmt in ("%Y%m%dT%H%M%S", "%Y%m%dT%H%M"):
        try:
            parsed = datetime.strptime(body, fmt)
            break
        except ValueError:
            continue
    if parsed is None:
        return None, False
    if utc:
        return parsed.replace(tzinfo=timezone.utc), False
    tz = resolve_tzid(params.get("tzid")) or default_tz
    if tz is not None:
        parsed = parsed.replace(tzinfo=tz)
    return parsed, False


@dataclass
class ICalItem:
    kind: str
    uid: str = ""
    summary: str = ""
    start: datetime | None = None
    end: datetime | None = None
    due: datetime | None = None
    status: str = ""
    priority: int | None = None
    percent: int | None = None
    location: str = ""
    description: str = ""
    all_day: bool = False
    rrule: str = ""
    completed: datetime | None = None

    @property
    def recurring(self) -> bool:
        return bool(self.rrule)


def _build_item(kind: str, body: list[tuple[str, dict[str, str], str]], default_tz) -> ICalItem:
    first: dict[str, tuple[dict[str, str], str]] = {}
    for name, params, value in body:
        if name not in first:
            first[name] = (params, value)

    def text(name: str) -> str:
        entry = first.get(name)
        return unescape_text(entry[1]).strip() if entry else ""

    def number(name: str) -> int | None:
        entry = first.get(name)
        if not entry:
            return None
        try:
            return int(entry[1].strip())
        except ValueError:
            return None

    item = ICalItem(
        kind=kind,
        uid=text("uid"),
        summary=text("summary"),
        status=text("status").upper(),
        priority=number("priority"),
        percent=number("percent-complete"),
        location=text("location"),
        description=text("description"),
    )
    if "dtstart" in first:
        params, value = first["dtstart"]
        item.start, item.all_day = _parse_dt(value, params, default_tz)
    if "dtend" in first:
        params, value = first["dtend"]
        item.end, _ = _parse_dt(value, params, default_tz)
    if "due" in first:
        params, value = first["due"]
        item.due, _ = _parse_dt(value, params, default_tz)
    if "completed" in first:
        params, value = first["completed"]
        item.completed, _ = _parse_dt(value, params, default_tz)
    if "rrule" in first:
        item.rrule = first["rrule"][1].strip()
    if item.kind == "VTODO" and item.start is None and item.due is not None:
        # A to-do without DTSTART is due at its DUE; treat that as its date.
        item.start = item.due
    return item


def parse_calendar(text: str, default_tz=None) -> list[ICalItem]:
    """Parse every VEVENT and VTODO in an iCalendar document."""
    lines = unfold_lines(text)
    items: list[ICalItem] = []
    i = 0
    while i < len(lines):
        name, _params, value = _split_line(lines[i])
        if name == "begin" and value.strip().upper() in COMPONENT_KINDS:
            kind = value.strip().upper()
            depth = 1
            body: list[tuple[str, dict[str, str], str]] = []
            i += 1
            while i < len(lines):
                n, p, v = _split_line(lines[i])
                if n == "begin":
                    depth += 1
                elif n == "end":
                    depth -= 1
                    if depth == 0:
                        break
                elif depth == 1:
                    body.append((n, p, v))
                i += 1
            items.append(_build_item(kind, body, default_tz))
            i += 1
            continue
        i += 1
    return items


# ── recurrence ──────────────────────────────────────────────────────────────


def _parse_rrule(value: str) -> dict[str, str]:
    rule: dict[str, str] = {}
    for part in (value or "").split(";"):
        if "=" in part:
            key, val = part.split("=", 1)
            rule[key.strip().upper()] = val.strip().upper()
    return rule


def _until_dt(raw: str, tz) -> datetime | None:
    raw = raw.strip()
    if not raw:
        return None
    if len(raw) == 8 and raw.isdigit():
        try:
            day = datetime.strptime(raw, "%Y%m%d").date()
        except ValueError:
            return None
        return datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=tz)
    dt, _ = _parse_dt(raw, {}, tz)
    return dt


def _add_months(year: int, month: int, count: int) -> tuple[int, int]:
    total = year * 12 + (month - 1) + count
    return total // 12, total % 12 + 1


def _expand_rule(rule: dict[str, str], start: datetime, window_end: datetime, tz) -> list[datetime]:
    """Best-effort expansion of common RRULEs (DAILY/WEEKLY/MONTHLY/YEARLY).

    Handles INTERVAL, COUNT, UNTIL, BYDAY (weekly), BYMONTHDAY/BYMONTH (monthly/yearly).
    Unknown or complex rules fall back to the series start only.
    """
    freq = rule.get("FREQ", "")
    try:
        interval = max(1, int(rule.get("INTERVAL", "1")))
    except ValueError:
        interval = 1
    try:
        count = int(rule["COUNT"]) if "COUNT" in rule else None
    except ValueError:
        count = None
    until = _until_dt(rule.get("UNTIL", ""), tz) if "UNTIL" in rule else None
    byday = [d.strip()[-2:] for d in rule.get("BYDAY", "").split(",") if d.strip()]
    bymonthday = [int(v) for v in rule.get("BYMONTHDAY", "").split(",") if v.strip().lstrip("-").isdigit()]
    bymonth = [int(v) for v in rule.get("BYMONTH", "").split(",") if v.strip().isdigit()]

    starts: list[datetime] = []
    steps = 0

    def within_limits(candidate: datetime, produced: int) -> bool:
        if until is not None:
            try:
                if candidate > until:
                    return False
            except TypeError:
                pass
        if count is not None and produced >= count:
            return False
        return candidate <= window_end if window_end is not None else True

    tzinfo = start.tzinfo

    if freq == "DAILY":
        cur = start
        produced = 0
        while steps < _MAX_EXPANSION_STEPS:
            steps += 1
            if not within_limits(cur, produced):
                break
            starts.append(cur)
            produced += 1
            cur = cur + timedelta(days=interval)
    elif freq == "WEEKLY":
        day_cursor = start.date()
        time_of_day = start.timetz().replace(tzinfo=None)
        produced = 0
        start_monday = start.date() - timedelta(days=start.weekday())
        while steps < _MAX_EXPANSION_STEPS:
            steps += 1
            week_index = (day_cursor - start_monday).days // 7
            if byday:
                weekday_names = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
                if week_index % interval == 0 and weekday_names[day_cursor.weekday()] in [
                    d.lstrip("+-0123456789").upper() for d in byday
                ]:
                    cand = datetime.combine(day_cursor, time_of_day, tzinfo=tzinfo)
                    if not within_limits(cand, produced):
                        break
                    starts.append(cand)
                    produced += 1
            else:
                if day_cursor.weekday() == start.weekday() and ((day_cursor - start.date()).days // 7) % interval == 0:
                    cand = datetime.combine(day_cursor, time_of_day, tzinfo=tzinfo)
                    if not within_limits(cand, produced):
                        break
                    starts.append(cand)
                    produced += 1
            day_cursor += timedelta(days=1)
            if day_cursor > start.date() + timedelta(days=366 * 20):
                break
    elif freq == "MONTHLY":
        year, month = start.year, start.month
        produced = 0
        while steps < _MAX_EXPANSION_STEPS:
            steps += 1
            days = bymonthday or [start.day]
            month_ok = not bymonth or month in bymonth
            for day in days:
                actual_day = day if day > 0 else _days_in_month(year, month) + day + 1
                if actual_day < 1 or actual_day > _days_in_month(year, month):
                    continue
                cand = datetime(year, month, actual_day, start.hour, start.minute, start.second, tzinfo=tzinfo)
                if not month_ok or cand < start:
                    continue
                if not within_limits(cand, produced):
                    return starts
                starts.append(cand)
                produced += 1
            year, month = _add_months(year, month, interval)
            if datetime(year, month, 1) > window_end + timedelta(days=32) if window_end else False:
                break
    elif freq == "YEARLY":
        year = start.year
        produced = 0
        while steps < _MAX_EXPANSION_STEPS:
            steps += 1
            month = start.month
            day = start.day
            if bymonth:
                month = bymonth[0]
            if bymonthday:
                day = bymonthday[0]
            try:
                cand = datetime(year, month, day, start.hour, start.minute, start.second, tzinfo=tzinfo)
            except ValueError:
                cand = None
            if cand is not None and cand >= start:
                if not within_limits(cand, produced):
                    break
                starts.append(cand)
                produced += 1
            year += interval
            if window_end is not None and year > window_end.year + 1:
                break
    else:
        return [start]
    return starts


def _days_in_month(year: int, month: int) -> int:
    if month == 12:
        return 31
    return (date(year, month + 1, 1) - date(year, month, 1)).days


def occurrence_starts(
    item: ICalItem, window_start: datetime, window_end: datetime, tz
) -> list[datetime]:
    """Starts of this item's occurrences that overlap ``[window_start, window_end)``."""
    start = item.start
    if start is None:
        return []
    duration = timedelta(0)
    if item.end is not None and item.end > start:
        duration = item.end - start
    elif item.all_day:
        duration = timedelta(days=1)

    def overlaps(candidate: datetime) -> bool:
        try:
            return candidate < window_end and candidate + duration > window_start
        except TypeError:
            # Mixed naive/aware values: compare after aligning to tz.
            a = candidate.astimezone(tz) if candidate.tzinfo else candidate.replace(tzinfo=tz)
            b = window_start.astimezone(tz) if window_start.tzinfo else window_start.replace(tzinfo=tz)
            return a < window_end and a + duration > b

    if not item.rrule:
        return [start] if overlaps(start) else []

    rule = _parse_rrule(item.rrule)
    candidates = _expand_rule(rule, start, window_end, tz)
    return [c for c in candidates if overlaps(c)]


# ── writing ─────────────────────────────────────────────────────────────────


def fold_line(line: str, limit: int = 75) -> str:
    """Fold a content line at ``limit`` octets with CRLF + space continuation."""
    if len(line.encode("utf-8")) <= limit:
        return line
    pieces: list[str] = []
    current = ""
    limit_now = limit
    for ch in line:
        size = len(ch.encode("utf-8"))
        if len(current.encode("utf-8")) + size > limit_now:
            pieces.append(current)
            current = ch
            limit_now = limit - 1  # continuation line carries a leading space
        else:
            current += ch
    pieces.append(current)
    return "\r\n ".join(pieces)


def _utc_stamp(dt: datetime | None = None) -> str:
    moment = (dt or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return moment.strftime("%Y%m%dT%H%M%SZ")


def _ics_dt(prop: str, dt: datetime, *, all_day: bool = False, tzid: str = "") -> str:
    if all_day:
        return f"{prop};VALUE=DATE:{dt.strftime('%Y%m%d')}"
    if dt.tzinfo is None:
        return f"{prop}:{dt.strftime('%Y%m%dT%H%M%S')}"
    if tzid:
        try:
            local = dt.astimezone(ZoneInfo(tzid))
            return f"{prop};TZID={tzid}:{local.strftime('%Y%m%dT%H%M%S')}"
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return f"{prop}:{_utc_stamp(dt)}"


def _calendar_lines(body: list[str]) -> str:
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Akita Labs//Eva CalDAV Connector//EN",
        "CALSCALE:GREGORIAN",
        *body,
        "END:VCALENDAR",
    ]
    return "\r\n".join(fold_line(line) for line in lines) + "\r\n"


def format_event(
    *,
    uid: str,
    summary: str,
    start: datetime,
    end: datetime,
    all_day: bool = False,
    location: str = "",
    description: str = "",
    tzid: str = "",
) -> str:
    body = [
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{_utc_stamp()}",
        _ics_dt("DTSTART", start, all_day=all_day, tzid=tzid),
        _ics_dt("DTEND", end, all_day=all_day, tzid=tzid),
        f"SUMMARY:{escape_text(summary)}",
    ]
    if location:
        body.append(f"LOCATION:{escape_text(location)}")
    if description:
        body.append(f"DESCRIPTION:{escape_text(description)}")
    body.append("END:VEVENT")
    return _calendar_lines(body)


def format_todo(
    *,
    uid: str,
    summary: str,
    due: datetime | None = None,
    notes: str = "",
    priority: int | None = None,
    tzid: str = "",
) -> str:
    body = [
        "BEGIN:VTODO",
        f"UID:{uid}",
        f"DTSTAMP:{_utc_stamp()}",
        f"SUMMARY:{escape_text(summary)}",
        "STATUS:NEEDS-ACTION",
        "PERCENT-COMPLETE:0",
    ]
    if due is not None:
        body.append(_ics_dt("DUE", due, tzid=tzid))
    if priority is not None:
        body.append(f"PRIORITY:{max(1, min(9, int(priority)))}")
    if notes:
        body.append(f"DESCRIPTION:{escape_text(notes)}")
    body.append("END:VTODO")
    return _calendar_lines(body)


def set_component_properties(text: str, uid: str, props: dict[str, str]) -> str:
    """Return ``text`` with ``props`` replaced/added on the component with this UID."""
    lines = unfold_lines(text)
    wanted = {k.lower() for k in props}
    out: list[str] = []
    changed = False
    i = 0
    while i < len(lines):
        name, _params, value = _split_line(lines[i])
        if name == "begin" and value.strip().upper() in COMPONENT_KINDS:
            block: list[str] = []
            depth = 0
            start_idx = i
            while i < len(lines):
                n, _p, _v = _split_line(lines[i])
                block.append(lines[i])
                if n == "begin":
                    depth += 1
                elif n == "end":
                    depth -= 1
                    if depth == 0:
                        i += 1
                        break
                i += 1
            block_uid = ""
            for line in block:
                n, _p, v = _split_line(line)
                if n == "uid":
                    block_uid = v.strip()
                    break
            if block_uid != uid:
                out.extend(block)
                continue
            # Rewrite the matched block.
            depth = 0
            for line in block:
                n, _p, _v = _split_line(line)
                if n == "begin":
                    depth += 1
                    out.append(line)
                    continue
                if n == "end":
                    if depth == 1:
                        for key, val in props.items():
                            out.append(fold_line(f"{key.upper()}:{val}"))
                        changed = True
                    depth -= 1
                    out.append(line)
                    continue
                if depth == 1 and n in wanted:
                    continue
                out.append(line)
            continue
        out.append(lines[i])
        i += 1
    if not changed:
        raise ValueError(f"no VEVENT/VTODO with UID {uid!r} in this calendar object")
    return "\r\n".join(line for line in out if line.strip()) + "\r\n"


# ── vCard ───────────────────────────────────────────────────────────────────


def parse_vcards(text: str) -> list[dict]:
    """Parse vCards into plain dicts: name, emails, phones, org, title, note, uid."""
    cards: list[dict] = []
    current: dict | None = None
    for line in unfold_lines(text):
        name, params, value = _split_line(line)
        if name == "begin" and value.strip().upper() == "VCARD":
            current = {"fn": "", "n": "", "emails": [], "phones": [], "org": "", "title": "", "note": "", "uid": ""}
            continue
        if name == "end" and value.strip().upper() == "VCARD":
            if current is not None:
                cards.append(_finish_vcard(current))
            current = None
            continue
        if current is None:
            continue
        if name == "fn":
            current["fn"] = value.strip()
        elif name == "n":
            current["n"] = value.strip()
        elif name == "email":
            v = value.strip()
            if v:
                current["emails"].append(v)
        elif name == "tel":
            v = value.strip()
            if v:
                current["phones"].append(v)
        elif name == "org":
            parts = [unescape_text(p).strip() for p in value.split(";") if p.strip()]
            if parts:
                current["org"] = ", ".join(parts)
        elif name == "title":
            current["title"] = unescape_text(value).strip()
        elif name == "note":
            current["note"] = unescape_text(value).strip()
        elif name == "uid":
            current["uid"] = value.strip()
    return cards


def _finish_vcard(card: dict) -> dict:
    name = card.get("fn") or ""
    if not name and card.get("n"):
        last, first = (card["n"].split(";") + ["", ""])[:2]
        name = " ".join(part for part in (first.strip(), last.strip()) if part)
    return {
        "name": name,
        "emails": card.get("emails", []),
        "phones": card.get("phones", []),
        "org": card.get("org", ""),
        "title": card.get("title", ""),
        "note": card.get("note", ""),
        "uid": card.get("uid", ""),
    }


def looks_like_text_replacement(text: str) -> bool:
    return bool(re.search(r"\S", text or ""))
