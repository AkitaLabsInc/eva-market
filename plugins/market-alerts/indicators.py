"""Pure indicator maths for market-alerts: SMA, Wilder RSI, crosses, volume spikes and
52-week ranges. All functions take plain lists/dicts and return ``None`` when there is
not enough data — callers report that as a skipped rule rather than guessing.
"""

from __future__ import annotations

from typing import Any, Iterable

from .util import as_float, parse_iso_utc


def closes_of(bars: Iterable[dict[str, Any]]) -> tuple[list[float], list[dict[str, Any]]]:
    """Valid ``(closes, bars)`` pairs in order; bars without a numeric close are dropped."""
    closes: list[float] = []
    kept: list[dict[str, Any]] = []
    for bar in bars:
        if not isinstance(bar, dict):
            continue
        close = as_float(bar.get("c"))
        if close is None:
            continue
        closes.append(close)
        kept.append(bar)
    return closes, kept


def sma_series(values: list[float], period: int) -> list[float | None]:
    """Simple moving average series aligned with ``values`` (None until ``period`` values)."""
    if period < 1:
        raise ValueError("SMA period must be at least 1")
    out: list[float | None] = [None] * len(values)
    running = 0.0
    for index, value in enumerate(values):
        running += float(value)
        if index >= period:
            running -= float(values[index - period])
        if index >= period - 1:
            out[index] = running / period
    return out


def sma_last(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    return sum(float(v) for v in values[-period:]) / period


def rsi(closes: list[float], period: int = 14) -> float | None:
    """Wilder's Relative Strength Index over ``closes``; None when fewer than period+1 closes.

    A flat series (no gains and no losses) returns 50.0; a series with no losses returns 100.
    """
    if period < 2:
        raise ValueError("RSI period must be at least 2")
    if len(closes) < period + 1:
        return None
    values = [float(v) for v in closes]
    gains: list[float] = []
    losses: list[float] = []
    for index in range(1, len(values)):
        change = values[index] - values[index - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for index in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[index]) / period
        avg_loss = (avg_loss * (period - 1) + losses[index]) / period
    if avg_loss == 0 and avg_gain == 0:
        return 50.0
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def sma_cross(closes: list[float], fast: int, slow: int) -> dict[str, Any] | None:
    """Detect a golden/death cross between SMA(fast) and SMA(slow) on the latest two closes.

    Returns None when there are fewer than ``slow + 1`` closes (two SMA points needed).
    ``direction`` is ``'golden'``, ``'death'`` or None when no cross happened on the latest
    bar; ``fast``/``slow``/``prev_fast``/``prev_slow`` are always filled when computable.
    """
    if fast < 1 or slow < 2 or fast >= slow:
        raise ValueError("sma_cross needs 1 <= fast < slow (slow at least 2)")
    if len(closes) < slow + 1:
        return None
    fast_series = sma_series(closes, fast)
    slow_series = sma_series(closes, slow)
    prev_fast = fast_series[-2]
    prev_slow = slow_series[-2]
    last_fast = fast_series[-1]
    last_slow = slow_series[-1]
    if None in (prev_fast, prev_slow, last_fast, last_slow):
        return None
    direction: str | None = None
    if prev_fast <= prev_slow and last_fast > last_slow:  # type: ignore[operator]
        direction = "golden"
    elif prev_fast >= prev_slow and last_fast < last_slow:  # type: ignore[operator]
        direction = "death"
    return {
        "direction": direction,
        "fast": float(last_fast),  # type: ignore[arg-type]
        "slow": float(last_slow),  # type: ignore[arg-type]
        "prev_fast": float(prev_fast),  # type: ignore[arg-type]
        "prev_slow": float(prev_slow),  # type: ignore[arg-type]
        "above": float(last_fast) > float(last_slow),  # type: ignore[arg-type]
    }


def volume_spike_ratio(bars: list[dict[str, Any]], avg_period: int) -> dict[str, Any] | None:
    """Compare the latest bar's volume with the mean of the prior ``avg_period`` bars.

    The latest bar may be today's forming bar (its volume is then partial). Returns None
    when there are fewer than ``avg_period + 1`` bars, the latest volume is missing, any
    bar in the average window lacks volume, or the average is zero.
    """
    if avg_period < 1:
        raise ValueError("avg_period must be at least 1")
    if len(bars) < avg_period + 1:
        return None
    latest = bars[-1]
    window = bars[-(avg_period + 1):-1]
    latest_volume = as_float(latest.get("v"))
    volumes = [as_float(bar.get("v")) for bar in window]
    if latest_volume is None or any(volume is None for volume in volumes):
        return None
    total = sum(float(volume) for volume in volumes if volume is not None)
    average = total / avg_period
    if average <= 0:
        return None
    return {
        "ratio": latest_volume / average,
        "latest_volume": latest_volume,
        "avg_volume": average,
        "bars_used": avg_period,
        "bar_t": latest.get("t"),
    }


def range_52w(
    bars: list[dict[str, Any]], now_ts: float, lookback_days: int = 365
) -> dict[str, Any] | None:
    """52-week high/low from daily bars, excluding the newest bar as the reference window.

    The newest bar may be today's partial bar, so it is excluded; the high/low comes from
    the bars before it inside ``lookback_days`` of ``now_ts``. ``window_days`` reports how
    much history the reference window actually covers (callers check it is close to 365).
    """
    if lookback_days < 30:
        raise ValueError("lookback_days must be at least 30")
    if len(bars) < 3:
        return None
    window_start = float(now_ts) - float(lookback_days) * 86400.0
    reference: list[tuple[float, float, float, float]] = []
    for bar in bars[:-1]:
        if not isinstance(bar, dict):
            continue
        parsed = parse_iso_utc(bar.get("t"))
        if parsed is None:
            continue
        stamp = parsed.timestamp()
        if stamp < window_start:
            continue
        high = as_float(bar.get("h"))
        low = as_float(bar.get("l"))
        if high is None and low is None:
            continue
        if high is None:
            high = as_float(bar.get("c"))
        if low is None:
            low = as_float(bar.get("c"))
        if high is None or low is None:
            continue
        reference.append((stamp, high, low, high))
    if len(reference) < 2:
        return None
    oldest = min(item[0] for item in reference)
    window_days = (float(now_ts) - oldest) / 86400.0
    return {
        "high": max(item[1] for item in reference),
        "low": min(item[2] for item in reference),
        "window_days": window_days,
        "bars_used": len(reference),
        "oldest_t": oldest,
    }
