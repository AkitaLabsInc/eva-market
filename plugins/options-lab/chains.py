"""Symbol parsing and provider payload parsing for Options Lab.

Every parser turns a provider's raw JSON into the same internal chain shape:

``{symbol, requested_symbol, underlying, underlying_price, asset_class, source,
source_name, delay, delay_minutes, as_of, fetched_at, premium_currency,
underlying_iv30, records, skipped, notes}``

Each record is ``{symbol, root, type, expiry, strike, bid, bid_size, ask,
ask_size, mid, last, volume, open_interest, iv, provider_greeks, theo,
last_trade_time, in_the_money, underlying_price, interest_rate,
contract_size}``. ``iv`` is always a decimal fraction (0.25 = 25%); provider
percentages (Cboe iv30, Deribit mark_iv) are converted here. Parsers raise
``OptionsError`` (defined in this module, re-exported by the service) for
malformed payloads.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from datetime import date, datetime, timezone
from typing import Any

SOURCE_CBOE = "cboe"
SOURCE_DERIBIT = "deribit"
SOURCE_MARKETDATA = "marketdata"

DELAY_LABELS = {
    SOURCE_CBOE: "delayed",
    SOURCE_DERIBIT: "realtime",
    SOURCE_MARKETDATA: "eod",
}
SOURCE_NAMES = {
    SOURCE_CBOE: "Cboe Global Markets delayed quotes (15-minute delayed during US market hours)",
    SOURCE_DERIBIT: "Deribit public API (options book summary + instruments)",
    SOURCE_MARKETDATA: "marketdata.app options chain (free/EOD snapshot)",
}
DISCLAIMER = (
    "Read-only market data and a local calculator: no orders are placed and no broker is "
    "contacted. Quotes may be delayed, end-of-day or stale; this is not investment advice."
)

CRYPTO_BASES = ("BTC", "ETH", "USDC")
KNOWN_INDEX_ROOTS = {
    "SPX", "NDX", "VIX", "RUT", "DJI", "OEX", "XSP", "MXEA", "MXEF", "NANOS",
}
MAX_IV = 10.0  # 1000% vol is treated as a bad value

_OCC_RE = re.compile(r"^([A-Z]{1,6})(\d{6})([CP])(\d{8})$")
_SYMBOL_RE = re.compile(r"^[A-Z0-9._^\-]{1,16}$")
_CRYPTO_RE = re.compile(r"^(BTC|ETH|USDC)(?:[-/]?USD[T]?)?$")
_MONTHS = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}


class OptionsError(RuntimeError):
    """An options data request that did not produce usable data."""

    def __init__(self, message: str, *, reason: str = "unavailable") -> None:
        super().__init__(message)
        self.reason = reason


def num(value: Any) -> float | None:
    """Finite float or None; booleans and junk strings are rejected."""
    if isinstance(value, bool) or value is None:
        return None
    if not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def num_or_same(value: Any) -> int | float | None:
    """Like ``num`` but keeps whole numbers as ints for tidier JSON."""
    number = num(value)
    if number is None:
        return None
    if number.is_integer() and abs(number) < 1e15:
        return int(number)
    return number


def clean_number(value: Any) -> int | float | None:
    """Public alias used by the service for row fields."""
    return num_or_same(value)


def _num(value: Any) -> float | None:
    return num(value)


def _positive(value: Any) -> float | None:
    number = num(value)
    return number if number is not None and number > 0.0 else None


def _iso_utc(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_request_symbol(raw: str) -> dict[str, Any]:
    """Canonicalise a user symbol into a provider-neutral request descriptor.

    Returns ``{symbol, cboe_symbol, crypto_currency, kind_guess, requested}``.
    Crypto bases BTC/ETH/USDC (with or without -USD / USD / USDT suffixes) map
    to Deribit currencies. US index symbols may be written ``^SPX``, ``_SPX``
    or ``SPX``; Cboe serves them from ``_SPX.json``.
    """
    if not isinstance(raw, str):
        raise ValueError("symbol must be a string")
    requested = raw.strip()
    if not requested:
        raise ValueError("symbol is required")
    upper = requested.upper().replace(" ", "")
    crypto = _CRYPTO_RE.match(upper)
    if crypto:
        base = crypto.group(1)
        return {
            "symbol": base,
            "cboe_symbol": None,
            "crypto_currency": base,
            "kind_guess": "crypto",
            "requested": requested,
        }
    if not _SYMBOL_RE.match(upper):
        raise ValueError(
            "symbol must be 1-16 characters of letters, digits, '.', '_', '-' or '^'"
        )
    if upper.startswith("^"):
        canonical = upper[1:].replace("_", "")
        cboe_symbol = "_" + canonical
        kind = "index" if canonical else "equity"
    elif upper.startswith("_"):
        canonical = upper[1:]
        cboe_symbol = "_" + canonical
        kind = "index"
    elif upper in KNOWN_INDEX_ROOTS:
        canonical = upper
        cboe_symbol = "_" + upper
        kind = "index"
    else:
        canonical = upper
        cboe_symbol = upper
        kind = "equity"
    if not canonical:
        raise ValueError("symbol is required")
    return {
        "symbol": canonical,
        "cboe_symbol": cboe_symbol,
        "crypto_currency": None,
        "kind_guess": kind,
        "requested": requested,
    }


def parse_occ_symbol(symbol: str) -> dict[str, Any] | None:
    """Parse an OCC option symbol into root/expiry/type/strike, or None.

    Example: ``AAPL270115C00335000`` -> AAPL, 2027-01-15, call, 335.0.
    Symbols outside the classic OCC layout are skipped by the Cboe parser.
    """
    if not isinstance(symbol, str):
        return None
    match = _OCC_RE.match(symbol.strip())
    if not match:
        return None
    root, yymmdd, cp, strike_digits = match.groups()
    year = 2000 + int(yymmdd[0:2])
    month = int(yymmdd[2:4])
    day = int(yymmdd[4:6])
    try:
        expiry = date(year, month, day)
    except ValueError:
        return None
    strike = int(strike_digits) / 1000.0
    if strike <= 0.0:
        return None
    return {
        "root": root,
        "expiry": expiry.isoformat(),
        "type": "call" if cp == "C" else "put",
        "strike": strike,
    }


def _parse_cboe_timestamp(raw: Any, fetched_at: str) -> str:
    if isinstance(raw, str):
        text = raw.strip()
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                parsed = datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
                return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")
            except ValueError:
                continue
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
    return fetched_at


def parse_cboe_chain(payload: Any, request: dict[str, Any], *, fetched_at: str) -> dict[str, Any]:
    """Parse Cboe's ``delayed_quotes/options/{symbol}.json`` response."""
    if not isinstance(payload, dict):
        raise OptionsError("Cboe returned an unexpected response shape", reason="parse")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise OptionsError("Cboe response has no 'data' object", reason="parse")
    options = data.get("options")
    if not isinstance(options, list):
        raise OptionsError("Cboe response has no options list", reason="parse")
    spot = _positive(data.get("current_price"))
    if spot is None:
        raise OptionsError(
            f"Cboe chain for {request['symbol']} has no usable underlying price", reason="parse"
        )

    cboe_symbol = request.get("cboe_symbol") or request["symbol"]
    records: list[dict[str, Any]] = []
    skipped = 0
    for item in options:
        if not isinstance(item, dict):
            skipped += 1
            continue
        parsed = parse_occ_symbol(item.get("option", ""))
        if parsed is None:
            skipped += 1
            continue
        iv_raw = _positive(item.get("iv"))
        iv = iv_raw if iv_raw is not None and iv_raw <= MAX_IV else None
        provider_greeks = {
            "delta": _num(item.get("delta")),
            "gamma": _num(item.get("gamma")),
            "theta": _num(item.get("theta")),
            "vega": _num(item.get("vega")),
            "rho": _num(item.get("rho")),
        }
        last = _positive(item.get("last_trade_price"))
        records.append(
            {
                "symbol": str(item.get("option")),
                "root": parsed["root"],
                "type": parsed["type"],
                "expiry": parsed["expiry"],
                "strike": parsed["strike"],
                "bid": _num(item.get("bid")),
                "bid_size": _num(item.get("bid_size")),
                "ask": _num(item.get("ask")),
                "ask_size": _num(item.get("ask_size")),
                "mid": None,
                "last": last,
                "volume": _num(item.get("volume")),
                "open_interest": _num(item.get("open_interest")),
                "iv": iv,
                "provider_greeks": provider_greeks,
                "theo": _num(item.get("theo")),
                "last_trade_time": item.get("last_trade_time") if isinstance(item.get("last_trade_time"), str) else None,
                "in_the_money": None,
                "underlying_price": None,
                "interest_rate": None,
                "contract_size": None,
            }
        )

    security_type = str(data.get("security_type") or "").strip().lower()
    if security_type == "index":
        asset_class = "index"
    elif security_type in ("etf", "fund"):
        asset_class = "etf"
    else:
        asset_class = "equity"
    iv30_raw = _positive(data.get("iv30"))
    iv30 = iv30_raw / 100.0 if iv30_raw is not None and iv30_raw <= MAX_IV * 100 else None

    notes: list[str] = [
        "Cboe delayed quotes: 15-minute delayed during US market hours; after the close these "
        "are the last disseminated values. Timestamps are treated as UTC.",
        "IV is a decimal fraction (0.24 = 24%); greeks are Cboe's own (delta/gamma per 1.00 "
        "underlying move, theta per day, vega per 1 vol point, rho per 1 rate point).",
    ]
    if skipped:
        notes.append(f"{skipped} option rows with symbols outside the OCC format were skipped.")
    return {
        "symbol": request["symbol"],
        "requested_symbol": request.get("requested") or request["symbol"],
        "provider_symbol": cboe_symbol,
        "underlying": str(data.get("symbol") or cboe_symbol),
        "underlying_price": spot,
        "asset_class": asset_class,
        "source": SOURCE_CBOE,
        "source_name": SOURCE_NAMES[SOURCE_CBOE],
        "delay": DELAY_LABELS[SOURCE_CBOE],
        "delay_minutes": 15,
        "as_of": _parse_cboe_timestamp(payload.get("timestamp"), fetched_at),
        "fetched_at": fetched_at,
        "premium_currency": "USD",
        "underlying_iv30": iv30,
        "records": records,
        "skipped": skipped,
        "notes": notes,
    }


def _parse_deribit_expiry(token: str) -> date | None:
    """Parse Deribit's ``15JAN27`` expiry token."""
    match = re.match(r"^(\d{1,2})([A-Z]{3})(\d{2})$", token.upper())
    if not match:
        return None
    day, month_name, yy = match.groups()
    month = _MONTHS.get(month_name)
    if month is None:
        return None
    try:
        return date(2000 + int(yy), month, int(day))
    except ValueError:
        return None


def _deribit_name(name: str) -> dict[str, Any] | None:
    if not isinstance(name, str):
        return None
    parts = name.split("-")
    if len(parts) != 4:
        return None
    base, expiry_token, strike_token, type_token = parts
    expiry = _parse_deribit_expiry(expiry_token)
    if expiry is None:
        return None
    try:
        strike = float(strike_token)
    except ValueError:
        return None
    kind = {"C": "call", "P": "put"}.get(type_token.upper())
    if kind is None or strike <= 0.0 or not base:
        return None
    return {"root": base, "expiry": expiry, "strike": strike, "type": kind}


def _deribit_result(payload: Any, label: str) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        raise OptionsError(f"Deribit {label} returned an unexpected response shape", reason="parse")
    error = payload.get("error")
    if isinstance(error, dict):
        message = str(error.get("message") or "request failed")
        detail = error.get("data")
        reason_text = detail.get("reason") if isinstance(detail, dict) else None
        if reason_text:
            message = f"{message}: {reason_text}"
        code = error.get("code")
        suffix = f" (code {code})" if code is not None else ""
        raise OptionsError(f"Deribit {label}: {message}{suffix}", reason="unavailable")
    result = payload.get("result")
    if not isinstance(result, list):
        raise OptionsError(f"Deribit {label} response has no result list", reason="parse")
    return [item for item in result if isinstance(item, dict)]


def parse_deribit_chain(
    book_payload: Any,
    instruments_payload: Any,
    currency: str,
    request: dict[str, Any],
    *,
    fetched_at: str,
    instrument_error: str | None = None,
) -> dict[str, Any]:
    """Parse Deribit book summary + instruments responses into one chain."""
    currency = currency.upper()
    book = _deribit_result(book_payload, f"book summary for {currency}")
    if not book:
        raise OptionsError(
            f"Deribit returned no option instruments for {currency}", reason="no_data"
        )
    instruments: dict[str, dict[str, Any]] = {}
    notes: list[str] = []
    if isinstance(instruments_payload, dict):
        try:
            for item in _deribit_result(instruments_payload, f"instruments for {currency}"):
                name = item.get("instrument_name")
                if isinstance(name, str):
                    instruments[name] = item
        except OptionsError as exc:
            instrument_error = str(exc)
    if instrument_error:
        notes.append(
            f"Deribit instruments metadata was unavailable ({instrument_error}); expiry dates, "
            "strikes and types were parsed from instrument names instead."
        )

    us_in = book_payload.get("usIn") if isinstance(book_payload, dict) else None
    if isinstance(us_in, (int, float)) and not isinstance(us_in, bool) and us_in > 0:
        as_of = _iso_utc(float(us_in) / 1_000_000.0)
    else:
        as_of = fetched_at

    records: list[dict[str, Any]] = []
    skipped = 0
    for item in book:
        name = item.get("instrument_name")
        meta = instruments.get(name) if isinstance(name, str) else None
        parsed = _deribit_name(name or "")
        if parsed is None and meta is not None:
            option_type = str(meta.get("option_type") or "").lower()
            expiry_ms = meta.get("expiration_timestamp")
            strike = _positive(meta.get("strike"))
            if (
                option_type in ("call", "put")
                and isinstance(expiry_ms, (int, float))
                and strike is not None
            ):
                parsed = {
                    "root": name.split("-")[0],
                    "expiry": datetime.fromtimestamp(float(expiry_ms) / 1000.0, tz=timezone.utc).date(),
                    "strike": strike,
                    "type": option_type,
                }
        if parsed is None:
            skipped += 1
            continue
        expiry = parsed["expiry"]
        strike = parsed["strike"]
        option_type = parsed["type"]
        base_currency = None
        quote_currency = None
        contract_size = None
        if meta is not None:
            option_type = str(meta.get("option_type") or option_type).lower()
            strike = _positive(meta.get("strike")) or strike
            expiry_ms = meta.get("expiration_timestamp")
            if isinstance(expiry_ms, (int, float)):
                expiry = datetime.fromtimestamp(float(expiry_ms) / 1000.0, tz=timezone.utc).date()
            contract_size = _positive(meta.get("contract_size"))
            base_currency = meta.get("base_currency")
            quote_currency = meta.get("quote_currency")
        iv_raw = _positive(item.get("mark_iv"))
        iv = iv_raw / 100.0 if iv_raw is not None and iv_raw <= MAX_IV * 100 else None
        underlying_price = _positive(item.get("underlying_price"))
        bid = _num(item.get("bid_price"))
        ask = _num(item.get("ask_price"))
        mid = _num(item.get("mid_price"))
        volume = _num(item.get("volume"))
        records.append(
            {
                "symbol": str(name),
                "root": parsed["root"],
                "type": option_type,
                "expiry": expiry.isoformat(),
                "strike": strike,
                "bid": bid,
                "bid_size": None,
                "ask": ask,
                "ask_size": None,
                "mid": mid,
                "last": _positive(item.get("last")),
                "volume": volume,
                "open_interest": _num(item.get("open_interest")),
                "iv": iv,
                "provider_greeks": {},
                "theo": None,
                "last_trade_time": None,
                "in_the_money": None,
                "underlying_price": underlying_price,
                "interest_rate": _num(item.get("interest_rate")),
                "contract_size": contract_size,
                "base_currency": base_currency,
                "quote_currency": quote_currency,
            }
        )

    if not records:
        raise OptionsError(
            f"Deribit returned no parseable {currency} option contracts", reason="no_data"
        )

    spots = [rec["underlying_price"] for rec in records if rec.get("underlying_price")]
    if not spots:
        raise OptionsError(
            f"Deribit book summary for {currency} has no usable underlying price", reason="parse"
        )
    spots.sort()
    spot = spots[len(spots) // 2]

    bases = Counter(
        rec.get("base_currency") or rec["root"].split("_")[0] for rec in records
    )
    quotes = Counter(
        rec.get("quote_currency") or rec["root"].split("_")[-1] for rec in records
    )
    underlying = bases.most_common(1)[0][0] or currency
    premium_currency = quotes.most_common(1)[0][0] or currency

    notes.extend(
        [
            "Deribit public API is keyless and realtime: bid/ask/last/mark prices are quoted in "
            "premium_currency (coin, e.g. BTC) and open_interest/volume are as reported by Deribit.",
            "Deribit does not publish greeks in this endpoint; delta/gamma/theta/vega/rho are "
            "computed locally from mark_iv with standard spot Black-Scholes (not Deribit's "
            "inverse-contract model), so they are indicative only.",
            "as_of comes from the response's usIn server timestamp.",
        ]
    )
    if skipped:
        notes.append(f"{skipped} Deribit rows could not be parsed and were skipped.")
    notes.append(
        "Deribit's option API accepts BTC, ETH and USDC option currencies; EUR is not an "
        "option currency there (the API rejects it with 'invalid currency')."
    )
    return {
        "symbol": request["symbol"],
        "requested_symbol": request.get("requested") or request["symbol"],
        "provider_symbol": currency,
        "underlying": underlying,
        "underlying_price": spot,
        "asset_class": "crypto",
        "source": SOURCE_DERIBIT,
        "source_name": SOURCE_NAMES[SOURCE_DERIBIT],
        "delay": DELAY_LABELS[SOURCE_DERIBIT],
        "delay_minutes": None,
        "as_of": as_of,
        "fetched_at": fetched_at,
        "premium_currency": premium_currency,
        "underlying_iv30": None,
        "records": records,
        "skipped": skipped,
        "notes": notes,
    }


def _marketdata_columns(payload: dict[str, Any]) -> tuple[list[str], int]:
    option_symbols = payload.get("optionSymbol")
    if not isinstance(option_symbols, list):
        raise OptionsError("marketdata.app response has no optionSymbol list", reason="parse")
    columns = {key: value for key, value in payload.items() if isinstance(value, list)}
    lengths = {len(value) for value in columns.values()}
    if len(lengths) != 1:
        raise OptionsError("marketdata.app response columns have mismatched lengths", reason="parse")
    return option_symbols, len(option_symbols)


def parse_marketdata_chain(
    payload: Any, request: dict[str, Any], *, fetched_at: str
) -> dict[str, Any]:
    """Parse marketdata.app's ``/v1/options/chain/{symbol}/`` column-oriented JSON."""
    if not isinstance(payload, dict):
        raise OptionsError("marketdata.app returned an unexpected response shape", reason="parse")
    status = str(payload.get("s") or "").lower()
    if status != "ok":
        errmsg = str(payload.get("errmsg") or payload.get("error") or "request failed")
        raise OptionsError(f"marketdata.app: {errmsg[:200]}", reason="unavailable")
    option_symbols, count = _marketdata_columns(payload)
    if count == 0:
        raise OptionsError(
            f"marketdata.app returned no option contracts for {request['symbol']}", reason="no_data"
        )

    def col(name: str, index: int) -> Any:
        values = payload.get(name)
        if isinstance(values, list) and index < len(values):
            return values[index]
        return None

    records: list[dict[str, Any]] = []
    skipped = 0
    updated_max = 0.0
    underlyings: list[float] = []
    for i in range(count):
        raw_symbol = option_symbols[i]
        parsed = parse_occ_symbol(raw_symbol)
        expiry = None
        if parsed is not None:
            expiry = parsed["expiry"]
            option_type = parsed["type"]
            strike = parsed["strike"]
            root = parsed["root"]
        else:
            expiry_epoch = _num(col("expiration", i))
            strike_raw = _positive(col("strike", i))
            side = str(col("side", i) or "").strip().lower()
            if expiry_epoch is None or strike_raw is None or side not in ("call", "put"):
                skipped += 1
                continue
            expiry = datetime.fromtimestamp(expiry_epoch, tz=timezone.utc).date().isoformat()
            option_type = side
            strike = strike_raw
            root = str(raw_symbol or request["symbol"])
        expiry_epoch = _num(col("expiration", i))
        if parsed is not None and expiry_epoch is not None and expiry_epoch > 0:
            expiry = datetime.fromtimestamp(expiry_epoch, tz=timezone.utc).date().isoformat()
        updated = _num(col("updated", i))
        if updated is not None and updated > updated_max:
            updated_max = updated
        underlying_price = _positive(col("underlyingPrice", i))
        if underlying_price is not None:
            underlyings.append(underlying_price)
        iv_raw = _positive(col("iv", i))
        iv = iv_raw if iv_raw is not None and iv_raw <= MAX_IV else None
        provider_greeks = {
            "delta": _num(col("delta", i)),
            "gamma": _num(col("gamma", i)),
            "theta": _num(col("theta", i)),
            "vega": _num(col("vega", i)),
            "rho": _num(col("rho", i)),
        }
        in_money = col("inTheMoney", i)
        records.append(
            {
                "symbol": str(raw_symbol),
                "root": root,
                "type": option_type,
                "expiry": expiry,
                "strike": strike,
                "bid": _num(col("bid", i)),
                "bid_size": _num(col("bidSize", i)),
                "ask": _num(col("ask", i)),
                "ask_size": _num(col("askSize", i)),
                "mid": _num(col("mid", i)),
                "last": _positive(col("last", i)),
                "volume": _num(col("volume", i)),
                "open_interest": _num(col("openInterest", i)),
                "iv": iv,
                "provider_greeks": provider_greeks,
                "theo": None,
                "last_trade_time": None,
                "in_the_money": in_money if isinstance(in_money, bool) else None,
                "underlying_price": underlying_price,
                "interest_rate": None,
                "contract_size": None,
            }
        )

    if not records:
        raise OptionsError(
            f"marketdata.app returned no parseable option contracts for {request['symbol']}",
            reason="no_data",
        )
    if not underlyings:
        raise OptionsError(
            f"marketdata.app chain for {request['symbol']} has no usable underlying price",
            reason="parse",
        )
    spot = underlyings[0]
    if updated_max > 0:
        as_of = _iso_utc(updated_max)
    else:
        as_of = fetched_at
    asset_class = "index" if request.get("kind_guess") == "index" else "equity"
    notes = [
        "marketdata.app options chain (optional key). The observed free/EOD responses carry an "
        "'updated' timestamp from the prior session; as_of is that timestamp and the delay label "
        "is 'eod'. Paid plans may be fresher — check your plan.",
        "IV is a decimal fraction; delta/gamma/theta/vega are marketdata.app's own, rho is "
        "computed locally with Black-Scholes when the provider omits it.",
    ]
    if skipped:
        notes.append(f"{skipped} marketdata.app rows could not be parsed and were skipped.")
    return {
        "symbol": request["symbol"],
        "requested_symbol": request.get("requested") or request["symbol"],
        "provider_symbol": request.get("cboe_symbol") or request["symbol"],
        "underlying": str(payload.get("underlying") or request["symbol"])
        if not isinstance(payload.get("underlying"), list)
        else request["symbol"],
        "underlying_price": spot,
        "asset_class": asset_class,
        "source": SOURCE_MARKETDATA,
        "source_name": SOURCE_NAMES[SOURCE_MARKETDATA],
        "delay": DELAY_LABELS[SOURCE_MARKETDATA],
        "delay_minutes": None,
        "as_of": as_of,
        "fetched_at": fetched_at,
        "premium_currency": "USD",
        "underlying_iv30": None,
        "records": records,
        "skipped": skipped,
        "notes": notes,
    }
