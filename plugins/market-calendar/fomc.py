"""Parse the Federal Reserve Board's FOMC meeting calendar page (stdlib only).

The page at ``https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm`` groups
meetings in ``<div class="panel panel-default">`` panels, one per year, each heading
``<h4><a id="...">YYYY FOMC Meetings</a></h4>``. Every meeting is a ``row fomc-meeting``
block with a month cell (``January`` or ``Apr/May``), a date cell (``27-28``, ``16-17*``,
``30-1``, ``22 (notation vote)``) and links for the statement, implementation note, press
conference, projection materials, and minutes (with a ``(Released Month DD, YYYY)`` note
once published). A trailing ``*`` marks a Summary of Economic Projections meeting.
"""

from __future__ import annotations

import html as _html
import re
from datetime import date, datetime
from urllib.parse import urljoin

FOMC_PAGE_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
BASE_URL = "https://www.federalreserve.gov/"

_MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

_PANEL_RE = re.compile(r'<div class="panel panel-default">', re.I)
_HEADING_RE = re.compile(
    r"<h4><a\b[^>]*>\s*(\d{4})\s+FOMC Meetings\s*</a></h4>", re.I
)
_ROW_RE = re.compile(
    r'<div[^>]*class="[^"]*\brow fomc-meeting\b[^"]*"[^>]*>', re.I
)
_MONTH_CELL_RE = re.compile(
    r'fomc-meeting__month[^>]*>\s*<strong>(.*?)</strong>', re.I | re.S
)
_DATE_CELL_RE = re.compile(r'fomc-meeting__date[^>]*>(.*?)</div>', re.I | re.S)
_LINK_RE = re.compile(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.I | re.S)
_RELEASED_RE = re.compile(
    r"Released\s+([A-Z][a-z]+\s+\d{1,2},\s+\d{4})", re.S
)
_P_RE = re.compile(r"<p[^>]*>(.*?)</p>", re.I | re.S)


class FomcParseError(ValueError):
    """The FOMC calendar page could not be parsed into meetings."""


def _strip_tags(text: str) -> str:
    plain = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", _html.unescape(plain)).strip()


def _month_number(token: str) -> int:
    cleaned = token.strip().lower().rstrip(".")
    if not cleaned:
        raise FomcParseError("empty month in FOMC calendar")
    for index, name in enumerate(_MONTH_NAMES, start=1):
        lowered = name.lower()
        if lowered == cleaned or (len(cleaned) >= 3 and lowered.startswith(cleaned)):
            return index
    raise FomcParseError(f"unknown month in FOMC calendar: {token!r}")


def parse_meeting_dates(
    year: int, month_text: str, date_text: str
) -> tuple[date, date, bool, str | None]:
    """Turn a panel year plus month/date cell text into ``(start, end, sep, note)``.

    Handles multi-day ranges (``27-28``), ranges that cross a month boundary
    (``Apr/May`` + ``30-1`` or ``Jan/Feb`` + ``31-1``), a trailing ``*`` marking a
    Summary of Economic Projections meeting, single dates (``22``) and a parenthesised
    qualifier such as ``22 (notation vote)``.
    """

    raw_date = _html.unescape(date_text or "").strip()
    sep = "*" in raw_date
    note: str | None = None
    paren = re.search(r"\(([^)]*)\)", raw_date)
    if paren:
        note = re.sub(r"\s+", " ", paren.group(1)).strip() or None
    cleaned = re.sub(r"\([^)]*\)", " ", raw_date).replace("*", " ").strip()
    numbers = [int(piece) for piece in re.findall(r"\d+", cleaned)]
    if not numbers:
        raise FomcParseError(f"FOMC date cell has no day: {date_text!r}")
    start_day = numbers[0]
    end_day = numbers[1] if len(numbers) > 1 else start_day

    month_tokens = [
        token
        for token in re.split(r"[/&]", _html.unescape(month_text or ""))
        if token.strip()
    ]
    if not month_tokens:
        raise FomcParseError(f"FOMC month cell is empty for {date_text!r}")
    start_month = _month_number(month_tokens[0])
    end_month = _month_number(month_tokens[1]) if len(month_tokens) > 1 else start_month

    try:
        start = date(year, start_month, start_day)
    except ValueError as exc:
        raise FomcParseError(
            f"invalid FOMC start date {year}-{start_month:02d}-{start_day:02d}"
        ) from exc

    if end_month == start_month and end_day >= start_day:
        end = date(year, start_month, end_day) if end_day != start_day else start
    else:
        if len(month_tokens) > 1:
            end_year = year + (1 if end_month < start_month else 0)
        elif end_day < start_day or end_month != start_month:
            end_month = start_month % 12 + 1
            end_year = year + (1 if end_month == 1 else 0)
        else:
            end_year = year
        try:
            end = date(end_year, end_month, end_day)
        except ValueError as exc:
            raise FomcParseError(
                f"invalid FOMC end date {end_year}-{end_month:02d}-{end_day:02d}"
            ) from exc

    if end < start:
        raise FomcParseError(
            f"FOMC end date {end.isoformat()} is before start date {start.isoformat()}"
        )
    return start, end, sep, note


def format_label(start: date, end: date) -> str:
    """Human label such as ``January 27-28, 2027`` or ``April 30 - May 1, 2024``."""

    if start == end:
        return f"{_MONTH_NAMES[start.month - 1]} {start.day}, {start.year}"
    if start.year == end.year and start.month == end.month:
        return (
            f"{_MONTH_NAMES[start.month - 1]} {start.day}-{end.day}, {start.year}"
        )
    if start.year == end.year:
        return (
            f"{_MONTH_NAMES[start.month - 1]} {start.day} - "
            f"{_MONTH_NAMES[end.month - 1]} {end.day}, {start.year}"
        )
    return (
        f"{_MONTH_NAMES[start.month - 1]} {start.day}, {start.year} - "
        f"{_MONTH_NAMES[end.month - 1]} {end.day}, {end.year}"
    )


def parse_fomc_calendars(
    html_text: str, *, base_url: str = BASE_URL
) -> list[dict]:
    """Parse every ``YYYY FOMC Meetings`` panel into normalised meeting dicts.

    Returns meetings sorted by start date. Raises :class:`FomcParseError` when a
    meeting row is present but its date cannot be understood, so a changed page
    format is reported instead of silently dropping meetings.
    """

    text = html_text or ""
    panels = _PANEL_RE.split(text)
    blocks = panels[1:] if len(panels) > 1 else [text]
    meetings: list[dict] = []
    seen: set[tuple[str, str]] = set()

    for panel in blocks:
        heading = _HEADING_RE.search(panel)
        if heading is None:
            continue
        year = int(heading.group(1))
        rows = _ROW_RE.split(panel)[1:]
        for row in rows:
            month_match = _MONTH_CELL_RE.search(row)
            date_match = _DATE_CELL_RE.search(row)
            if month_match is None or date_match is None:
                continue
            month_text = _strip_tags(month_match.group(1))
            date_text = _strip_tags(date_match.group(1))
            start, end, sep, date_note = parse_meeting_dates(
                year, month_text, date_text
            )
            key = (start.isoformat(), end.isoformat())
            if key in seen:
                continue
            seen.add(key)

            statement_url = None
            statement_pdf_url = None
            implementation_note_url = None
            press_conference_url = None
            projection_materials_url = None
            projection_materials_pdf_url = None
            longer_run_goals_url = None
            minutes_url = None
            minutes_pdf_url = None

            for raw_href, raw_label in _LINK_RE.findall(row):
                href = _html.unescape(raw_href).strip()
                label = _strip_tags(raw_label)
                if not href:
                    continue
                url = urljoin(base_url, href)
                lowered_href = href.lower()
                if "fomcminutes" in lowered_href:
                    if lowered_href.endswith(".pdf"):
                        minutes_pdf_url = url
                    else:
                        minutes_url = url
                elif "presconf" in lowered_href or "pressconf" in lowered_href:
                    press_conference_url = url
                elif "fomcprojtabl" in lowered_href:
                    if lowered_href.endswith(".pdf"):
                        projection_materials_pdf_url = url
                    else:
                        projection_materials_url = url
                elif "longer-run" in label.lower():
                    longer_run_goals_url = url
                elif re.search(r"/monetary\d{8}a\.htm", lowered_href):
                    statement_url = url
                elif re.search(r"/monetary\d{8}a1\.htm", lowered_href):
                    implementation_note_url = url
                elif re.search(r"/monetary\d{8}b\.htm", lowered_href):
                    longer_run_goals_url = url
                elif re.search(r"/monetary\d{8}a1\.pdf", lowered_href):
                    statement_pdf_url = url

            released_match = _RELEASED_RE.search(_strip_tags(row))
            minutes_released = None
            if released_match:
                try:
                    minutes_released = datetime.strptime(
                        released_match.group(1), "%B %d, %Y"
                    ).date().isoformat()
                except ValueError:
                    minutes_released = None

            notes: list[str] = []
            if date_note:
                notes.append(date_note)
            for paragraph in _P_RE.findall(row):
                cleaned = _strip_tags(paragraph)
                if cleaned:
                    notes.append(cleaned)
            unique_notes = list(dict.fromkeys(notes))

            meetings.append(
                {
                    "year": start.year,
                    "month": month_text,
                    "start_date": start.isoformat(),
                    "end_date": end.isoformat(),
                    "label": format_label(start, end),
                    "sep": sep,
                    "statement_url": statement_url,
                    "statement_pdf_url": statement_pdf_url,
                    "implementation_note_url": implementation_note_url,
                    "press_conference_url": press_conference_url,
                    "projection_materials_url": projection_materials_url,
                    "projection_materials_pdf_url": projection_materials_pdf_url,
                    "longer_run_goals_url": longer_run_goals_url,
                    "minutes_url": minutes_url,
                    "minutes_pdf_url": minutes_pdf_url,
                    "minutes_released": minutes_released,
                    "note": "; ".join(unique_notes) or None,
                }
            )

    if not meetings:
        raise FomcParseError(
            "no FOMC meetings found on the Federal Reserve calendar page "
            "(the page layout may have changed)"
        )
    meetings.sort(key=lambda item: (item["start_date"], item["end_date"]))
    return meetings
