"""Time-of-day access schedules with IANA time zones.

A schedule is a set of weekly windows (day-of-week + HH:MM start/end) evaluated in the
schedule's own time zone, falling back to the site's zone, which itself defaults to UTC.
A window whose end is earlier than its start crosses midnight into the following day.
Holiday dates close the schedule for that whole local day.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .util import OfficeError

DAY_NAMES = {
    "mon": 0, "monday": 0,
    "tue": 1, "tues": 1, "tuesday": 1,
    "wed": 2, "weds": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
    "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}


def parse_days(value: object) -> list[int]:
    """Normalise days to weekday ints (Monday=0). Accepts names, ints and 'mon-fri' ranges."""
    items: list[object]
    if isinstance(value, str):
        items = [part.strip() for part in value.split(",") if part.strip()]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise OfficeError(f"days must be a list of weekday names or numbers, got {value!r}", "invalid_config")
    result: list[int] = []
    for item in items:
        if isinstance(item, bool):
            raise OfficeError(f"Invalid weekday {item!r}", "invalid_config")
        if isinstance(item, int):
            day = item - 1 if item == 7 else item  # accept 0-6 (Mon=0) and 1-7 (Sun=7 = 0)
            if not 0 <= day <= 6:
                raise OfficeError(f"Weekday number out of range: {item}", "invalid_config")
            if day not in result:
                result.append(day)
            continue
        text = str(item).strip().lower()
        if "-" in text:
            start_text, _, end_text = text.partition("-")
            start_day = _day(start_text)
            end_day = _day(end_text)
            cursor = start_day
            for _ in range(7):
                if cursor not in result:
                    result.append(cursor)
                if cursor == end_day:
                    break
                cursor = (cursor + 1) % 7
            continue
        day = _day(text)
        if day not in result:
            result.append(day)
    if not result:
        raise OfficeError("A schedule window needs at least one weekday.", "invalid_config")
    return sorted(result)


def _day(text: str) -> int:
    token = text.strip().lower()
    if token in DAY_NAMES:
        return DAY_NAMES[token]
    if token.isdigit():
        return parse_days([int(token)])[0]
    raise OfficeError(f"Unknown weekday {text!r} (use mon,tue,wed,thu,fri,sat,sun).", "invalid_config")


def parse_clock(value: object, *, field: str = "time") -> int:
    """Parse HH:MM (24h) to minutes since midnight; '24:00' is allowed as an end."""
    text = str(value).strip()
    parts = text.split(":")
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        raise OfficeError(f"{field} must be HH:MM (24h clock), got {value!r}", "invalid_config")
    hours, minutes = int(parts[0]), int(parts[1])
    if hours == 24 and minutes == 0:
        return 1440
    if not (0 <= hours < 24 and 0 <= minutes < 60):
        raise OfficeError(f"{field} out of range: {value!r}", "invalid_config")
    return hours * 60 + minutes


def clock_text(minutes: int) -> str:
    if minutes >= 1440:
        return "24:00"
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def zone(name: str | None) -> ZoneInfo:
    """Resolve an IANA zone name; blank or 'UTC' yields UTC."""
    text = (name or "UTC").strip() or "UTC"
    if text.upper() in ("UTC", "ETC/UTC", "GMT", "Z"):
        text = "UTC"
    try:
        return ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise OfficeError(
            f"Unknown time zone {name!r} (use an IANA name such as America/Toronto, or UTC).",
            "invalid_config",
        ) from exc


def validate_schedule(schedule: dict, *, site_timezone: str, name: str) -> None:
    """Raise OfficeError(invalid_config) when a normalised schedule is unusable."""
    tz_name = schedule.get("timezone") or site_timezone
    zone(tz_name)
    seen_holidays = schedule.get("holidays") or []
    for item in seen_holidays:
        if len(str(item)) != 10:
            raise OfficeError(f"Schedule {name!r}: holiday {item!r} must be YYYY-MM-DD.", "invalid_config")
        try:
            datetime.strptime(str(item), "%Y-%m-%d")
        except ValueError as exc:
            raise OfficeError(f"Schedule {name!r}: holiday {item!r} must be YYYY-MM-DD.", "invalid_config") from exc
    for window in schedule.get("windows") or []:
        start = parse_clock(window.get("start"), field=f"schedule {name} start")
        end = parse_clock(window.get("end"), field=f"schedule {name} end")
        if start == end:
            raise OfficeError(
                f"Schedule {name!r}: a window's start and end must differ (use 00:00-24:00 for all day).",
                "invalid_config",
            )
        if end < start:
            # Overnight window: allowed. Make sure the stored strings are canonical.
            window["start"] = clock_text(start)
            window["end"] = clock_text(end)
        else:
            window["start"] = clock_text(start)
            window["end"] = clock_text(end)


def window_contains(window: dict, weekday: int, minute: int) -> bool:
    """Whether a local weekday (Monday=0) and minute-of-day fall inside one window."""
    days = window["days"]
    start = window["start_min"]
    end = window["end_min"]
    if end > start:
        return weekday in days and start <= minute < end
    # Overnight: open from start on the listed day until end the next morning.
    if weekday in days and minute >= start:
        return True
    previous = (weekday - 1) % 7
    return previous in days and minute < end


def in_schedule(schedule: dict, site_timezone: str, now_local_time: datetime) -> bool:
    """Evaluate a prepared schedule at an aware datetime (converted to the schedule zone)."""
    tz_name = schedule.get("timezone") or site_timezone or "UTC"
    local = now_local_time.astimezone(zone(tz_name))
    day_text = local.strftime("%Y-%m-%d")
    if day_text in (schedule.get("holidays") or []):
        return False
    weekday = local.weekday()
    minute = local.hour * 60 + local.minute
    return any(window_contains(window, weekday, minute) for window in schedule.get("_windows", []))


def prepare_schedule(schedule: dict) -> dict:
    """Add parsed minute bounds used by the hot path."""
    prepared = dict(schedule)
    windows = []
    for window in schedule.get("windows") or []:
        prepared_window = dict(window)
        prepared_window["start_min"] = parse_clock(window.get("start"))
        prepared_window["end_min"] = parse_clock(window.get("end"))
        windows.append(prepared_window)
    prepared["_windows"] = windows
    return prepared


def schedule_is_open(schedule: dict, site_timezone: str, now_utc: datetime) -> bool:
    """Convenience wrapper that prepares a schedule and evaluates it at ``now_utc``."""
    return in_schedule(prepare_schedule(schedule), site_timezone, now_utc)


def active_schedule_names(config: dict, names: list[str], now_utc: datetime) -> list[str]:
    """Names from ``names`` whose schedule is open at ``now_utc`` (unknown names are skipped)."""
    site_tz = config["site"]["timezone"]
    schedules = config.get("schedules") or {}
    active = []
    for name in names:
        schedule = schedules.get(name)
        if schedule and schedule_is_open(schedule, site_tz, now_utc):
            active.append(name)
    return active