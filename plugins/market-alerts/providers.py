"""Provider adapters for market-alerts (keyless crypto/FX + BYO-key equities).

Every request goes through Eva's ``services.http.request`` (which applies the profile's
network policy and public-address checks); a ``services.policy.check_fetch`` pre-check adds
the same refusal as an explicit error. There is no urllib fallback and no other network
path.

Keyless:
* crypto quotes — Coinbase Exchange ``/products/{pair}/ticker``, Kraken ``Ticker`` fallback;
  crypto candles — Coinbase ``/products/{pair}/candles`` (300 recent bars), Kraken ``OHLC``
  fallback (up to 720 bars; supports 4h and 1w);
* FX quotes — Frankfurter (``api.frankfurter.dev``, fallback ``api.frankfurter.app``), then
  the ECB daily reference XML.

BYO free key (read from ``services.secrets``, sent only as a query parameter):
* equities — Finnhub, Twelve Data, FMP and Alpha Vantage quotes; Twelve Data / FMP /
  Alpha Vantage daily (and Twelve Data intraday/weekly/monthly) history.

Errors name the provider and HTTP status but never a request URL, so an API key in a query
string cannot leak; any configured key is also scrubbed from provider text.
"""

from __future__ import annotations

import json
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from hermes_sdk import HttpError

from .util import as_float, as_int, iso_utc, parse_iso_utc, round_number

USER_AGENT = (
    "EvaMarketAlerts/0.1 (market-alerts Eva plugin; "
    "+https://github.com/AkitaLabsInc/eva-market)"
)
DEFAULT_TIMEOUT = 20.0
MAX_BODY_BYTES = 8 * 1024 * 1024

ENV_FINNHUB = "EVA_FINANCE_FINNHUB_API_KEY"
ENV_TWELVE_DATA = "EVA_FINANCE_TWELVE_DATA_API_KEY"
ENV_FMP = "EVA_FINANCE_FMP_API_KEY"
ENV_ALPHA_VANTAGE = "EVA_FINANCE_ALPHA_VANTAGE_API_KEY"
EQUITY_KEY_ENVS = (ENV_FINNHUB, ENV_TWELVE_DATA, ENV_FMP, ENV_ALPHA_VANTAGE)

COINBASE_BASE = "https://api.exchange.coinbase.com"
KRAKEN_BASE = "https://api.kraken.com"
FRANKFURTER_DEV = "https://api.frankfurter.dev"
FRANKFURTER_APP = "https://api.frankfurter.app"
ECB_DAILY_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"

#: Coinbase candle granularity (seconds) by canonical interval.
COINBASE_GRANULARITY: dict[str, int] = {
    "1m": 60, "5m": 300, "15m": 900, "1h": 3600, "6h": 21600, "1d": 86400,
}
#: Kraken OHLC interval (minutes) by canonical interval.
KRAKEN_INTERVAL: dict[str, int] = {
    "1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440, "1w": 10080,
}
TWELVEDATA_INTERVAL: dict[str, str] = {
    "1m": "1min", "5m": "5min", "15m": "15min", "30m": "30min",
    "1h": "1h", "4h": "4h", "1d": "1day", "1w": "1week", "1mo": "1month",
}
_KRAKEN_BASE_ALIAS = {"BTC": "XBT", "DOGE": "XDG"}


class FetchError(RuntimeError):
    """One provider request that did not produce usable data."""

    def __init__(
        self,
        message: str,
        *,
        provider: str = "",
        status: int | None = None,
        kind: str = "error",
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.status = status
        # network | http | auth | rate_limit | blocked | parse | no_data | unsupported
        self.kind = kind


# ── HTTP through services.http only ────────────────────────────────────────────


def _clip(text: str, limit: int = 180) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _redactor(services: Any, key: str | None):
    redaction = getattr(services, "redaction", None) if services is not None else None

    def redact(text: str) -> str:
        out = str(text)
        if key:
            out = out.replace(key, "***")
        if redaction is not None:
            try:
                out = str(redaction.redact(out))
            except Exception:
                pass
        return out

    return redact


def parse_provider_message(payload: Any, limit: int = 160) -> str:
    """Best-effort error text from a provider's JSON error payload."""
    if isinstance(payload, dict):
        for key in ("Error Message", "error", "message", "Note", "Information", "detail"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value, limit)
            if isinstance(value, list) and value:
                return _clip("; ".join(str(item) for item in value[:2]), limit)
        if isinstance(payload.get("errors"), list) and payload["errors"]:
            return _clip("; ".join(str(item) for item in payload["errors"][:2]), limit)
    if isinstance(payload, str):
        return _clip(payload, limit)
    return ""


def http_get(
    services: Any,
    url: str,
    *,
    provider: str,
    timeout: float = DEFAULT_TIMEOUT,
    accept: str = "application/json",
    key: str | None = None,
) -> bytes:
    """GET *url* via ``services.http.request`` and return the body of a 2xx response."""
    redact = _redactor(services, key)
    policy = getattr(services, "policy", None) if services is not None else None
    if policy is not None:
        try:
            refusal = policy.check_fetch(url)
        except Exception as exc:  # noqa: BLE001 - policy failure blocks by default
            raise FetchError(
                f"{provider}: network policy check failed ({type(exc).__name__})",
                provider=provider,
                kind="blocked",
            ) from exc
        if refusal:
            raise FetchError(
                f"{provider}: blocked by host policy: {redact(_clip(str(refusal), 120))}",
                provider=provider,
                kind="blocked",
            )
    http = None
    if services is not None:
        try:
            http = getattr(services, "http", None)
        except Exception:  # noqa: BLE001 - a guarded host service counts as unavailable
            http = None
    if http is None:
        raise FetchError(
            "network access is unavailable: this host did not provide services.http",
            provider=provider,
            kind="refused",
        )
    headers = {"User-Agent": USER_AGENT, "Accept": accept}
    try:
        response = http.request("GET", url, headers=headers, timeout=float(timeout))
    except HttpError as exc:
        reason = getattr(exc, "reason", "failed")
        kind = "blocked" if reason == "refused" else "network"
        detail = redact(_clip(str(exc) or "request failed", 160))
        raise FetchError(f"{provider}: {detail}", provider=provider, kind=kind) from exc
    except Exception as exc:  # noqa: BLE001 - host transport failure
        raise FetchError(
            f"{provider}: request failed ({type(exc).__name__})",
            provider=provider,
            kind="network",
        ) from exc
    status = int(getattr(response, "status", 0) or 0)
    body = bytes(getattr(response, "body", b"") or b"")
    if len(body) > MAX_BODY_BYTES:
        raise FetchError(
            f"{provider}: response exceeds the {MAX_BODY_BYTES // (1024 * 1024)} MiB limit",
            provider=provider,
            kind="http",
        )
    if 200 <= status < 300:
        return body
    detail = ""
    text = body.decode("utf-8", "replace") if body else ""
    if text:
        try:
            detail = parse_provider_message(json.loads(text))
        except (ValueError, TypeError):
            detail = ""
        if not detail:
            detail = _clip(text, 140)
    detail = redact(detail)
    if status in (401, 403):
        kind = "auth"
    elif status == 429:
        kind = "rate_limit"
    elif status == 404:
        kind = "no_data"
    else:
        kind = "http"
    suffix = f": {detail}" if detail else ""
    raise FetchError(
        f"{provider}: HTTP {status}{suffix}", provider=provider, status=status, kind=kind
    )


def _get_json(
    services: Any,
    url: str,
    *,
    provider: str,
    timeout: float = DEFAULT_TIMEOUT,
    key: str | None = None,
) -> Any:
    body = http_get(services, url, provider=provider, timeout=timeout, key=key)
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise FetchError(
            f"{provider}: response was not valid JSON", provider=provider, kind="parse"
        ) from exc


def _get_text(
    services: Any,
    url: str,
    *,
    provider: str,
    timeout: float = DEFAULT_TIMEOUT,
    accept: str = "application/xml, text/xml, */*;q=0.8",
    key: str | None = None,
) -> str:
    body = http_get(services, url, provider=provider, timeout=timeout, accept=accept, key=key)
    return body.decode("utf-8", "replace")


# ── payload helpers ────────────────────────────────────────────────────────────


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
    week52_high: Any = None,
    week52_low: Any = None,
) -> dict[str, Any]:
    numeric_price = as_float(price)
    if numeric_price is None or numeric_price <= 0:
        raise FetchError(
            f"{provider}: no usable price for {symbol}", provider=provider, kind="no_data"
        )
    return {
        "symbol": symbol,
        "price": round_number(numeric_price, 8),
        "currency": currency,
        "change": round_number(change, 8),
        "pct_change": round_number(pct_change, 6),
        "previous_close": round_number(previous_close, 8),
        "day_high": round_number(day_high, 8),
        "day_low": round_number(day_low, 8),
        "volume": round_number(volume, 8),
        "bid": round_number(bid, 8),
        "ask": round_number(ask, 8),
        "week52_high": round_number(week52_high, 8),
        "week52_low": round_number(week52_low, 8),
        "provider": provider,
        "as_of": as_of,
        "delay": delay,
    }


def _bar(t: str, o: Any, h: Any, l: Any, c: Any, v: Any) -> dict[str, Any] | None:
    close = as_float(c)
    if close is None:
        return None
    return {
        "t": t,
        "o": round_number(o, 8),
        "h": round_number(h, 8),
        "l": round_number(l, 8),
        "c": round_number(close, 8),
        "v": round_number(v, 8),
    }


def _provider_error(provider: str, payload: Any, *, default: str = "request failed") -> FetchError:
    message = parse_provider_message(payload) or default
    text = message.lower()
    kind = "http"
    if "api key" in text or "apikey" in text or "apikey" in text.replace(" ", "") or (
        "token" in text and "invalid" in text
    ) or "invalid" in text and "key" in text:
        kind = "auth"
    if "limit" in text or "credits" in text or "requests per" in text or "rate" in text:
        kind = "rate_limit"
    return FetchError(f"{provider}: {message}", provider=provider, kind=kind)


def _check_payload_error(provider: str, payload: Any) -> None:
    if isinstance(payload, dict):
        for key in ("Error Message", "error", "message", "Note", "Information"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                if key == "message" and (
                    "symbol" in payload or "status" in payload or "Date" in payload
                    or "data" in payload
                ):
                    if payload.get("status") != "error" and "code" not in payload:
                        continue
                raise _provider_error(provider, payload)
        if payload.get("status") == "error":
            raise _provider_error(provider, payload)


def _now_iso(now: float) -> str:
    return iso_utc(now)


# ── crypto quotes (keyless) ────────────────────────────────────────────────────


def coinbase_quote(
    services: Any, symbol: str, *, now: float, timeout: float = DEFAULT_TIMEOUT
) -> dict[str, Any]:
    url = f"{COINBASE_BASE}/products/{urllib.parse.quote(symbol, safe='-')}/ticker"
    data = _get_json(services, url, provider="coinbase", timeout=timeout)
    if not isinstance(data, dict):
        raise FetchError(
            f"coinbase: unexpected ticker response for {symbol}",
            provider="coinbase",
            kind="parse",
        )
    if "message" in data and "price" not in data:
        raise _provider_error("coinbase", data, default=f"no ticker for {symbol}")
    as_of_dt = parse_iso_utc(data.get("time"))
    as_of = iso_utc(as_of_dt.timestamp()) if as_of_dt else _now_iso(now)
    currency = symbol.split("-")[1] if "-" in symbol else "USD"
    return _quote(
        symbol,
        price=data.get("price"),
        currency=currency,
        provider="coinbase",
        delay="realtime",
        as_of=as_of,
        bid=data.get("bid"),
        ask=data.get("ask"),
        volume=data.get("volume"),
    )


def kraken_pair(symbol: str) -> str:
    base, _, quote = symbol.partition("-")
    return f"{_KRAKEN_BASE_ALIAS.get(base, base)}{quote}"


def kraken_quote(
    services: Any, symbol: str, *, now: float, timeout: float = DEFAULT_TIMEOUT
) -> dict[str, Any]:
    pair = kraken_pair(symbol)
    url = f"{KRAKEN_BASE}/0/public/Ticker?pair={urllib.parse.quote(pair, safe='')}"
    data = _get_json(services, url, provider="kraken", timeout=timeout)
    if not isinstance(data, dict):
        raise FetchError("kraken: unexpected ticker response", provider="kraken", kind="parse")
    errors = data.get("error") or []
    if errors:
        raise FetchError(
            f"kraken: {'; '.join(str(e) for e in errors[:2])}", provider="kraken", kind="no_data"
        )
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

    price = as_float(pick(last, 0))
    open_price = as_float(ticker.get("o"))
    change = None
    pct_change = None
    if price is not None and open_price is not None and open_price > 0:
        change = price - open_price
        pct_change = change / open_price * 100.0
    currency = symbol.split("-")[1] if "-" in symbol else "USD"
    return _quote(
        symbol,
        price=price,
        currency=currency,
        provider="kraken",
        delay="realtime",
        as_of=_now_iso(now),
        change=change,
        pct_change=pct_change,
        previous_close=open_price,
        bid=pick(bid, 0),
        ask=pick(ask, 0),
        volume=pick(volume, 1) if pick(volume, 1) is not None else pick(volume, 0),
        day_high=pick(high, 1) if pick(high, 1) is not None else pick(high, 0),
        day_low=pick(low, 1) if pick(low, 1) is not None else pick(low, 0),
    )


# ── equity quotes (BYO key) ────────────────────────────────────────────────────


def finnhub_quote(
    services: Any, symbol: str, key: str, *, now: float, timeout: float = DEFAULT_TIMEOUT
) -> dict[str, Any]:
    query = urllib.parse.urlencode({"symbol": symbol, "token": key})
    url = f"https://finnhub.io/api/v1/quote?{query}"
    data = _get_json(services, url, provider="finnhub", timeout=timeout, key=key)
    if not isinstance(data, dict):
        raise FetchError("finnhub: unexpected quote response", provider="finnhub", kind="parse")
    _check_payload_error("finnhub", data)
    if data.get("error"):
        raise _provider_error("finnhub", data, default="quote error")
    price = as_float(data.get("c"))
    timestamp = as_int(data.get("t")) or 0
    if price is None or (price == 0 and timestamp == 0):
        raise FetchError(f"finnhub: no quote for {symbol}", provider="finnhub", kind="no_data")
    as_of = iso_utc(timestamp) if timestamp > 0 else _now_iso(now)
    return _quote(
        symbol,
        price=price,
        currency="USD",
        provider="finnhub",
        delay="realtime",
        as_of=as_of,
        change=data.get("d"),
        pct_change=data.get("dp"),
        previous_close=data.get("pc"),
        day_high=data.get("h"),
        day_low=data.get("l"),
    )


def twelvedata_quote(
    services: Any, symbol: str, key: str, *, now: float, timeout: float = DEFAULT_TIMEOUT
) -> dict[str, Any]:
    query = urllib.parse.urlencode({"symbol": symbol, "apikey": key})
    url = f"https://api.twelvedata.com/quote?{query}"
    data = _get_json(services, url, provider="twelvedata", timeout=timeout, key=key)
    if not isinstance(data, dict):
        raise FetchError(
            "twelvedata: unexpected quote response", provider="twelvedata", kind="parse"
        )
    if data.get("status") == "error" or (
        "code" in data and "message" in data and "close" not in data
    ):
        raise _provider_error("twelvedata", data, default=f"no quote for {symbol}")
    price = as_float(data.get("close"))
    if price is None:
        raise FetchError(
            f"twelvedata: no quote for {symbol}", provider="twelvedata", kind="no_data"
        )
    previous_close = as_float(data.get("previous_close"))
    change = as_float(data.get("change"))
    pct = as_float(data.get("percent_change"))
    if change is None and previous_close not in (None, 0):
        change = price - previous_close
    if pct is None and previous_close not in (None, 0) and change is not None:
        pct = change / previous_close * 100.0
    stamp = as_int(data.get("last_quote_at")) or as_int(data.get("timestamp"))
    as_of = iso_utc(stamp) if stamp and stamp > 0 else _now_iso(now)
    week = data.get("fifty_two_week") if isinstance(data.get("fifty_two_week"), dict) else {}
    return _quote(
        symbol,
        price=price,
        currency=str(data.get("currency") or "USD").upper(),
        provider="twelvedata",
        delay="realtime",
        as_of=as_of,
        change=change,
        pct_change=pct,
        previous_close=previous_close,
        day_high=data.get("high"),
        day_low=data.get("low"),
        volume=data.get("volume"),
        week52_high=week.get("high"),
        week52_low=week.get("low"),
    )


def fmp_quote(
    services: Any, symbol: str, key: str, *, now: float, timeout: float = DEFAULT_TIMEOUT
) -> dict[str, Any]:
    query = urllib.parse.urlencode({"symbol": symbol, "apikey": key})
    url = f"https://financialmodelingprep.com/stable/quote?{query}"
    data = _get_json(services, url, provider="fmp", timeout=timeout, key=key)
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
    as_of = iso_utc(stamp) if stamp and stamp > 0 else _now_iso(now)
    pct = item.get("changePercentage")
    if pct is None:
        pct = item.get("changesPercentage")
    return _quote(
        symbol,
        price=price,
        currency="USD",
        provider="fmp",
        delay="eod",
        as_of=as_of,
        change=item.get("change"),
        pct_change=pct,
        previous_close=item.get("previousClose"),
        day_high=item.get("dayHigh"),
        day_low=item.get("dayLow"),
        volume=item.get("volume"),
        week52_high=item.get("yearHigh"),
        week52_low=item.get("yearLow"),
    )


def alphavantage_quote(
    services: Any, symbol: str, key: str, *, now: float, timeout: float = DEFAULT_TIMEOUT
) -> dict[str, Any]:
    query = urllib.parse.urlencode(
        {"function": "GLOBAL_QUOTE", "symbol": symbol, "apikey": key}
    )
    url = f"https://www.alphavantage.co/query?{query}"
    data = _get_json(services, url, provider="alphavantage", timeout=timeout, key=key)
    _check_payload_error("alphavantage", data)
    if not isinstance(data, dict):
        raise FetchError(
            "alphavantage: unexpected quote response", provider="alphavantage", kind="parse"
        )
    gq = data.get("Global Quote")
    if not isinstance(gq, dict) or not gq:
        raise FetchError(
            f"alphavantage: no quote for {symbol}", provider="alphavantage", kind="no_data"
        )
    price = as_float(gq.get("05. price"))
    if price is None:
        raise FetchError(
            f"alphavantage: no quote for {symbol}", provider="alphavantage", kind="no_data"
        )
    day = parse_iso_utc(str(gq.get("07. latest trading day") or "").strip())
    as_of = iso_utc(day.timestamp()) if day else _now_iso(now)
    return _quote(
        symbol,
        price=price,
        currency="USD",
        provider="alphavantage",
        delay="eod",
        as_of=as_of,
        change=gq.get("09. change"),
        pct_change=gq.get("10. change percent"),
        previous_close=gq.get("08. previous close"),
        day_high=gq.get("03. high"),
        day_low=gq.get("04. low"),
        volume=gq.get("06. volume"),
    )


# ── FX quotes (keyless, daily reference rates) ─────────────────────────────────


def frankfurter_rate(
    services: Any, base: str, quote: str, *, timeout: float = DEFAULT_TIMEOUT
) -> dict[str, Any]:
    dev_url = (
        f"{FRANKFURTER_DEV}/v1/latest?base={urllib.parse.quote(base)}"
        f"&symbols={urllib.parse.quote(quote)}"
    )
    app_url = (
        f"{FRANKFURTER_APP}/latest?from={urllib.parse.quote(base)}"
        f"&to={urllib.parse.quote(quote)}"
    )
    errors: list[str] = []
    data: Any = None
    for url in (dev_url, app_url):
        try:
            data = _get_json(services, url, provider="frankfurter", timeout=timeout)
            break
        except FetchError as exc:
            errors.append(str(exc))
    if data is None:
        raise FetchError(
            "frankfurter: " + "; ".join(errors[-2:]), provider="frankfurter", kind="http"
        )
    if not isinstance(data, dict):
        raise FetchError("frankfurter: unexpected response", provider="frankfurter", kind="parse")
    rates = data.get("rates")
    rate = as_float(rates.get(quote)) if isinstance(rates, dict) else None
    if rate is None or rate <= 0:
        raise FetchError(
            f"frankfurter: no rate for {base}/{quote}", provider="frankfurter", kind="no_data"
        )
    return {
        "rate": rate,
        "date": str(data.get("date") or "").strip()[:10],
        "provider": "frankfurter",
    }


def ecb_rate(
    services: Any, base: str, quote: str, *, timeout: float = DEFAULT_TIMEOUT
) -> dict[str, Any]:
    text = _get_text(services, ECB_DAILY_URL, provider="ecb", timeout=timeout)
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise FetchError(
            "ecb: daily reference XML could not be parsed", provider="ecb", kind="parse"
        ) from exc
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
        raise FetchError(
            f"ecb: no daily reference rate for {base}/{quote}", provider="ecb", kind="no_data"
        )
    return {
        "rate": rates[quote] / rates[base],
        "date": reference_date,
        "provider": "ecb",
    }


# ── crypto history (keyless) ───────────────────────────────────────────────────


def coinbase_candles(
    services: Any,
    symbol: str,
    interval: str,
    *,
    since: float | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> list[dict[str, Any]]:
    granularity = COINBASE_GRANULARITY.get(interval)
    if granularity is None:
        raise FetchError(
            f"coinbase: interval {interval} is not supported",
            provider="coinbase",
            kind="unsupported",
        )
    url = (
        f"{COINBASE_BASE}/products/{urllib.parse.quote(symbol, safe='-')}/candles"
        f"?granularity={granularity}"
    )
    data = _get_json(services, url, provider="coinbase", timeout=timeout)
    if isinstance(data, dict):
        raise _provider_error("coinbase", data, default=f"no candles for {symbol}")
    if not isinstance(data, list):
        raise FetchError(
            "coinbase: unexpected candles payload", provider="coinbase", kind="parse"
        )
    bars: list[dict[str, Any]] = []
    for row in data:
        if not isinstance(row, list) or len(row) < 5:
            continue
        stamp = as_int(row[0])
        if stamp is None:
            continue
        if since is not None and stamp < since:
            continue
        # Coinbase candle: [time, low, high, open, close, volume]
        bar = _bar(
            iso_utc(stamp),
            row[3],
            row[2],
            row[1],
            row[4],
            row[5] if len(row) > 5 else None,
        )
        if bar is not None:
            bars.append(bar)
    if not bars:
        raise FetchError(
            f"coinbase: no candles for {symbol} at {interval}", provider="coinbase", kind="no_data"
        )
    bars.sort(key=lambda item: item["t"])
    return bars


def kraken_candles(
    services: Any,
    symbol: str,
    interval: str,
    *,
    since: float | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> list[dict[str, Any]]:
    minutes = KRAKEN_INTERVAL.get(interval)
    if minutes is None:
        raise FetchError(
            f"kraken: interval {interval} is not supported", provider="kraken", kind="unsupported"
        )
    params: dict[str, Any] = {"pair": kraken_pair(symbol), "interval": minutes}
    if since is not None:
        params["since"] = int(since)
    url = f"{KRAKEN_BASE}/0/public/OHLC?{urllib.parse.urlencode(params)}"
    data = _get_json(services, url, provider="kraken", timeout=timeout)
    if not isinstance(data, dict):
        raise FetchError("kraken: unexpected OHLC response", provider="kraken", kind="parse")
    errors = data.get("error") or []
    if errors:
        raise FetchError(
            f"kraken: {'; '.join(str(e) for e in errors[:2])}", provider="kraken", kind="no_data"
        )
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
        stamp = as_int(row[0])
        if stamp is None:
            continue
        if since is not None and stamp < since:
            continue
        # Kraken OHLC: [time, open, high, low, close, vwap, volume, count]
        bar = _bar(iso_utc(stamp), row[1], row[2], row[3], row[4], row[6])
        if bar is not None:
            bars.append(bar)
    if not bars:
        raise FetchError(
            f"kraken: no OHLC bars for {symbol} at {interval}", provider="kraken", kind="no_data"
        )
    bars.sort(key=lambda item: item["t"])
    return bars


# ── equity history (BYO key) ───────────────────────────────────────────────────


def _td_time(raw: Any, interval: str, tz_name: str | None, now: float) -> str:
    text = str(raw or "").strip()
    if not text:
        return iso_utc(now)
    if interval in ("1d", "1w", "1mo") or len(text) <= 10:
        parsed = parse_iso_utc(text[:10])
        return iso_utc(parsed.timestamp()) if parsed else iso_utc(now)
    try:
        naive = datetime.fromisoformat(text.replace(" ", "T"))
    except ValueError:
        parsed = parse_iso_utc(text)
        return iso_utc(parsed.timestamp()) if parsed else iso_utc(now)
    zone: Any = UTC
    if tz_name:
        try:
            zone = ZoneInfo(tz_name)
        except Exception:
            zone = UTC
    if naive.tzinfo is None:
        naive = naive.replace(tzinfo=zone)
    return iso_utc(naive.astimezone(UTC).timestamp())


def twelvedata_history(
    services: Any,
    symbol: str,
    interval: str,
    outputsize: int,
    key: str,
    *,
    now: float,
    timeout: float = DEFAULT_TIMEOUT,
) -> list[dict[str, Any]]:
    td_interval = TWELVEDATA_INTERVAL.get(interval)
    if td_interval is None:
        raise FetchError(
            f"twelvedata: interval {interval} is not supported",
            provider="twelvedata",
            kind="unsupported",
        )
    query = urllib.parse.urlencode(
        {
            "symbol": symbol,
            "interval": td_interval,
            "outputsize": max(1, min(5000, int(outputsize))),
            "order": "ASC",
            "apikey": key,
        }
    )
    url = f"https://api.twelvedata.com/time_series?{query}"
    data = _get_json(services, url, provider="twelvedata", timeout=timeout, key=key)
    if not isinstance(data, dict):
        raise FetchError(
            "twelvedata: unexpected time_series response", provider="twelvedata", kind="parse"
        )
    if data.get("status") == "error" or "values" not in data:
        raise _provider_error("twelvedata", data, default=f"no history for {symbol}")
    values = data.get("values")
    if not isinstance(values, list) or not values:
        raise FetchError(
            f"twelvedata: no history for {symbol}", provider="twelvedata", kind="no_data"
        )
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    tz_name = (
        meta.get("exchange_timezone") if isinstance(meta.get("exchange_timezone"), str) else None
    )
    bars: list[dict[str, Any]] = []
    for row in values:
        if not isinstance(row, dict):
            continue
        bar = _bar(
            _td_time(row.get("datetime"), interval, tz_name, now),
            row.get("open"),
            row.get("high"),
            row.get("low"),
            row.get("close"),
            row.get("volume"),
        )
        if bar is not None:
            bars.append(bar)
    if not bars:
        raise FetchError(
            f"twelvedata: no history for {symbol}", provider="twelvedata", kind="no_data"
        )
    bars.sort(key=lambda item: item["t"])
    return bars


def fmp_history(
    services: Any,
    symbol: str,
    start: str,
    end: str,
    key: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> list[dict[str, Any]]:
    query = urllib.parse.urlencode(
        {"symbol": symbol, "from": start, "to": end, "apikey": key}
    )
    url = f"https://financialmodelingprep.com/stable/historical-price-eod/full?{query}"
    data = _get_json(services, url, provider="fmp", timeout=timeout, key=key)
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
        bar = _bar(
            iso_utc(parsed.timestamp()),
            row.get("open"),
            row.get("high"),
            row.get("low"),
            row.get("close"),
            row.get("volume"),
        )
        if bar is not None:
            bars.append(bar)
    if not bars:
        raise FetchError(f"fmp: no history for {symbol}", provider="fmp", kind="no_data")
    bars.sort(key=lambda item: item["t"])
    return bars


def alphavantage_history(
    services: Any, symbol: str, key: str, *, timeout: float = DEFAULT_TIMEOUT
) -> list[dict[str, Any]]:
    query = urllib.parse.urlencode(
        {
            "function": "TIME_SERIES_DAILY",
            "symbol": symbol,
            "outputsize": "compact",
            "apikey": key,
        }
    )
    url = f"https://www.alphavantage.co/query?{query}"
    data = _get_json(services, url, provider="alphavantage", timeout=timeout, key=key)
    _check_payload_error("alphavantage", data)
    if not isinstance(data, dict):
        raise FetchError(
            "alphavantage: unexpected time series response",
            provider="alphavantage",
            kind="parse",
        )
    series = data.get("Time Series (Daily)")
    if not isinstance(series, dict) or not series:
        raise FetchError(
            f"alphavantage: no history for {symbol}", provider="alphavantage", kind="no_data"
        )
    bars: list[dict[str, Any]] = []
    for day, row in series.items():
        if not isinstance(row, dict):
            continue
        parsed = parse_iso_utc(str(day).strip()[:10])
        if parsed is None:
            continue
        bar = _bar(
            iso_utc(parsed.timestamp()),
            row.get("1. open"),
            row.get("2. high"),
            row.get("3. low"),
            row.get("4. close"),
            row.get("5. volume"),
        )
        if bar is not None:
            bars.append(bar)
    if not bars:
        raise FetchError(
            f"alphavantage: no history for {symbol}", provider="alphavantage", kind="no_data"
        )
    bars.sort(key=lambda item: item["t"])
    return bars


def resample_daily_bars(bars: list[dict[str, Any]], period: str) -> list[dict[str, Any]]:
    """Aggregate ascending daily bars into weekly (ISO Monday) or monthly (day 1) bars."""
    if period not in ("1w", "1mo"):
        return list(bars)
    groups: list[tuple[tuple[int, int], list[dict[str, Any]]]] = []
    current_key: tuple[int, int] | None = None
    bucket: list[dict[str, Any]] = []
    for bar in bars:
        parsed = parse_iso_utc(bar.get("t"))
        if parsed is None:
            continue
        day = parsed.date()
        if period == "1w":
            iso = day.isocalendar()
            key = (iso[0], iso[1])
        else:
            key = (day.year, day.month)
        if key != current_key:
            if bucket and current_key is not None:
                groups.append((current_key, bucket))
            current_key = key
            bucket = []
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
        volumes = [as_float(row.get("v")) for row in rows]
        volume = (
            round_number(sum(v for v in volumes if v is not None), 8)
            if all(v is not None for v in volumes)
            else None
        )
        highs = [as_float(row.get("h")) for row in rows]
        lows = [as_float(row.get("l")) for row in rows]
        out.append(
            {
                "t": iso_utc(start.timestamp()),
                "o": round_number(rows[0].get("o"), 8),
                "h": round_number(max((h for h in highs if h is not None), default=None), 8),
                "l": round_number(min((low for low in lows if low is not None), default=None), 8),
                "c": round_number(rows[-1].get("c"), 8),
                "v": volume,
            }
        )
    return out
