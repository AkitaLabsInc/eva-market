"""Pure stdlib helpers for market-alerts: time, numbers, symbols and quiet hours.

Everything here is offline and side-effect free. Timestamps are UTC ISO-8601 strings;
symbols canonicalise to ``BTC-USD`` (crypto), ``EUR/USD`` (FX) or an upper-case ticker.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, time, timezone
from typing import Any
from zoneinfo import ZoneInfo

UTC = timezone.utc

# ISO-4217 fiat codes used for FX detection and validation (the ECB/Frankfurter set plus
# common currencies). Crypto bases are the well-known keyless Coinbase/Kraken pairs.
FIAT_CODES: frozenset[str] = frozenset({
    "AED", "ARS", "AUD", "BGN", "BHD", "BRL", "CAD", "CHF", "CLP", "CNY", "COP", "CZK",
    "DKK", "EGP", "EUR", "GBP", "HKD", "HRK", "HUF", "IDR", "ILS", "INR", "ISK", "JOD",
    "JPY", "KRW", "KWD", "MXN", "MYR", "NOK", "NZD", "OMR", "PEN", "PHP", "PKR", "PLN",
    "QAR", "RON", "RUB", "SAR", "SEK", "SGD", "THB", "TRY", "TWD", "UAH", "USD", "VND",
    "ZAR",
})
CRYPTO_BASES: frozenset[str] = frozenset({
    "AAVE", "ADA", "ALGO", "APT", "ARB", "ATOM", "AVAX", "AXS", "BAT", "BCH", "BNB",
    "BTC", "CHZ", "COMP", "CRV", "DAI", "DASH", "DOGE", "DOT", "EGLD", "ENJ", "EOS",
    "ETC", "ETH", "FIL", "FLOW", "GALA", "GRT", "ICP", "IMX", "INJ", "KSM", "LDO",
    "LINK", "LTC", "MANA", "MATIC", "MKR", "NEAR", "OP", "PEPE", "QNT", "RNDR", "RUNE",
    "SAND", "SEI", "SHIB", "SNX", "SOL", "STX", "SUI", "SUSHI", "THETA", "TIA", "TRX",
    "UNI", "USDC", "USDT", "VET", "WAVES", "WBTC", "XLM", "XRP", "XTZ", "YFI", "ZEC",
    "1INCH",
})
CRYPTO_QUOTES: frozenset[str] = frozenset({
    "USD", "USDT", "USDC", "EUR", "GBP", "JPY", "AUD", "CAD", "BTC", "ETH",
})

ASSET_CLASSES: tuple[str, ...] = ("auto", "crypto", "fx", "equity")
WATCH_ASSET_CLASSES: tuple[str, ...] = ("crypto", "fx", "equity")

#: Intervals the plugin understands (aliases are accepted on input).
INTERVAL_ALIASES: dict[str, str] = {
    "1m": "1m", "1min": "1m", "1minute": "1m",
    "5m": "5m", "5min": "5m", "5minute": "5m",
    "15m": "15m", "15min": "15m", "15minute": "15m",
    "30m": "30m", "30min": "30m", "30minute": "30m",
    "1h": "1h", "60m": "1h", "1hr": "1h", "1hour": "1h",
    "4h": "4h", "4hour": "4h",
    "6h": "6h", "6hour": "6h",
    "1d": "1d", "1day": "1d", "daily": "1d", "24h": "1d",
    "1w": "1w", "1wk": "1w", "1week": "1w", "weekly": "1w",
    "1mo": "1mo", "1mon": "1mo", "1month": "1mo", "monthly": "1mo",
    "1M": "1mo",
}
CRYPTO_INTERVALS: frozenset[str] = frozenset({"1m", "5m", "15m", "30m", "1h", "4h", "6h", "1d", "1w"})
EQUITY_INTERVALS: frozenset[str] = frozenset({"1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w", "1mo"})
INTRADAY_INTERVALS: frozenset[str] = frozenset({"1m", "5m", "15m", "30m", "1h", "4h", "6h"})

_ISO_FRACTION = re.compile(r"(\.\d{6})\d+")
_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_EQUITY_RE = re.compile(r"^[A-Z^][A-Z0-9.\-^]{0,19}$")
_HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


class SymbolError(ValueError):
    """A symbol, pair or asset class the plugin cannot interpret."""


# ── time ───────────────────────────────────────────────────────────────────────


def iso_utc(epoch: float) -> str:
    """Format epoch seconds as a UTC ISO-8601 timestamp with a trailing Z."""
    dt = datetime.fromtimestamp(float(epoch), UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_utc(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp (or plain date) into an aware UTC datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), UTC)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    if _DATE_ONLY.match(text):
        try:
            parsed = date.fromisoformat(text)
        except ValueError:
            return None
        return datetime(parsed.year, parsed.month, parsed.day, tzinfo=UTC)
    cleaned = _ISO_FRACTION.sub(r"\1", text)
    if cleaned.endswith(("Z", "z")):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def epoch_of(value: Any) -> float | None:
    parsed = parse_iso_utc(value)
    return None if parsed is None else parsed.timestamp()


# ── numbers ────────────────────────────────────────────────────────────────────


def as_float(value: Any) -> float | None:
    """Tolerant number parsing: accepts ints/floats and strings with %, commas or $."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip()
        if not text:
            return None
        for junk in (",", "$", "%", "x"):
            text = text.replace(junk, "")
        try:
            number = float(text)
        except ValueError:
            return None
    if not math.isfinite(number):
        return None
    return number


def as_int(value: Any) -> int | None:
    number = as_float(value)
    if number is None:
        return None
    return int(number)


def round_number(value: Any, digits: int = 8) -> float | None:
    number = as_float(value)
    if number is None:
        return None
    return round(number, digits)


def finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    return number


def fmt_num(value: Any, digits: int = 8) -> str:
    """Human number formatting without trailing zeros (49161.55, 0.00001234, 1,234,567)."""
    number = as_float(value)
    if number is None:
        return "—"
    text = f"{number:,.{int(digits)}f}".rstrip("0").rstrip(".")
    return text or "0"


# ── symbols ────────────────────────────────────────────────────────────────────


def clean_symbol(raw: Any) -> str:
    if raw is None:
        return ""
    return str(raw).strip().upper()


def normalize_interval(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        raise ValueError("interval must not be empty")
    canonical = INTERVAL_ALIASES.get(text) or INTERVAL_ALIASES.get(text.lower())
    if canonical is None:
        raise ValueError(
            "interval must be one of 1m, 5m, 15m, 30m, 1h, 4h, 6h, 1d, 1w, 1M "
            "(aliases like 1day, daily, 1week are accepted)"
        )
    return canonical


def _fx_pair(symbol: str) -> str | None:
    text = symbol
    if text.endswith("=X"):
        text = text[:-2]
    dash = text.replace("-", "/")
    parts = dash.split("/")
    if len(parts) == 2 and all(len(part) == 3 and part in FIAT_CODES for part in parts):
        return f"{parts[0]}/{parts[1]}"
    plain = dash.replace("/", "")
    if len(plain) == 6 and plain[:3] in FIAT_CODES and plain[3:] in FIAT_CODES:
        return f"{plain[:3]}/{plain[3:]}"
    return None


def _crypto_pair(symbol: str, default_quote: str = "USD") -> str | None:
    text = symbol.replace("/", "-")
    if "-" in text:
        base, quote = text.split("-", 1)
        if base and quote and base in CRYPTO_BASES and quote in CRYPTO_QUOTES:
            return f"{base}-{quote}"
        return None
    for quote in ("USDT", "USDC", "USD", "EUR", "GBP", "JPY", "AUD", "CAD", "BTC", "ETH"):
        if text.endswith(quote) and text[: -len(quote)] in CRYPTO_BASES:
            return f"{text[: -len(quote)]}-{quote}"
    if text in CRYPTO_BASES:
        return f"{text}-{default_quote if default_quote in CRYPTO_QUOTES else 'USD'}"
    return None


def resolve_symbol(raw: Any, asset_class: Any = "auto") -> tuple[str, str]:
    """Return ``(canonical_symbol, asset_class)`` for a watch symbol, FX pair or ticker.

    With ``asset_class='auto'`` obvious FX pairs (EUR/USD, EURUSD, EURUSD=X) and crypto
    pairs (BTC-USD, BTC/USD, bare BTC) are detected; everything else is an equity ticker.
    """
    symbol = clean_symbol(raw)
    if not symbol:
        raise SymbolError("symbol must not be empty")
    cls = str(asset_class or "auto").strip().lower()
    if cls not in ASSET_CLASSES:
        raise SymbolError(
            f"asset_class must be one of {', '.join(ASSET_CLASSES)}, got {asset_class!r}"
        )
    if cls == "auto":
        if _fx_pair(symbol) is not None:
            cls = "fx"
        elif _crypto_pair(symbol) is not None:
            cls = "crypto"
        else:
            cls = "equity"
    if cls == "fx":
        pair = _fx_pair(symbol)
        if pair is None:
            raise SymbolError(
                f"FX symbols need a currency pair like EUR/USD or EURUSD, got {raw!r}"
            )
        return pair, "fx"
    if cls == "crypto":
        pair = _crypto_pair(symbol)
        if pair is None:
            text = symbol.replace("/", "-")
            if "-" in text:
                base, quote = text.split("-", 1)
                if re.fullmatch(r"[A-Z0-9]{1,12}", base) and re.fullmatch(r"[A-Z0-9]{1,12}", quote):
                    return f"{base}-{quote}", "crypto"
            if symbol.isalnum() and len(symbol) <= 12:
                return f"{symbol}-USD", "crypto"
            raise SymbolError(f"cannot interpret crypto symbol {raw!r}")
        return pair, "crypto"
    if not _EQUITY_RE.fullmatch(symbol):
        raise SymbolError(
            f"equity ticker {raw!r} must be 1-20 characters of letters, digits, '.', '-' or '^'"
        )
    return symbol, "equity"


def symbol_currency(symbol: str, asset_class: str) -> str:
    if asset_class == "fx":
        return symbol.split("/")[1] if "/" in symbol else "USD"
    if asset_class == "crypto":
        parts = symbol.split("-")
        return parts[1] if len(parts) == 2 else "USD"
    return "USD"


# ── quote freshness ────────────────────────────────────────────────────────────


def is_stale(as_of: str | None, delay: str, now_epoch: float) -> bool:
    """Whether a quote's own timestamp is older than the freshness window for its delay."""
    parsed = parse_iso_utc(as_of)
    if parsed is None:
        return True
    age = float(now_epoch) - parsed.timestamp()
    if age <= 0:
        return False
    windows = {"realtime": 15 * 60.0, "delayed": 60 * 60.0, "eod": 5 * 24 * 3600.0}
    return age > windows.get(str(delay or "eod"), 15 * 60.0)


# ── quiet hours ────────────────────────────────────────────────────────────────


def parse_hhmm(value: Any) -> time | None:
    """Parse ``HH:MM`` (24-hour) into a ``time``; None when empty or malformed."""
    text = str(value or "").strip()
    if not text:
        return None
    match = _HHMM_RE.fullmatch(text)
    if match is None:
        return None
    return time(int(match.group(1)), int(match.group(2)))


def resolve_timezone(name: Any) -> tuple[Any, str, str | None]:
    """Return ``(tzinfo, label, warning)`` for an IANA zone, ``UTC`` or ``local``."""
    text = str(name or "").strip()
    if not text or text.upper() == "UTC":
        return UTC, "UTC", None
    if text.lower() in ("local", "system"):
        local = datetime.now().astimezone().tzinfo or UTC
        return local, "local", None
    try:
        return ZoneInfo(text), text, None
    except Exception:
        return UTC, "UTC", f"unknown timezone {text!r}; using UTC"


def quiet_hours_state(
    now_ts: float,
    start_text: Any,
    end_text: Any,
    tz_name: Any,
) -> dict[str, Any]:
    """Describe the quiet-hours configuration and whether it is active at ``now_ts``.

    Quiet hours are disabled unless both ends parse as ``HH:MM`` and differ. A window
    with ``start > end`` crosses midnight (e.g. 22:00-07:00). Unknown timezones fall back
    to UTC with a note instead of silently moving the window.
    """
    tz, label, warning = resolve_timezone(tz_name)
    local_dt = datetime.fromtimestamp(float(now_ts), tz)
    start = parse_hhmm(start_text)
    end = parse_hhmm(end_text)
    raw_start = str(start_text or "").strip()
    raw_end = str(end_text or "").strip()
    note: str | None = warning
    configured = False
    if raw_start or raw_end:
        if start is None or end is None:
            note = "quiet hours need both start and end as HH:MM (24-hour); quiet hours are disabled"
        elif start == end:
            note = "quiet hours start equals end; quiet hours are disabled"
        else:
            configured = True
    active = False
    if configured and start is not None and end is not None:
        current = local_dt.time()
        if start < end:
            active = start <= current < end
        else:
            active = current >= start or current < end
    return {
        "active": active,
        "configured": configured,
        "start": start.strftime("%H:%M") if start is not None else None,
        "end": end.strftime("%H:%M") if end is not None else None,
        "timezone": label,
        "local_time": local_dt.replace(microsecond=0).isoformat(),
        "note": note,
    }
