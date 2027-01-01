"""Small shared helpers: clock parsing, JSON, hashing and the plugin's error type.

Every function that needs the current time accepts an explicit ``now`` value (an ISO-8601
string, or ``None`` for the real UTC clock) so tests can drive the clock deterministically.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

UTC = timezone.utc


class OfficeError(Exception):
    """An expected, user-presentable failure with a stable reason code.

    ``commit=True`` tells the database session to keep writes made before the refusal (for
    example marking an expired visitor pass expired, or recording a failed device command)
    instead of rolling them back with the error.
    """

    def __init__(self, message: str, reason: str, *, commit: bool = False, **details: Any) -> None:
        super().__init__(message)
        self.reason = reason
        self.commit = commit
        self.details = details


def iso(moment: datetime) -> str:
    """Format an aware (or naive, treated as UTC) datetime as UTC ISO-8601 with a Z."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_now(value: str | None = None, *, field: str = "now") -> datetime:
    """Return an aware UTC datetime. ``None`` or blank means the real clock."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return datetime.now(UTC)
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value).strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            moment = datetime.fromisoformat(text)
        except ValueError as exc:
            raise OfficeError(
                f"{field} must be an ISO-8601 date-time (e.g. 2027-01-01T09:30:00Z): {value!r}",
                "invalid_time",
            ) from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def parse_expiry(value: str | None, *, field: str = "expires") -> tuple[datetime | None, bool]:
    """Parse an expiry date or date-time.

    Returns ``(expiry_utc, date_only)``. A date-only value is valid through the end of that
    day (23:59:59 UTC). ``None`` / blank means no expiry.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, False
    text = str(value).strip()
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        try:
            day = date.fromisoformat(text)
        except ValueError as exc:
            raise OfficeError(f"{field} is not a valid ISO date: {value!r}", "invalid_config") from exc
        end = datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=UTC)
        return end, True
    try:
        moment = parse_now(text, field=field)
    except OfficeError as exc:
        raise OfficeError(f"{field} is not a valid ISO date or date-time: {value!r}", "invalid_config") from exc
    return moment, False


def dumps(value: Any) -> str:
    """Compact, deterministic JSON for database columns."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def loads(text: str | None, default: Any = None) -> Any:
    """Parse a JSON column; blank or invalid content yields ``default``."""
    if not text:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def hash_file(path: str | Path) -> tuple[str, int]:
    """Return (sha256 hex digest, byte size) for a file, streaming in 1 MiB chunks."""
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")