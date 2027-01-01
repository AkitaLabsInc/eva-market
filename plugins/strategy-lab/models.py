"""Shared value types and time helpers for Strategy Lab.

A ``Bar`` is one closed OHLCV candle. Timestamps are integer UTC epoch seconds.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone

SOURCE_FIELDS = ("open", "high", "low", "close", "volume")
YEAR_SECONDS = 365.25 * 86400.0
SECONDS_PER_DAY = 86400


@dataclass(frozen=True, slots=True)
class Bar:
    """One OHLCV candle; ``t`` is the bar's opening instant in UTC epoch seconds."""

    t: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    def field(self, name: str) -> float:
        """Return one price/volume field by its schema name."""
        if name == "open":
            return self.open
        if name == "high":
            return self.high
        if name == "low":
            return self.low
        if name == "close":
            return self.close
        if name == "volume":
            return self.volume
        raise KeyError(name)


def utc_iso(ts: int | float) -> str:
    """ISO-8601 UTC label: ``YYYY-MM-DD`` for midnight UTC, else ``YYYY-MM-DDTHH:MM:SSZ``."""
    stamp = int(ts)
    if stamp % SECONDS_PER_DAY == 0:
        return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%d")
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_timestamp(text: object) -> int | None:
    """Parse a CSV/date string into UTC epoch seconds, or return ``None``.

    Accepts ISO dates and datetimes (``2026-01-31``, ``2026-01-31T13:45:00Z``,
    ``2026-01-31 13:45:00``, with an explicit offset), ``YYYYMMDD`` and epoch
    seconds or milliseconds.
    """
    raw = str(text if text is not None else "").strip()
    if not raw:
        return None
    if raw.isdigit():
        value = int(raw)
        if len(raw) == 8:
            try:
                parsed = datetime.strptime(raw, "%Y%m%d").replace(tzinfo=timezone.utc)
            except ValueError:
                return None
            return int(parsed.timestamp())
        if value >= 10**12:
            return value // 1000
        if value >= 10**9:
            return value
        return None
    normalized = raw.replace("Z", "+00:00").replace("z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def finite_number(value: object) -> float | None:
    """Return a finite float for a number (never bools), else ``None``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return number
