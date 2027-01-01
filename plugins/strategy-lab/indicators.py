"""Streaming technical indicators for Strategy Lab.

Every indicator is a small state machine that receives one closed bar at a time via
``update(bar)`` and returns its value for that bar (or ``None`` during warm-up).
There is no API to look at a bar other than the one being processed, which is the
structural half of the no-look-ahead guarantee: an indicator physically cannot see
future bars. All arithmetic is plain Python floats (stdlib only).
"""

from __future__ import annotations

from collections import deque

from .models import Bar
from .schema import IndicatorSpec


class Indicator:
    """Base class: feed closed bars in order, read one value per bar."""

    required_bars: int = 1

    def update(self, bar: Bar) -> float | None:  # pragma: no cover - interface
        raise NotImplementedError


class SmaIndicator(Indicator):
    def __init__(self, period: int, source: str = "close") -> None:
        self.period = period
        self.source = source
        self.required_bars = period
        self._window: deque[float] = deque()
        self._total = 0.0

    def update(self, bar: Bar) -> float | None:
        value = float(bar.field(self.source))
        self._window.append(value)
        self._total += value
        if len(self._window) > self.period:
            self._total -= self._window.popleft()
        if len(self._window) < self.period:
            return None
        return self._total / self.period


class EmaIndicator(Indicator):
    def __init__(self, period: int, source: str = "close") -> None:
        self.period = period
        self.source = source
        self.required_bars = period
        self._multiplier = 2.0 / (period + 1.0)
        self._count = 0
        self._seed = 0.0
        self._ema: float | None = None

    def update(self, bar: Bar) -> float | None:
        value = float(bar.field(self.source))
        self._count += 1
        if self._ema is None:
            self._seed += value
            if self._count < self.period:
                return None
            self._ema = self._seed / self.period
            return self._ema
        self._ema += (value - self._ema) * self._multiplier
        return self._ema


class RsiIndicator(Indicator):
    """Wilder's RSI. First value appears after ``period`` price changes."""

    def __init__(self, period: int, source: str = "close") -> None:
        self.period = period
        self.source = source
        self.required_bars = period + 1
        self._previous: float | None = None
        self._changes = 0
        self._gain_sum = 0.0
        self._loss_sum = 0.0
        self._avg_gain: float | None = None
        self._avg_loss: float | None = None

    def update(self, bar: Bar) -> float | None:
        value = float(bar.field(self.source))
        if self._previous is None:
            self._previous = value
            return None
        change = value - self._previous
        self._previous = value
        gain = change if change > 0.0 else 0.0
        loss = -change if change < 0.0 else 0.0
        self._changes += 1
        if self._avg_gain is None:
            self._gain_sum += gain
            self._loss_sum += loss
            if self._changes < self.period:
                return None
            self._avg_gain = self._gain_sum / self.period
            self._avg_loss = self._loss_sum / self.period
        else:
            smoothing = self.period - 1.0
            self._avg_gain = (self._avg_gain * smoothing + gain) / self.period
            self._avg_loss = (self._avg_loss * smoothing + loss) / self.period
        if self._avg_loss == 0.0:
            return 50.0 if self._avg_gain == 0.0 else 100.0
        rs = self._avg_gain / self._avg_loss
        return 100.0 - 100.0 / (1.0 + rs)


class RocIndicator(Indicator):
    """Rate of change as a fraction: ``source[t] / source[t-period] - 1``."""

    def __init__(self, period: int, source: str = "close") -> None:
        self.period = period
        self.source = source
        self.required_bars = period + 1
        self._window: deque[float] = deque(maxlen=period + 1)

    def update(self, bar: Bar) -> float | None:
        self._window.append(float(bar.field(self.source)))
        if len(self._window) < self.period + 1:
            return None
        base = self._window[0]
        if base == 0.0:
            return None
        return self._window[-1] / base - 1.0


class AtrIndicator(Indicator):
    """Wilder's average true range."""

    def __init__(self, period: int) -> None:
        self.period = period
        self.required_bars = period
        self._previous_close: float | None = None
        self._count = 0
        self._range_sum = 0.0
        self._atr: float | None = None

    def update(self, bar: Bar) -> float | None:
        high = float(bar.high)
        low = float(bar.low)
        close = float(bar.close)
        if self._previous_close is None:
            true_range = high - low
        else:
            true_range = max(
                high - low,
                abs(high - self._previous_close),
                abs(low - self._previous_close),
            )
        self._previous_close = close
        self._count += 1
        if self._atr is None:
            self._range_sum += true_range
            if self._count < self.period:
                return None
            self._atr = self._range_sum / self.period
            return self._atr
        self._atr = (self._atr * (self.period - 1.0) + true_range) / self.period
        return self._atr


def create_indicator(spec: IndicatorSpec) -> Indicator:
    """Build the streaming indicator described by one validated spec."""
    if spec.type == "sma":
        return SmaIndicator(spec.period, spec.source)
    if spec.type == "ema":
        return EmaIndicator(spec.period, spec.source)
    if spec.type == "rsi":
        return RsiIndicator(spec.period, spec.source)
    if spec.type == "roc":
        return RocIndicator(spec.period, spec.source)
    if spec.type == "atr":
        return AtrIndicator(spec.period)
    raise ValueError(f"unknown indicator type: {spec.type}")  # pragma: no cover - schema validates
