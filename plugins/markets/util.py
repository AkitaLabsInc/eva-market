"""Small stdlib helpers shared by the markets plugin.

Everything here is pure and offline: timestamps are timezone-aware UTC, numbers are parsed
tolerantly from provider strings, and symbols are normalised/classified without any I/O.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timezone
from typing import Any, Iterable

UTC = timezone.utc

# ISO-4217 fiat codes used for "auto" FX detection and validation. This covers every
# currency the Frankfurter/ECB feeds publish plus a few common ones.
FIAT_CODES: frozenset[str] = frozenset({
    "AED", "ARS", "AUD", "BGN", "BHD", "BRL", "CAD", "CHF", "CLP", "CNY", "COP", "CZK",
    "DKK", "EGP", "EUR", "GBP", "HKD", "HRK", "HUF", "IDR", "ILS", "INR", "ISK", "JOD",
    "JPY", "KRW", "KWD", "MXN", "MYR", "NOK", "NZD", "OMR", "PEN", "PHP", "PKR", "PLN",
    "QAR", "RON", "RUB", "SAR", "SEK", "SGD", "THB", "TRY", "TWD", "UAH", "USD", "VND",
    "ZAR",
})

# Well-known crypto base symbols for keyless "auto" classification. Ambiguous tickers can
# always be forced with asset_class='equity' or 'crypto'.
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

ASSET_CLASSES: tuple[str, ...] = ("auto", "equity", "crypto", "fx", "etf", "index")
HISTORY_INTERVALS: tuple[str, ...] = ("1m", "5m", "15m", "30m", "1h", "4h", "6h", "1d", "1w", "1M")
EQUITY_INTERVALS: frozenset[str] = frozenset({"1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w", "1M"})
CRYPTO_INTERVALS: frozenset[str] = frozenset({"1m", "5m", "15m", "30m", "1h", "4h", "6h", "1d", "1w"})
INTRADAY_INTERVALS: frozenset[str] = frozenset({"1m", "5m", "15m", "30m", "1h", "4h", "6h"})

_INTERVAL_ALIASES: dict[str, str] = {
    "1m": "1m", "1min": "1m", "1minute": "1m",
    "5m": "5m", "5min": "5m", "5minute": "5m",
    "15m": "15m", "15min": "15m", "15minute": "15m",
    "30m": "30m", "30min": "30m", "30minute": "30m",
    "1h": "1h", "60m": "1h", "1hr": "1h", "1hour": "1h",
    "4h": "4h", "4hour": "4h",
    "6h": "6h", "6hour": "6h",
    "1d": "1d", "1day": "1d", "daily": "1d", "24h": "1d",
    "1w": "1w", "1wk": "1w", "1week": "1w", "weekly": "1w",
    "1mo": "1M", "1mon": "1M", "1month": "1M", "monthly": "1M",
}

_ISO_FRACTION = re.compile(r"(\.\d{6})\d+")
_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_ARG = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class SymbolError(ValueError):
    """A symbol or asset class the plugin cannot interpret."""


# ── time ───────────────────────────────────────────────────────────────────────


def iso_utc(epoch: float) -> str:
    """Format epoch seconds as a UTC ISO-8601 timestamp with a trailing Z."""
    dt = datetime.fromtimestamp(float(epoch), UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_now(clock) -> str:
    return iso_utc(clock())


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
            d = date.fromisoformat(text)
        except ValueError:
            return None
        return datetime(d.year, d.month, d.day, tzinfo=UTC)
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


def validate_date_arg(value: Any, *, today: date | None = None) -> str | None:
    """Validate an optional YYYY-MM-DD argument. Returns None or the normalised string."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if not _DATE_ARG.match(text):
        raise ValueError("date must be YYYY-MM-DD")
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("date must be a valid calendar day (YYYY-MM-DD)") from exc
    current = today or datetime.now(UTC).date()
    if parsed > current:
        raise ValueError("date cannot be in the future")
    return parsed.isoformat()


# ── numbers ────────────────────────────────────────────────────────────────────


def as_float(value: Any) -> float | None:
    """Tolerant float: accepts '1,234.5', '0.38%', None and empty strings."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        return f if math.isfinite(f) else None
    text = str(value).strip().replace(",", "").replace("%", "")
    if not text or text.lower() in {"n/a", "na", "nan", "null", "none", "-", ""}:
        return None
    try:
        f = float(text)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def as_int(value: Any) -> int | None:
    f = as_float(value)
    if f is None:
        return None
    try:
        return int(round(f))
    except (OverflowError, ValueError):
        return None


def round_number(value: Any, digits: int = 8) -> float | None:
    f = as_float(value)
    if f is None:
        return None
    return round(f, digits)


def finite_number(value: Any, name: str) -> float:
    f = as_float(value)
    if f is None:
        raise ValueError(f"{name} must be a finite number")
    return f


# ── symbols / asset class ──────────────────────────────────────────────────────


def clean_symbol(raw: Any) -> str:
    if not isinstance(raw, str):
        raise SymbolError("symbol must be a string")
    return raw.strip().upper()


def split_symbol_list(value: Any, *, max_symbols: int = 20) -> list[str]:
    """Accept 'AAPL', 'AAPL,MSFT', 'AAPL MSFT' or a list; strip, uppercase, dedupe."""
    if isinstance(value, str):
        parts = re.split(r"[\s,]+", value.strip())
    elif isinstance(value, Iterable) and not isinstance(value, (bytes, bytearray, dict)):
        parts = []
        for item in value:
            if not isinstance(item, str):
                raise SymbolError("each symbol must be a string")
            parts.extend(re.split(r"[\s,]+", item.strip()))
    else:
        raise SymbolError("symbols must be a string or a list of strings")
    out: list[str] = []
    for part in parts:
        token = part.strip().upper()
        if token and token not in out:
            out.append(token)
    if not out:
        raise SymbolError("at least one symbol is required")
    if len(out) > max_symbols:
        raise SymbolError(f"at most {max_symbols} symbols per call")
    return out


def normalize_interval(raw: Any) -> str:
    if raw is None:
        return "1d"
    text = str(raw).strip()
    if not text:
        return "1d"
    if text in ("1M", "1Mo", "1MO", "1Month"):
        return "1M"
    lowered = text.lower()
    if lowered in _INTERVAL_ALIASES:
        return _INTERVAL_ALIASES[lowered]
    raise ValueError(
        "unsupported interval {!r}; use one of: {}".format(text, ", ".join(HISTORY_INTERVALS))
    )


def resolve_asset_class(asset_class: Any, default_asset_class: str = "auto") -> str:
    value = str(asset_class or "auto").strip().lower()
    if value not in ASSET_CLASSES:
        raise SymbolError(f"asset_class must be one of: {', '.join(ASSET_CLASSES)}")
    if value != "auto":
        return value
    fallback = str(default_asset_class or "auto").strip().lower()
    return fallback if fallback in ASSET_CLASSES and fallback != "auto" else "auto"


def _fx_pair(symbol: str) -> str | None:
    text = symbol
    if text.endswith("=X"):
        text = text[:-2]
    dash = text.replace("-", "/")
    parts = dash.split("/")
    if len(parts) == 2 and all(len(p) == 3 and p in FIAT_CODES for p in parts):
        return f"{parts[0]}/{parts[1]}"
    plain = dash.replace("/", "")
    if len(plain) == 6 and plain[:3] in FIAT_CODES and plain[3:] in FIAT_CODES:
        return f"{plain[:3]}/{plain[3:]}"
    return None


def _crypto_pair(symbol: str, default_quote: str = "USD") -> str | None:
    text = symbol.replace("/", "-")
    if "-" in text:
        base, quote = text.split("-", 1)
        if base in CRYPTO_BASES and quote in CRYPTO_QUOTES:
            return f"{base}-{quote}"
        return None
    for quote in ("USDT", "USDC", "USD", "EUR", "GBP", "JPY", "AUD", "CAD", "BTC", "ETH"):
        if text.endswith(quote) and text[: -len(quote)] in CRYPTO_BASES:
            return f"{text[: -len(quote)]}-{quote}"
    if text in CRYPTO_BASES:
        return f"{text}-{default_quote if default_quote in CRYPTO_QUOTES else 'USD'}"
    return None


def detect_asset_class(symbol: str) -> str | None:
    """Detect an unambiguous FX or crypto symbol; None means 'treat as equity'."""
    fx = _fx_pair(symbol)
    if fx:
        return "fx"
    if _crypto_pair(symbol):
        return "crypto"
    return None


def resolve_symbol(
    raw: Any,
    asset_class: Any = "auto",
    *,
    default_asset_class: str = "auto",
    fiat_base: str = "USD",
) -> tuple[str, str]:
    """Return ``(canonical_symbol, asset_class)``.

    FX pairs canonicalise to ``EUR/USD``; crypto pairs to ``BTC-USD``. With ``auto`` the
    default_asset_class setting applies only when the symbol is not an obvious FX/crypto pair.
    """
    symbol = clean_symbol(raw)
    if not symbol:
        raise SymbolError("symbol must not be empty")
    cls = resolve_asset_class(asset_class, default_asset_class)
    if cls == "auto":
        detected = detect_asset_class(symbol)
        if detected == "fx":
            cls = "fx"
        elif detected == "crypto":
            cls = "crypto"
        else:
            cls = "equity"
    if cls == "fx":
        pair = _fx_pair(symbol)
        if pair is None:
            raise SymbolError(
                f"FX quotes need a currency pair like EUR/USD or EURUSD, got {raw!r}"
            )
        return pair, "fx"
    if cls == "crypto":
        pair = _crypto_pair(symbol, (fiat_base or "USD").upper())
        if pair is None:
            # An explicit crypto request for an unknown base: assume <BASE>-USD style pair
            # when the user wrote BASE-QUOTE, otherwise reject rather than guess.
            if "-" in symbol.replace("/", "-"):
                base, quote = symbol.replace("/", "-").split("-", 1)
                if base and quote:
                    return f"{base}-{quote}", "crypto"
            if "/" not in symbol and "-" not in symbol and symbol.isalnum():
                return f"{symbol}-{(fiat_base or 'USD').upper()}", "crypto"
            raise SymbolError(f"cannot interpret crypto symbol {raw!r}")
        return pair, "crypto"
    # equity / etf / index: keep the ticker as written (digits, dots, carets are meaningful).
    return symbol, cls


def symbol_currency(symbol: str, asset_class: str, fiat_base: str = "USD") -> str:
    if asset_class == "fx":
        return symbol.split("/")[1]
    if asset_class == "crypto":
        parts = symbol.split("-")
        return parts[1] if len(parts) == 2 else fiat_base
    return "USD"


def currency_code(raw: Any, name: str = "currency") -> str:
    code = str(raw or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", code):
        raise ValueError(f"{name} must be a three-letter ISO currency code")
    return code


def is_stale(as_of: str | None, delay: str, now_epoch: float) -> bool:
    """Whether a quote's own timestamp is older than the freshness window for its delay label."""
    if not as_of:
        return True
    parsed = parse_iso_utc(as_of)
    if parsed is None:
        return True
    age = now_epoch - parsed.timestamp()
    if age <= 0:
        return False
    windows = {"realtime": 15 * 60.0, "delayed": 60 * 60.0, "eod": 5 * 24 * 3600.0}
    return age > windows.get(delay, 15 * 60.0)


def parse_provider_message(payload: Any, limit: int = 180) -> str:
    """Pull a human-readable error message out of a provider's JSON body, never a URL."""
    if isinstance(payload, dict):
        for key in ("message", "Error Message", "error", "Note", "Information", "detail"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value.strip(), limit)
            if isinstance(value, list) and value and isinstance(value[0], str):
                return _clip(value[0].strip(), limit)
    return ""


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
