"""Provider adapters for the markets plugin (keyless crypto/FX + BYO-key equities).

Each fetch function talks to exactly one provider through an ``HttpTransport`` and returns
normalised quote/bar/rate/search records, or raises ``FetchError``. Error text names the
provider and status but never contains a request URL, so API keys in query strings cannot leak.
"""

from __future__ import annotations

import urllib.parse
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .transport import FetchError, HttpTransport
from .util import (
    as_float,
    as_int,
    iso_utc,
    parse_iso_utc,
    parse_provider_message,
    round_number,
)

# ── env names, endpoints and pacing budgets ──────────────────────────────────

ENV_FINNHUB = "EVA_FINANCE_FINNHUB_API_KEY"
ENV_TWELVE_DATA = "EVA_FINANCE_TWELVE_DATA_API_KEY"
ENV_FMP = "EVA_FINANCE_FMP_API_KEY"
ENV_ALPHA_VANTAGE = "EVA_FINANCE_ALPHA_VANTAGE_API_KEY"

COINBASE_BASE = "https://api.exchange.coinbase.com"
KRAKEN_BASE = "https://api.kraken.com"
FRANKFURTER_DEV = "https://api.frankfurter.dev"
FRANKFURTER_APP = "https://api.frankfurter.app"
FRANKFURTER_HOSTS = frozenset({"api.frankfurter.dev", "api.frankfurter.app"})
ECB_DAILY_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
BOC_USDCAD_URL = "https://www.bankofcanada.ca/valet/observations/FXUSDCAD/json"

# Simple per-provider minimum interval between requests (seconds). This is a local pacing
# budget, not quota accounting; 429 responses are still retried with Retry-After.
RATE_LIMITS: dict[str, float] = {
    "coinbase": 0.12,       # public API ~10 req/s
    "kraken": 1.05,         # public API ~1 req/s
    "frankfurter": 0.25,
    "ecb": 0.5,
    "bank_of_canada": 0.25,
    "finnhub": 1.05,        # free tier 60 calls/min
    "twelvedata": 1.0,      # free tier 8 credits/min; 429s are retried with backoff
    "fmp": 0.5,             # free tier 250 requests/day
    "alphavantage": 1.0,    # free tier 25 requests/day
}

DELAY_REALTIME = "realtime"
DELAY_EOD = "eod"

_COINBASE_GRANULARITY = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "6h": 21600, "1d": 86400}
_KRAKEN_INTERVAL = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440, "1w": 10080}
_TD_INTERVAL = {
    "1m": "1min", "5m": "5min", "15m": "15min", "30m": "30min",
    "1h": "1h", "4h": "4h", "1d": "1day", "1w": "1week", "1M": "1month",
}
_KRAKEN_BASE_ALIAS = {"BTC": "XBT", "DOGE": "XDG"}


def _quote(
    symbol: str,
    *,
    price: Any,
    currency: str,
    provider: str,
    delay: str,
    as_of: str,
    change: Any = None,
    pct_change: Any = None,
    previous_close: Any = None,
    day_high: Any = None,
    day_low: Any = None,
    volume: Any = None,
    bid: Any = None,
    ask: Any = None,
) -> dict[str, Any]:
    numeric_price = as_float(price)
    if numeric_price is None:
        raise FetchError(f"{provider}: no usable price for {symbol}", provider=provider, kind="no_data")
    quote: dict[str, Any] = {
        "symbol": symbol,
        "price": round_number(numeric_price, 8),
        "currency": currency,
        "change": round_number(change, 8),
        "pct_change": round_number(pct_change, 6),
        "previous_close": round_number(previous_close, 8),
        "day_high": round_number(day_high, 8),
        "day_low": round_number(day_low, 8),
    }
    for key, value in (("volume", volume), ("bid", bid), ("ask", ask)):
        number = as_float(value)
        if number is not None:
            quote[key] = round_number(number, 8)
    quote.update({"provider": provider, "as_of": as_of, "delay": delay, "stale": False})
    return quote


def _bar(t: str, o: Any, h: Any, l: Any, c: Any, v: Any) -> dict[str, Any]:
    return {
        "t": t,
        "o": round_number(o, 8),
        "h": round_number(h, 8),
        "l": round_number(l, 8),
        "c": round_number(c, 8),
        "v": round_number(v, 8),
    }


def _provider_error(provider: str, payload: Any, *, default: str = "request failed") -> FetchError:
    message = parse_provider_message(payload) or default
    text = message.lower()
    kind = "http"
    if "api key" in text or "apikey" in text or "token" in text and "invalid" in text:
        kind = "auth"
    if "limit" in text or "credits" in text or "requests per" in text:
        kind = "rate_limit"
    return FetchError(f"{provider}: {message}", provider=provider, kind=kind)


def _check_payload_error(provider: str, payload: Any) -> None:
    if isinstance(payload, dict):
        for key in ("Error Message", "error", "message", "Note", "Information"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                # A normal quote/bar payload never carries these keys.
                if key == "message" and ("symbol" in payload or "status" in payload
                                         or "Date" in payload or "data" in payload):
                    if payload.get("status") != "error" and "code" not in payload:
                        continue
                raise _provider_error(provider, payload)
        if payload.get("status") == "error":
            raise _provider_error(provider, payload)


# ── crypto (keyless) ───────────────────────────────────────────────────────────


def coinbase_quote(transport: HttpTransport, symbol: str, *, now: float) -> dict[str, Any]:
    url = f"{COINBASE_BASE}/products/{urllib.parse.quote(symbol, safe='-')}/ticker"
    data = transport.get_json("coinbase", url, min_interval=RATE_LIMITS["coinbase"])
    if not isinstance(data, dict):
        raise FetchError(f"coinbase: unexpected ticker response for {symbol}",
                         provider="coinbase", kind="parse")
    if "message" in data and "price" not in data:
        raise _provider_error("coinbase", data, default=f"no ticker for {symbol}")
    as_of_dt = parse_iso_utc(data.get("time"))
    as_of = iso_utc(as_of_dt.timestamp()) if as_of_dt else iso_utc(now)
    currency = symbol.split("-")[1] if "-" in symbol else "USD"
    return _quote(
        symbol,
        price=data.get("price"),
        currency=currency,
        provider="coinbase",
        delay=DELAY_REALTIME,
        as_of=as_of,
        bid=data.get("bid"),
        ask=data.get("ask"),
        volume=data.get("volume"),
    )


def kraken_pair(symbol: str) -> str:
    base, _, quote = symbol.partition("-")
    return f"{_KRAKEN_BASE_ALIAS.get(base, base)}{quote}"


def kraken_quote(transport: HttpTransport, symbol: str, *, now: float) -> dict[str, Any]:
    pair = kraken_pair(symbol)
    url = f"{KRAKEN_BASE}/0/public/Ticker?pair={urllib.parse.quote(pair, safe='')}"
    data = transport.get_json("kraken", url, min_interval=RATE_LIMITS["kraken"])
    if not isinstance(data, dict):
        raise FetchError("kraken: unexpected ticker response", provider="kraken", kind="parse")
    errors = data.get("error") or []
    if errors:
        raise FetchError(f"kraken: {'; '.join(str(e) for e in errors[:2])}",
                         provider="kraken", kind="no_data")
    result = data.get("result")
    if not isinstance(result, dict) or not result:
        raise FetchError(f"kraken: no ticker for {symbol}", provider="kraken", kind="no_data")
    ticker = next(iter(result.values()))
    if not isinstance(ticker, dict):
        raise FetchError("kraken: unexpected ticker payload", provider="kraken", kind="parse")
    last = ticker.get("c") or []
    bid = ticker.get("b") or []
    ask = ticker.get("a") or []
    volume = ticker.get("v") or []
    high = ticker.get("h") or []
    low = ticker.get("l") or []

    def pick(values: Any, index: int) -> Any:
        return values[index] if isinstance(values, list) and len(values) > index else None

    currency = symbol.split("-")[1] if "-" in symbol else "USD"
    return _quote(
        symbol,
        price=pick(last, 0),
        currency=currency,
        provider="kraken",
        delay=DELAY_REALTIME,
        as_of=iso_utc(now),
        bid=pick(bid, 0),
        ask=pick(ask, 0),
        volume=pick(volume, 1) if pick(volume, 1) is not None else pick(volume, 0),
        day_high=pick(high, 1) if pick(high, 1) is not None else pick(high, 0),
        day_low=pick(low, 1) if pick(low, 1) is not None else pick(low, 0),
    )


def coinbase_candles(transport: HttpTransport, symbol: str, interval: str,
                     *, since: float | None = None) -> list[dict[str, Any]]:
    granularity = _COINBASE_GRANULARITY.get(interval)
    if granularity is None:
        raise FetchError(f"coinbase: interval {interval} is not supported",
                         provider="coinbase", kind="unsupported")
    url = (f"{COINBASE_BASE}/products/{urllib.parse.quote(symbol, safe='-')}/candles"
           f"?granularity={granularity}")
    data = transport.get_json("coinbase", url, min_interval=RATE_LIMITS["coinbase"])
    if isinstance(data, dict):
        raise _provider_error("coinbase", data, default=f"no candles for {symbol}")
    if not isinstance(data, list):
        raise FetchError("coinbase: unexpected candles payload", provider="coinbase", kind="parse")
    bars: list[dict[str, Any]] = []
    for row in data:
        if not isinstance(row, list) or len(row) < 6:
            continue
        t = as_int(row[0])
        if t is None:
            continue
        if since is not None and t < since:
            continue
        bars.append(_bar(iso_utc(t), row[3], row[2], row[1], row[4], row[5]))
    if not bars:
        raise FetchError(f"coinbase: no candles for {symbol}", provider="coinbase", kind="no_data")
    bars.sort(key=lambda b: b["t"])
    return bars


def kraken_candles(transport: HttpTransport, symbol: str, interval: str,
                   *, since: float | None = None) -> list[dict[str, Any]]:
    minutes = _KRAKEN_INTERVAL.get(interval)
    if minutes is None:
        raise FetchError(f"kraken: interval {interval} is not supported",
                         provider="kraken", kind="unsupported")
    params: dict[str, Any] = {"pair": kraken_pair(symbol), "interval": minutes}
    if since is not None:
        params["since"] = int(since)
    url = f"{KRAKEN_BASE}/0/public/OHLC?{urllib.parse.urlencode(params)}"
    data = transport.get_json("kraken", url, min_interval=RATE_LIMITS["kraken"])
    if not isinstance(data, dict):
        raise FetchError("kraken: unexpected OHLC response", provider="kraken", kind="parse")
    errors = data.get("error") or []
    if errors:
        raise FetchError(f"kraken: {'; '.join(str(e) for e in errors[:2])}",
                         provider="kraken", kind="no_data")
    result = data.get("result")
    if not isinstance(result, dict):
        raise FetchError("kraken: unexpected OHLC payload", provider="kraken", kind="parse")
    rows: list[Any] = []
    for key, value in result.items():
        if key != "last" and isinstance(value, list):
            rows = value
            break
    bars: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 7:
            continue
        t = as_int(row[0])
        if t is None:
            continue
        if since is not None and t < since:
            continue
        # Kraken OHLC: [time, open, high, low, close, vwap, volume, count]
        bars.append(_bar(iso_utc(t), row[1], row[2], row[3], row[4], row[6]))
    if not bars:
        raise FetchError(f"kraken: no OHLC bars for {symbol}", provider="kraken", kind="no_data")
    bars.sort(key=lambda b: b["t"])
    return bars


def coinbase_products(transport: HttpTransport) -> list[dict[str, Any]]:
    data = transport.get_json("coinbase", f"{COINBASE_BASE}/products",
                              min_interval=RATE_LIMITS["coinbase"])
    if isinstance(data, dict):
        raise _provider_error("coinbase", data, default="products unavailable")
    if not isinstance(data, list):
        raise FetchError("coinbase: unexpected products payload", provider="coinbase", kind="parse")
    return [item for item in data if isinstance(item, dict)]


# ── equity quotes (BYO key) ───────────────────────────────────────────────────


def finnhub_quote(transport: HttpTransport, symbol: str, key: str, *, now: float) -> dict[str, Any]:
    query = urllib.parse.urlencode({"symbol": symbol, "token": key})
    data = transport.get_json("finnhub", f"https://finnhub.io/api/v1/quote?{query}",
                              min_interval=RATE_LIMITS["finnhub"])
    if not isinstance(data, dict):
        raise FetchError("finnhub: unexpected quote response", provider="finnhub", kind="parse")
    if data.get("error"):
        raise _provider_error("finnhub", data, default="quote error")
    price = as_float(data.get("c"))
    timestamp = as_int(data.get("t")) or 0
    if price is None or (price == 0 and timestamp == 0):
        raise FetchError(f"finnhub: no quote for {symbol}", provider="finnhub", kind="no_data")
    as_of = iso_utc(timestamp) if timestamp > 0 else iso_utc(now)
    return _quote(
        symbol,
        price=price,
        currency="USD",
        provider="finnhub",
        delay=DELAY_REALTIME,
        as_of=as_of,
        change=data.get("d"),
        pct_change=data.get("dp"),
        previous_close=data.get("pc"),
        day_high=data.get("h"),
        day_low=data.get("l"),
    )


def twelvedata_quote(transport: HttpTransport, symbol: str, key: str, *, now: float) -> dict[str, Any]:
    query = urllib.parse.urlencode({"symbol": symbol, "apikey": key})
    data = transport.get_json("twelvedata", f"https://api.twelvedata.com/quote?{query}",
                              min_interval=RATE_LIMITS["twelvedata"])
    if not isinstance(data, dict):
        raise FetchError("twelvedata: unexpected quote response", provider="twelvedata", kind="parse")
    if data.get("status") == "error" or ("code" in data and "message" in data and "close" not in data):
        raise _provider_error("twelvedata", data, default=f"no quote for {symbol}")
    price = as_float(data.get("close"))
    if price is None:
        raise FetchError(f"twelvedata: no quote for {symbol}", provider="twelvedata", kind="no_data")
    previous_close = as_float(data.get("previous_close"))
    change = as_float(data.get("change"))
    pct = as_float(data.get("percent_change"))
    if change is None and previous_close not in (None, 0):
        change = price - previous_close
    if pct is None and previous_close not in (None, 0) and change is not None:
        pct = change / previous_close * 100.0
    stamp = as_int(data.get("last_quote_at")) or as_int(data.get("timestamp"))
    as_of = iso_utc(stamp) if stamp and stamp > 0 else _td_time(data.get("datetime"), "1d", None, now)
    return _quote(
        symbol,
        price=price,
        currency=str(data.get("currency") or "USD").upper(),
        provider="twelvedata",
        delay=DELAY_REALTIME,
        as_of=as_of,
        change=change,
        pct_change=pct,
        previous_close=previous_close,
        day_high=data.get("high"),
        day_low=data.get("low"),
        volume=data.get("volume"),
    )


def fmp_quote(transport: HttpTransport, symbol: str, key: str, *, now: float) -> dict[str, Any]:
    query = urllib.parse.urlencode({"symbol": symbol, "apikey": key})
    data = transport.get_json("fmp", f"https://financialmodelingprep.com/stable/quote?{query}",
                              min_interval=RATE_LIMITS["fmp"])
    if isinstance(data, dict):
        raise _provider_error("fmp", data, default=f"no quote for {symbol}")
    if not isinstance(data, list) or not data:
        raise FetchError(f"fmp: no quote for {symbol}", provider="fmp", kind="no_data")
    item = data[0]
    if not isinstance(item, dict):
        raise FetchError("fmp: unexpected quote payload", provider="fmp", kind="parse")
    price = as_float(item.get("price"))
    if price is None:
        raise FetchError(f"fmp: no quote for {symbol}", provider="fmp", kind="no_data")
    stamp = as_int(item.get("timestamp"))
    as_of = iso_utc(stamp) if stamp and stamp > 0 else iso_utc(now)
    pct = item.get("changePercentage")
    if pct is None:
        pct = item.get("changesPercentage")
    return _quote(
        symbol,
        price=price,
        currency="USD",
        provider="fmp",
        delay=DELAY_EOD,
        as_of=as_of,
        change=item.get("change"),
        pct_change=pct,
        previous_close=item.get("previousClose"),
        day_high=item.get("dayHigh"),
        day_low=item.get("dayLow"),
        volume=item.get("volume"),
    )


def alphavantage_quote(transport: HttpTransport, symbol: str, key: str, *, now: float) -> dict[str, Any]:
    query = urllib.parse.urlencode({
        "function": "GLOBAL_QUOTE", "symbol": symbol, "apikey": key,
    })
    data = transport.get_json("alphavantage", f"https://www.alphavantage.co/query?{query}",
                              min_interval=RATE_LIMITS["alphavantage"])
    _check_payload_error("alphavantage", data)
    if not isinstance(data, dict):
        raise FetchError("alphavantage: unexpected quote response",
                         provider="alphavantage", kind="parse")
    gq = data.get("Global Quote")
    if not isinstance(gq, dict) or not gq:
        raise FetchError(f"alphavantage: no quote for {symbol}",
                         provider="alphavantage", kind="no_data")
    price = as_float(gq.get("05. price"))
    if price is None:
        raise FetchError(f"alphavantage: no quote for {symbol}",
                         provider="alphavantage", kind="no_data")
    day = parse_iso_utc(str(gq.get("07. latest trading day") or "").strip())
    as_of = iso_utc(day.timestamp()) if day else iso_utc(now)
    return _quote(
        symbol,
        price=price,
        currency="USD",
        provider="alphavantage",
        delay=DELAY_EOD,
        as_of=as_of,
        change=gq.get("09. change"),
        pct_change=gq.get("10. change percent"),
        previous_close=gq.get("08. previous close"),
        day_high=gq.get("03. high"),
        day_low=gq.get("04. low"),
        volume=gq.get("06. volume"),
    )


# ── equity history (BYO key) ──────────────────────────────────────────────────


def _td_time(raw: Any, interval: str, tz_name: str | None, now: float) -> str:
    """Twelve Data bar datetime -> UTC ISO. Daily+ dates are UTC midnight; intraday uses the
    exchange timezone reported in meta (falling back to UTC if the zone is unknown)."""
    text = str(raw or "").strip()
    if not text:
        return iso_utc(now)
    if interval in ("1d", "1w", "1M") or len(text) <= 10:
        parsed = parse_iso_utc(text[:10])
        return iso_utc(parsed.timestamp()) if parsed else iso_utc(now)
    try:
        naive = datetime.fromisoformat(text.replace(" ", "T"))
    except ValueError:
        parsed = parse_iso_utc(text)
        return iso_utc(parsed.timestamp()) if parsed else iso_utc(now)
    zone = UTC
    if tz_name:
        try:
            zone = ZoneInfo(tz_name)
        except Exception:
            zone = UTC
    if naive.tzinfo is None:
        naive = naive.replace(tzinfo=zone)
    return iso_utc(naive.astimezone(UTC).timestamp())


def twelvedata_history(transport: HttpTransport, symbol: str, interval: str,
                       outputsize: int, key: str, *, now: float) -> list[dict[str, Any]]:
    td_interval = _TD_INTERVAL.get(interval)
    if td_interval is None:
        raise FetchError(f"twelvedata: interval {interval} is not supported",
                         provider="twelvedata", kind="unsupported")
    query = urllib.parse.urlencode({
        "symbol": symbol, "interval": td_interval,
        "outputsize": max(1, min(5000, int(outputsize))), "order": "ASC", "apikey": key,
    })
    data = transport.get_json("twelvedata", f"https://api.twelvedata.com/time_series?{query}",
                              min_interval=RATE_LIMITS["twelvedata"])
    if not isinstance(data, dict):
        raise FetchError("twelvedata: unexpected time_series response",
                         provider="twelvedata", kind="parse")
    if data.get("status") == "error" or "values" not in data:
        raise _provider_error("twelvedata", data, default=f"no history for {symbol}")
    values = data.get("values")
    if not isinstance(values, list) or not values:
        raise FetchError(f"twelvedata: no history for {symbol}",
                         provider="twelvedata", kind="no_data")
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    tz_name = meta.get("exchange_timezone") if isinstance(meta.get("exchange_timezone"), str) else None
    bars: list[dict[str, Any]] = []
    for row in values:
        if not isinstance(row, dict):
            continue
        bars.append(_bar(
            _td_time(row.get("datetime"), interval, tz_name, now),
            row.get("open"), row.get("high"), row.get("low"), row.get("close"), row.get("volume"),
        ))
    if not bars:
        raise FetchError(f"twelvedata: no history for {symbol}",
                         provider="twelvedata", kind="no_data")
    bars.sort(key=lambda b: b["t"])
    return bars


def fmp_history(transport: HttpTransport, symbol: str, start: str, end: str,
                key: str) -> list[dict[str, Any]]:
    query = urllib.parse.urlencode({
        "symbol": symbol, "from": start, "to": end, "apikey": key,
    })
    data = transport.get_json(
        "fmp", f"https://financialmodelingprep.com/stable/historical-price-eod/full?{query}",
        min_interval=RATE_LIMITS["fmp"],
    )
    rows: Any = data
    if isinstance(data, dict):
        if isinstance(data.get("historical"), list):
            rows = data["historical"]
        else:
            raise _provider_error("fmp", data, default=f"no history for {symbol}")
    if not isinstance(rows, list) or not rows:
        raise FetchError(f"fmp: no history for {symbol}", provider="fmp", kind="no_data")
    bars: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        parsed = parse_iso_utc(str(row.get("date") or "").strip()[:10])
        if parsed is None:
            continue
        bars.append(_bar(iso_utc(parsed.timestamp()), row.get("open"), row.get("high"),
                         row.get("low"), row.get("close"), row.get("volume")))
    if not bars:
        raise FetchError(f"fmp: no history for {symbol}", provider="fmp", kind="no_data")
    bars.sort(key=lambda b: b["t"])
    return bars


def alphavantage_history(transport: HttpTransport, symbol: str, key: str) -> list[dict[str, Any]]:
    query = urllib.parse.urlencode({
        "function": "TIME_SERIES_DAILY", "symbol": symbol, "outputsize": "compact", "apikey": key,
    })
    data = transport.get_json("alphavantage", f"https://www.alphavantage.co/query?{query}",
                              min_interval=RATE_LIMITS["alphavantage"])
    _check_payload_error("alphavantage", data)
    if not isinstance(data, dict):
        raise FetchError("alphavantage: unexpected time series response",
                         provider="alphavantage", kind="parse")
    series = data.get("Time Series (Daily)")
    if not isinstance(series, dict) or not series:
        raise FetchError(f"alphavantage: no history for {symbol}",
                         provider="alphavantage", kind="no_data")
    bars: list[dict[str, Any]] = []
    for day, row in series.items():
        if not isinstance(row, dict):
            continue
        parsed = parse_iso_utc(str(day).strip()[:10])
        if parsed is None:
            continue
        bars.append(_bar(iso_utc(parsed.timestamp()), row.get("1. open"), row.get("2. high"),
                         row.get("3. low"), row.get("4. close"), row.get("5. volume")))
    if not bars:
        raise FetchError(f"alphavantage: no history for {symbol}",
                         provider="alphavantage", kind="no_data")
    bars.sort(key=lambda b: b["t"])
    return bars


def resample_daily_bars(bars: list[dict[str, Any]], period: str) -> list[dict[str, Any]]:
    """Aggregate ascending daily bars into weekly (ISO Monday) or monthly (day 1) bars."""
    groups: list[tuple[tuple[int, int], list[dict[str, Any]]]] = []
    current_key: tuple[int, int] | None = None
    bucket: list[dict[str, Any]] = []
    fallback_periods: list[tuple[int, int]] = []
    for bar in bars:
        parsed = parse_iso_utc(bar.get("t"))
        if parsed is None:
            continue
        d = parsed.date()
        if period == "1w":
            iso = d.isocalendar()
            key = (iso[0], iso[1])
        else:
            key = (d.year, d.month)
        if key != current_key:
            if bucket:
                groups.append((current_key, bucket))  # type: ignore[arg-type]
            current_key = key
            bucket = []
            fallback_periods.append(key)
        bucket.append(bar)
    if bucket and current_key is not None:
        groups.append((current_key, bucket))

    out: list[dict[str, Any]] = []
    for key, rows in groups:
        if not rows:
            continue
        if period == "1w":
            monday = date.fromisocalendar(key[0], key[1], 1)
            start = datetime(monday.year, monday.month, monday.day, tzinfo=UTC)
        else:
            start = datetime(key[0], key[1], 1, tzinfo=UTC)
        volumes = [as_float(r.get("v")) for r in rows]
        volume = round_number(sum(v for v in volumes if v is not None), 8) if all(
            v is not None for v in volumes
        ) else None
        highs = [as_float(r.get("h")) for r in rows]
        lows = [as_float(r.get("l")) for r in rows]
        out.append({
            "t": iso_utc(start.timestamp()),
            "o": round_number(rows[0].get("o"), 8),
            "h": round_number(max((h for h in highs if h is not None), default=None), 8),
            "l": round_number(min((l for l in lows if l is not None), default=None), 8),
            "c": round_number(rows[-1].get("c"), 8),
            "v": volume,
        })
    return out


# ── equity search (BYO key) ────────────────────────────────────────────────────


def _classify_instrument(raw: Any) -> str:
    text = str(raw or "").lower()
    if "etf" in text or "etp" in text or "exchange traded" in text:
        return "etf"
    if "index" in text:
        return "index"
    return "equity"


def twelvedata_search(transport: HttpTransport, query: str, key: str) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({"symbol": query, "outputsize": 25, "apikey": key})
    data = transport.get_json("twelvedata",
                              f"https://api.twelvedata.com/symbol_search?{params}",
                              min_interval=RATE_LIMITS["twelvedata"])
    if not isinstance(data, dict):
        raise FetchError("twelvedata: unexpected symbol_search response",
                         provider="twelvedata", kind="parse")
    if data.get("status") == "error" or not isinstance(data.get("data"), list):
        raise _provider_error("twelvedata", data, default=f"no matches for {query}")
    results: list[dict[str, Any]] = []
    for item in data["data"]:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "").strip()
        if not symbol:
            continue
        record: dict[str, Any] = {
            "symbol": symbol,
            "name": str(item.get("instrument_name") or symbol),
            "exchange": str(item.get("exchange") or ""),
            "asset_class": _classify_instrument(item.get("instrument_type")),
        }
        currency = item.get("currency")
        if isinstance(currency, str) and currency.strip():
            record["currency"] = currency.strip().upper()
        results.append(record)
    return results


def finnhub_search(transport: HttpTransport, query: str, key: str) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({"q": query, "token": key})
    data = transport.get_json("finnhub", f"https://finnhub.io/api/v1/search?{params}",
                              min_interval=RATE_LIMITS["finnhub"])
    if not isinstance(data, dict):
        raise FetchError("finnhub: unexpected search response", provider="finnhub", kind="parse")
    if data.get("error"):
        raise _provider_error("finnhub", data, default=f"no matches for {query}")
    rows = data.get("result")
    if not isinstance(rows, list):
        raise FetchError(f"finnhub: no matches for {query}", provider="finnhub", kind="no_data")
    results: list[dict[str, Any]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "").strip()
        if not symbol:
            continue
        results.append({
            "symbol": symbol,
            "name": str(item.get("description") or symbol),
            "exchange": "",
            "asset_class": _classify_instrument(item.get("type")),
        })
    return results


def fmp_search(transport: HttpTransport, query: str, key: str) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({"query": query, "limit": 25, "apikey": key})
    data = transport.get_json("fmp", f"https://financialmodelingprep.com/stable/search-symbol?{params}",
                              min_interval=RATE_LIMITS["fmp"])
    if isinstance(data, dict):
        raise _provider_error("fmp", data, default=f"no matches for {query}")
    if not isinstance(data, list):
        raise FetchError("fmp: unexpected search response", provider="fmp", kind="parse")
    results: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "").strip()
        if not symbol:
            continue
        record: dict[str, Any] = {
            "symbol": symbol,
            "name": str(item.get("name") or symbol),
            "exchange": str(item.get("exchange") or item.get("exchangeFullName") or ""),
            # FMP's search-symbol rows do not carry an instrument type.
            "asset_class": "equity",
        }
        currency = item.get("currency")
        if isinstance(currency, str) and currency.strip():
            record["currency"] = currency.strip().upper()
        results.append(record)
    return results


# ── FX (keyless) ───────────────────────────────────────────────────────────────


def frankfurter_rate(transport: HttpTransport, base: str, quote: str,
                     date_str: str | None) -> dict[str, Any]:
    if date_str:
        dev_url = (f"{FRANKFURTER_DEV}/v1/{date_str}?base={urllib.parse.quote(base)}"
                   f"&symbols={urllib.parse.quote(quote)}")
        app_url = (f"{FRANKFURTER_APP}/{date_str}?from={urllib.parse.quote(base)}"
                   f"&to={urllib.parse.quote(quote)}")
    else:
        dev_url = (f"{FRANKFURTER_DEV}/v1/latest?base={urllib.parse.quote(base)}"
                   f"&symbols={urllib.parse.quote(quote)}")
        app_url = (f"{FRANKFURTER_APP}/latest?from={urllib.parse.quote(base)}"
                   f"&to={urllib.parse.quote(quote)}")
    errors: list[str] = []
    data: Any = None
    for url in (dev_url, app_url):
        try:
            data = transport.get_json("frankfurter", url,
                                      min_interval=RATE_LIMITS["frankfurter"],
                                      allowed_hosts=FRANKFURTER_HOSTS)
            break
        except FetchError as exc:
            errors.append(str(exc))
    if data is None:
        raise FetchError("frankfurter: " + "; ".join(errors[-2:]), provider="frankfurter",
                         kind="http")
    if not isinstance(data, dict):
        raise FetchError("frankfurter: unexpected response", provider="frankfurter", kind="parse")
    rates = data.get("rates")
    rate = as_float(rates.get(quote)) if isinstance(rates, dict) else None
    if rate is None or rate <= 0:
        raise FetchError(f"frankfurter: no rate for {base}/{quote}",
                         provider="frankfurter", kind="no_data")
    resolved_date = str(data.get("date") or date_str or "").strip()[:10]
    return {"rate": rate, "date": resolved_date, "provider": "frankfurter", "delay": "eod"}


def ecb_rate(transport: HttpTransport, base: str, quote: str) -> dict[str, Any]:
    text = transport.get_text("ecb", ECB_DAILY_URL, min_interval=RATE_LIMITS["ecb"])
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise FetchError("ecb: daily reference XML could not be parsed",
                         provider="ecb", kind="parse") from exc
    rates: dict[str, float] = {"EUR": 1.0}
    reference_date = ""
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""
        if tag != "Cube":
            continue
        time_attr = element.attrib.get("time")
        if time_attr:
            reference_date = time_attr.strip()
        currency = element.attrib.get("currency")
        rate_value = element.attrib.get("rate")
        if currency and rate_value:
            parsed = as_float(rate_value)
            if parsed is not None and parsed > 0:
                rates[currency.upper()] = parsed
    if base not in rates or quote not in rates:
        raise FetchError(f"ecb: no daily reference rate for {base}/{quote}",
                         provider="ecb", kind="no_data")
    rate = rates[quote] / rates[base]
    return {"rate": rate, "date": reference_date, "provider": "ecb", "delay": "eod"}


def boc_rate(transport: HttpTransport, base: str, quote: str,
             date_str: str | None) -> dict[str, Any]:
    if {base, quote} != {"USD", "CAD"}:
        raise FetchError(f"bank_of_canada: only USD/CAD is published, not {base}/{quote}",
                         provider="bank_of_canada", kind="no_data")
    params: dict[str, Any] = {}
    if date_str:
        params = {"start_date": date_str, "end_date": date_str}
    url = BOC_USDCAD_URL + ("?" + urllib.parse.urlencode(params) if params else "")
    data = transport.get_json("bank_of_canada", url, min_interval=RATE_LIMITS["bank_of_canada"])
    if not isinstance(data, dict):
        raise FetchError("bank_of_canada: unexpected response", provider="bank_of_canada",
                         kind="parse")
    observations = data.get("observations")
    if not isinstance(observations, list) or not observations:
        raise FetchError(f"bank_of_canada: no observation for {base}/{quote} on {date_str}",
                         provider="bank_of_canada", kind="no_data")
    chosen: dict[str, Any] | None = None
    for obs in reversed(observations):
        if not isinstance(obs, dict):
            continue
        row = obs.get("FXUSDCAD")
        value = as_float(row.get("v")) if isinstance(row, dict) else None
        if value is not None and value > 0:
            chosen = {"date": str(obs.get("d") or "").strip()[:10], "value": value}
            break
    if chosen is None:
        raise FetchError(f"bank_of_canada: no usable observation for {base}/{quote}",
                         provider="bank_of_canada", kind="no_data")
    rate = chosen["value"] if base == "USD" else 1.0 / chosen["value"]
    return {"rate": rate, "date": chosen["date"], "provider": "bank_of_canada", "delay": "eod"}
