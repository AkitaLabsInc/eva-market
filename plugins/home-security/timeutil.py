"""Time parsing and formatting for the explicit-clock home-security tools.

Every stateful operation takes an optional ``now`` (UTC ISO-8601 or epoch seconds).
Leaving it out uses the real clock; tests pass fixed values so delays, schedules and
lockouts are deterministic.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .errors import HomeSecurityError

_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_EPOCH = re.compile(r"^-?\d+(?:\.\d+)?$")


def utcnow() -> int:
    """Current UTC epoch seconds."""
    return int(time.time())


def iso(epoch: int | float | None) -> str | None:
    """UTC ISO-8601 with a Z suffix, or None."""
    if epoch is None:
        return None
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_now(value: str | int | float | None, *, field: str = "now") -> int:
    """Parse an optional clock value into UTC epoch seconds.

    Accepts an integer/float epoch, an integer string, an ISO-8601 datetime (naive is
    treated as UTC) or a date-only string (midnight UTC).
    """
    if value is None:
        return utcnow()
    if isinstance(value, bool):
        raise HomeSecurityError(f"{field} must be an ISO-8601 time or epoch seconds, not a boolean.", "invalid_time", field=field)
    if isinstance(value, (int, float)):
        return int(value)
    if not isinstance(value, str) or not value.strip():
        raise HomeSecurityError(f"{field} must be an ISO-8601 time or epoch seconds.", "invalid_time", field=field)
    text = value.strip()
    if _EPOCH.match(text):
        try:
            return int(float(text))
        except (ValueError, OverflowError) as exc:
            raise HomeSecurityError(f"{field} is not a valid epoch time.", "invalid_time", field=field) from exc
    if _DATE_ONLY.match(text):
        text = text + "T00:00:00+00:00"
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as exc:
        raise HomeSecurityError(
            f"{field} must be ISO-8601 (for example 2027-01-01T12:00:00Z) or epoch seconds.",
            "invalid_time",
            field=field,
        ) from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.astimezone(timezone.utc).timestamp())


def parse_bound(value: str | int | float | None, *, end: bool = False, field: str = "bound") -> int | None:
    """Parse a since/until filter. Date-only bounds cover the whole UTC day."""
    if value is None:
        return None
    if isinstance(value, str) and _DATE_ONLY.match(value.strip()):
        suffix = "T23:59:59+00:00" if end else "T00:00:00+00:00"
        return parse_now(value.strip() + suffix, field=field)
    return parse_now(value, field=field)


def tzinfo(name: str) -> ZoneInfo:
    """Resolve an IANA timezone name, or raise a stable invalid_timezone error."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise HomeSecurityError(
            f"Unknown timezone {name!r}. Use an IANA name such as America/Toronto or UTC.",
            "invalid_timezone",
            timezone=str(name),
        ) from exc


def local_datetime(epoch: int, timezone_name: str) -> datetime:
    """UTC epoch rendered in an IANA timezone."""
    return datetime.fromtimestamp(int(epoch), tz=tzinfo(timezone_name))


def duration_label(seconds: int | None) -> str:
    """Compact human duration for reports and CLI lines."""
    if seconds is None:
        return "—"
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m{secs:02d}s" if secs else f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m"