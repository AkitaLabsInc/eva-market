"""Typed records and clock handling for Agenda.

This module is deliberately dependency-light: it knows how to read the
plugin settings off a services object, turn the loose ``when`` spellings
people actually type into aware datetimes, and represent one agenda entry
in memory.  Persistence lives in :mod:`ledger`, presentation in
:mod:`present`, and the actions themselves in :mod:`operations`.

The on-disk row shape (``id``/``text``/``owner``/``created``/``when``/
``context``/``history`` plus optional ``snooze_until``/``wake_id`` and, in
the archive, ``status``/``closed``/``note``) is kept stable on purpose: an
entry written by an older build must still read back here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

# Per-entry input ceilings (characters), enforced by the operations layer.
HEADLINE_LIMIT = 120
BACKGROUND_LIMIT = 300

# Spellings understood by :func:`parse_due`, named in its error message.
WHEN_HINT = (
    "use today, tomorrow, this week, next week, +2h, 14:30, "
    "2026-11-20 or 2026-11-20 14:30"
)

_OFFSET_RE = re.compile(r"^\+(\d+)([mhd])$")
_CLOCK_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_UNIT_KWARG = {"m": "minutes", "h": "hours", "d": "days"}


def _read_setting(services, key, fallback):
    """One settings lookup; blanks and missing values fall back."""
    try:
        value = services.settings.get(key, fallback)
    except Exception:
        return fallback
    return fallback if value in (None, "") else value


@dataclass(frozen=True, slots=True)
class AgendaSettings:
    """Resolved plugin settings for a single operation."""

    who: str = "the user"
    tz_name: str = ""
    zone_name: str = ""
    budget_tokens: int = 300
    reminder_mode: str = "wake"
    cron_target: str = "local"

    @classmethod
    def load(cls, services) -> "AgendaSettings":
        name = str(_read_setting(services, "timezone", "") or "").strip()
        try:
            budget = max(0, int(_read_setting(services, "max_tokens", 300)))
        except (TypeError, ValueError):
            budget = 300
        mode = str(_read_setting(services, "reminders", "wake")).strip().lower()
        return cls(
            who=str(_read_setting(services, "user_name", "the user")),
            tz_name=name,
            zone_name=name or _local_zone_name(),
            budget_tokens=budget,
            reminder_mode=mode if mode in ("wake", "cron", "off") else "wake",
            cron_target=str(_read_setting(services, "cron_deliver", "local")),
        )

    @property
    def zone(self) -> ZoneInfo:
        try:
            return ZoneInfo(self.zone_name)
        except Exception:
            return datetime.now().astimezone().tzinfo  # type: ignore[return-value]

    def now(self) -> datetime:
        return datetime.now(self.zone)


def _local_zone_name() -> str:
    local = datetime.now().astimezone().tzinfo
    return local.key if isinstance(local, ZoneInfo) else ""


def _at(day, clock: time, zone) -> datetime:
    return datetime.combine(day, clock, tzinfo=zone)


def parse_due(spelling, *, now: datetime, zone) -> datetime:
    """Resolve a ``when`` spelling to an aware datetime in ``zone``.

    Accepted: ``today``, ``tomorrow``, ``this week``, ``next week``,
    ``+30m``/``+2h``/``+3d``, a 24h clock time (today if still ahead, else
    tomorrow), ``YYYY-MM-DD`` (10:00 that day) and ``YYYY-MM-DD HH:MM``.
    Anything else raises ``ValueError`` with the accepted spellings named.
    """
    raw = (spelling or "").strip()
    word = raw.lower()

    if word == "today":
        return _at(now.date(), time(23, 59), zone)
    if word == "tomorrow":
        return _at(now.date() + timedelta(days=1), time(10, 0), zone)
    if word == "this week":
        return _at(now.date() + timedelta(days=6 - now.weekday()), time(18, 0), zone)
    if word == "next week":
        return _at(now.date() + timedelta(days=7 - now.weekday()), time(10, 0), zone)

    offset = _OFFSET_RE.match(raw)
    if offset:
        amount, unit = offset.groups()
        return now + timedelta(**{_UNIT_KWARG[unit]: int(amount)})

    clock = _CLOCK_RE.match(raw)
    if clock:
        hour, minute = (int(part) for part in clock.groups())
        if hour > 23 or minute > 59:
            raise ValueError(f"can't read time {raw!r}; {WHEN_HINT}")
        moment = _at(now.date(), time(hour, minute), zone)
        return moment if moment > now else moment + timedelta(days=1)

    for shape in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            parsed = datetime.strptime(raw, shape).replace(tzinfo=zone)
        except ValueError:
            continue
        return parsed.replace(hour=10) if shape == "%Y-%m-%d" else parsed

    raise ValueError(f"can't read time {raw!r}; {WHEN_HINT}")


@dataclass
class Entry:
    """One agenda entry, in memory and (via :meth:`to_row`) on disk."""

    entry_id: str
    headline: str
    owner: str
    created: str  # ISO minutes
    due: str  # ISO minutes
    background: str
    snoozed_until: str | None = None
    reminder_ref: str | None = None  # "cron:<job id>" while a reminder is live
    trail: list[list[str]] = field(default_factory=list)  # [when, action, detail]
    # Archive-only fields, set when the entry is closed:
    status: str | None = None
    closed_at: str | None = None
    outcome: str = ""

    # -- construction ---------------------------------------------------------

    @classmethod
    def fresh(cls, *, entry_id, headline, owner, when_iso, created_iso, background):
        entry = cls(
            entry_id=entry_id,
            headline=headline,
            owner=owner,
            created=created_iso,
            due=when_iso,
            background=background,
        )
        return entry

    @classmethod
    def from_row(cls, row: dict) -> "Entry":
        return cls(
            entry_id=row["id"],
            headline=row.get("text", ""),
            owner=row.get("owner", "me"),
            created=row.get("created", ""),
            due=row.get("when", ""),
            background=row.get("context", ""),
            snoozed_until=row.get("snooze_until") or None,
            reminder_ref=row.get("wake_id") or None,
            trail=[list(step) for step in row.get("history", [])],
            status=row.get("status"),
            closed_at=row.get("closed"),
            outcome=row.get("note", "") or "",
        )

    def to_row(self, *, closed: bool = False) -> dict:
        row = {
            "id": self.entry_id,
            "text": self.headline,
            "owner": self.owner,
            "created": self.created,
            "when": self.due,
            "context": self.background,
            "history": [list(step) for step in self.trail],
        }
        if self.snoozed_until:
            row["snooze_until"] = self.snoozed_until
        if self.reminder_ref:
            row["wake_id"] = self.reminder_ref
        if closed:
            row["status"] = self.status or ""
            row["closed"] = self.closed_at or ""
            row["note"] = self.outcome
        return row

    # -- behaviour ------------------------------------------------------------

    def stamp(self, action: str, detail: str, now: datetime) -> None:
        self.trail.append([now.isoformat(timespec="minutes"), action, detail])

    def due_dt(self) -> datetime | None:
        return datetime.fromisoformat(self.due) if self.due else None

    def is_snoozed(self, now: datetime) -> bool:
        return bool(
            self.snoozed_until
            and datetime.fromisoformat(self.snoozed_until) > now
        )

    def close(self, status: str, note: str | None, now: datetime) -> None:
        self.status = status
        self.closed_at = now.isoformat(timespec="minutes")
        self.outcome = note or ""
        self.stamp(status, self.outcome, now)


def minute_iso(moment: datetime) -> str:
    return moment.isoformat(timespec="minutes")
