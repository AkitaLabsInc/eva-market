"""OHLCV market-data loading for Strategy Lab.

Sources:

* **Crypto (keyless)** — Coinbase Exchange public candles
  (``api.exchange.coinbase.com``, 300 candles per request, paginated) with Kraken
  public OHLC (``api.kraken.com``, up to 720 bars per request) as fallback. Both are
  read-only public endpoints; no key is sent.
* **Equities (BYO key)** — only when the profile has one of the optional finance
  keys: Twelve Data (``api.twelvedata.com``), then FMP
  (``financialmodelingprep.com``), then Alpha Vantage (``www.alphavantage.co``).
  The key travels only as a query parameter and is scrubbed from every error.
* **CSV** — a user-supplied file read only after ``services.policy.check_read``
  allows it. Columns: ``date`` (or ``time``/``timestamp``), ``open``, ``high``,
  ``low``, ``close`` and optionally ``volume``.

Every network call goes through ``services.http.request``. Complete bars only: a
candle whose interval has not closed yet is dropped (and noted), so a backtest
never trades on a partial bar.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from hermes_sdk import HttpError

from .errors import StrategyError
from .models import Bar, parse_timestamp

COINBASE_BASE = "https://api.exchange.coinbase.com"
KRAKEN_BASE = "https://api.kraken.com"
TWELVEDATA_BASE = "https://api.twelvedata.com"
FMP_BASE = "https://financialmodelingprep.com"
ALPHAVANTAGE_BASE = "https://www.alphavantage.co"

ENV_TWELVE_DATA = "EVA_FINANCE_TWELVE_DATA_API_KEY"
ENV_FMP = "EVA_FINANCE_FMP_API_KEY"
ENV_ALPHA_VANTAGE = "EVA_FINANCE_ALPHA_VANTAGE_API_KEY"

INTERVAL_SECONDS = {"1h": 3600, "4h": 14400, "6h": 21600, "1d": 86400, "1w": 604800}
CRYPTO_INTERVALS = ("1h", "4h", "6h", "1d", "1w")
EQUITY_INTERVALS = ("1d", "1w")
COINBASE_GRANULARITY = {"1h": 3600, "6h": 21600, "1d": 86400}
KRAKEN_INTERVAL = {"1h": 60, "4h": 240, "1d": 1440, "1w": 10080}
KRAKEN_BASE_ALIAS = {"BTC": "XBT", "DOGE": "XDG"}
KNOWN_CRYPTO_BASES = frozenset(
    {
        "AAVE", "ADA", "APT", "ARB", "ATOM", "AVAX", "BCH", "BNB", "BTC", "DAI",
        "DOGE", "DOT", "ETC", "ETH", "FIL", "LINK", "LTC", "MATIC", "OP", "SHIB",
        "SOL", "UNI", "USDC", "USDT", "XLM", "XRP", "XTZ",
    }
)
MAX_CSV_BYTES = 25 * 1024 * 1024
CSV_DATE_COLUMNS = ("date", "time", "timestamp", "datetime", "t")

APikey_RE = re.compile(r"(?i)(apikey|api_key|token|key)=[^&\s\"']+")


@dataclass
class LoadedData:
    """Normalised OHLCV history plus honest provenance labels."""

    bars: list[Bar]
    source: str
    label: str
    delay: str
    symbol: str = ""
    interval: str = "1d"
    fetched_at: float | None = None
    warnings: list[str] = field(default_factory=list)
    cached: bool = False
    stale: bool = False


# ── symbol helpers ─────────────────────────────────────────────────────────────


def normalize_symbol(symbol: str) -> str:
    return str(symbol or "").strip().upper().replace("/", "-").replace("_", "-")


def classify_symbol(symbol: str, asset_class: str = "auto") -> str:
    """Return ``crypto`` or ``equity`` for a symbol under the ``auto`` rule."""
    choice = str(asset_class or "auto").strip().lower()
    if choice in ("crypto", "equity"):
        return choice
    text = normalize_symbol(symbol)
    if "-" in text:
        return "crypto"
    if text in KNOWN_CRYPTO_BASES:
        return "crypto"
    return "equity"


def crypto_pair(symbol: str) -> str:
    text = normalize_symbol(symbol)
    if "-" in text:
        base, _, quote = text.partition("-")
        return f"{base or 'BTC'}-{quote or 'USD'}"
    return f"{text}-USD"


def kraken_pair_name(pair: str) -> str:
    base, _, quote = pair.partition("-")
    return f"{KRAKEN_BASE_ALIAS.get(base, base)}{quote or 'USD'}"


# ── shared helpers ─────────────────────────────────────────────────────────────


def _iso_stamp(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pause(sleep: Callable[[float], None] | None, interval_ms: float) -> None:
    if interval_ms and interval_ms > 0:
        (sleep or time.sleep)(interval_ms / 1000.0)


def _scrub(text: str, key: str | None = None) -> str:
    value = str(text or "")
    if key:
        value = value.replace(key, "[REDACTED]")
    value = APikey_RE.sub(lambda match: match.group(1) + "=[REDACTED]", value)
    return value[:240]


def _get_json(http: Any, url: str, *, provider: str):
    try:
        response = http.request("GET", url, headers={"Accept": "application/json"}, timeout=30.0)
    except HttpError as exc:
        raise StrategyError(f"{provider}: {str(exc)[:200]}", reason="data_unavailable") from exc
    except AssertionError:
        raise
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - transport boundary
        raise StrategyError(
            f"{provider}: request failed ({type(exc).__name__}).", reason="data_unavailable"
        ) from exc
    status = int(getattr(response, "status", 0) or 0)
    if status < 200 or status >= 300:
        raise StrategyError(f"{provider}: HTTP {status}.", reason="data_unavailable")
    text = getattr(response, "text", "")
    try:
        return json.loads(text)
    except ValueError as exc:
        raise StrategyError(f"{provider}: response was not valid JSON.", reason="data_unavailable") from exc


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _make_bar(stamp: Any, open_: Any, high: Any, low: Any, close: Any, volume: Any) -> Bar | None:
    t = parse_timestamp(stamp) if not isinstance(stamp, (int, float)) else int(stamp)
    o, h, l, c = _number(open_), _number(high), _number(low), _number(close)
    v = _number(volume) if volume is not None and volume != "" else 0.0
    if t is None or o is None or h is None or l is None or c is None or v is None:
        return None
    if min(o, h, l, c) <= 0 or h < l or v < 0:
        return None
    return Bar(t=int(t), open=o, high=h, low=l, close=c, volume=v)


def _parse_coinbase_rows(rows: Iterable[Any]) -> list[Bar]:
    bars: list[Bar] = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        stamp = _number(row[0])
        if stamp is None:
            continue
        # Coinbase Exchange candles: [time, low, high, open, close, volume]
        bar = _make_bar(int(stamp), row[3], row[2], row[1], row[4], row[5])
        if bar is not None:
            bars.append(bar)
    return bars


def _parse_kraken_rows(rows: Iterable[Any]) -> list[Bar]:
    bars: list[Bar] = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 7:
            continue
        stamp = _number(row[0])
        if stamp is None:
            continue
        # Kraken OHLC: [time, open, high, low, close, vwap, volume, count]
        bar = _make_bar(int(stamp), row[1], row[2], row[3], row[4], row[6])
        if bar is not None:
            bars.append(bar)
    return bars


def _drop_incomplete(bars: list[Bar], interval_seconds: int, now: float) -> tuple[list[Bar], int]:
    dropped = 0
    while bars and bars[-1].t + interval_seconds > now:
        bars.pop()
        dropped += 1
    return bars, dropped


def _sorted_unique(bars: Iterable[Bar]) -> list[Bar]:
    by_time: dict[int, Bar] = {}
    for bar in bars:
        by_time[bar.t] = bar
    return [by_time[stamp] for stamp in sorted(by_time)]


# ── crypto (keyless) ───────────────────────────────────────────────────────────


def fetch_coinbase_candles(
    http: Any,
    pair: str,
    interval: str,
    *,
    max_bars: int,
    now: float,
    sleep: Callable[[float], None] | None = None,
    interval_ms: float = 0.0,
) -> tuple[list[Bar], list[str]]:
    """Paginate Coinbase Exchange candles backwards, newest window first."""
    granularity = COINBASE_GRANULARITY.get(interval)
    if granularity is None:
        raise StrategyError(
            f"coinbase: interval {interval} is not supported (use {', '.join(COINBASE_GRANULARITY)})",
            reason="invalid_arguments",
        )
    page_size = 300
    end_ts = int(now // granularity) * granularity
    collected: dict[int, Bar] = {}
    requests = 0
    max_requests = max(1, math.ceil(max_bars / page_size) + 1)
    warnings: list[str] = []
    while len(collected) < max_bars and requests < max_requests and end_ts > 0:
        start_ts = end_ts - (page_size - 1) * granularity
        query = urllib.parse.urlencode(
            {"granularity": granularity, "start": _iso_stamp(start_ts), "end": _iso_stamp(end_ts)}
        )
        url = f"{COINBASE_BASE}/products/{urllib.parse.quote(pair, safe='-')}/candles?{query}"
        payload = _get_json(http, url, provider="coinbase")
        requests += 1
        if isinstance(payload, dict):
            message = _scrub(str(payload.get("message") or payload.get("error") or "no candles"))
            raise StrategyError(f"coinbase: {message}", reason="data_unavailable")
        if not isinstance(payload, list):
            raise StrategyError("coinbase: unexpected candles payload", reason="data_unavailable")
        page = _parse_coinbase_rows(payload)
        if not page:
            break
        for bar in page:
            collected[bar.t] = bar
        oldest = min(bar.t for bar in page)
        end_ts = oldest - granularity
        if len(page) < 2:
            break
        if len(collected) < max_bars and requests < max_requests:
            _pause(sleep, interval_ms)
    bars = _sorted_unique(collected.values())
    bars, dropped = _drop_incomplete(bars, granularity, now)
    if dropped:
        warnings.append(
            f"Dropped {dropped} unfinished {interval} candle(s) at the end of the Coinbase response."
        )
    bars = bars[-max_bars:]
    if len(bars) < 2:
        raise StrategyError(f"coinbase: no complete candles were returned for {pair}", reason="no_data")
    warnings.append(
        "Coinbase Exchange public candles: 300 candles per request, paginated by the plugin; "
        "closed bars are final."
    )
    return bars, warnings


def fetch_kraken_ohlc(
    http: Any,
    pair: str,
    interval: str,
    *,
    max_bars: int,
    now: float,
    sleep: Callable[[float], None] | None = None,
    interval_ms: float = 0.0,
) -> tuple[list[Bar], list[str]]:
    """Read Kraken public OHLC (latest 720 bars, or paginated forward for more)."""
    minutes = KRAKEN_INTERVAL.get(interval)
    if minutes is None:
        raise StrategyError(
            f"kraken: interval {interval} is not supported (use {', '.join(KRAKEN_INTERVAL)})",
            reason="invalid_arguments",
        )
    granularity = minutes * 60
    collected: dict[int, Bar] = {}
    warnings: list[str] = []
    since: int | None = None
    if max_bars > 720:
        since = int(now - (max_bars + 2) * granularity)
    max_requests = max(1, math.ceil(max_bars / 720) + 2)
    requests = 0
    while requests < max_requests:
        params: dict[str, Any] = {"pair": kraken_pair_name(pair), "interval": minutes}
        if since is not None:
            params["since"] = since
        url = f"{KRAKEN_BASE}/0/public/OHLC?{urllib.parse.urlencode(params)}"
        payload = _get_json(http, url, provider="kraken")
        requests += 1
        if not isinstance(payload, dict):
            raise StrategyError("kraken: unexpected OHLC response", reason="data_unavailable")
        errors = payload.get("error") or []
        if errors:
            text = "; ".join(_scrub(str(item)) for item in list(errors)[:2])
            raise StrategyError(f"kraken: {text}", reason="data_unavailable")
        result = payload.get("result")
        if not isinstance(result, dict):
            raise StrategyError("kraken: unexpected OHLC payload", reason="data_unavailable")
        rows: list[Any] = []
        for key, value in result.items():
            if key != "last" and isinstance(value, list):
                rows = value
                break
        page = _parse_kraken_rows(rows)
        if not page:
            break
        before = len(collected)
        for bar in page:
            collected[bar.t] = bar
        last_t = max(bar.t for bar in page)
        if since is None:
            break
        if len(page) < 720 or len(collected) == before:
            break
        if len(collected) >= max_bars + 2:
            break
        since = last_t + granularity
        _pause(sleep, interval_ms)
    bars = _sorted_unique(collected.values())
    bars, dropped = _drop_incomplete(bars, granularity, now)
    if dropped:
        warnings.append(f"Dropped {dropped} unfinished {interval} bar(s) at the end of the Kraken response.")
    bars = bars[-max_bars:]
    if len(bars) < 2:
        raise StrategyError(f"kraken: no complete OHLC bars were returned for {pair}", reason="no_data")
    warnings.append(
        "Kraken public OHLC: up to 720 bars per request (paginated forward when more are requested); "
        "closed bars are final."
    )
    return bars, warnings


def fetch_crypto_history(
    http: Any,
    symbol: str,
    interval: str,
    *,
    max_bars: int,
    now: float,
    sleep: Callable[[float], None] | None = None,
    interval_ms: float = 0.0,
) -> tuple[list[Bar], str, list[str]]:
    """Coinbase first, Kraken fallback. Returns ``(bars, provider, warnings)``."""
    if interval not in CRYPTO_INTERVALS:
        raise StrategyError(
            f"Crypto history supports intervals: {', '.join(CRYPTO_INTERVALS)}", reason="invalid_arguments"
        )
    pair = crypto_pair(symbol)
    errors: list[str] = []
    if interval in COINBASE_GRANULARITY:
        try:
            bars, warnings = fetch_coinbase_candles(
                http, pair, interval, max_bars=max_bars, now=now, sleep=sleep, interval_ms=interval_ms
            )
            return bars, "coinbase", warnings
        except StrategyError as exc:
            errors.append(str(exc))
    if interval in KRAKEN_INTERVAL:
        try:
            bars, warnings = fetch_kraken_ohlc(
                http, pair, interval, max_bars=max_bars, now=now, sleep=sleep, interval_ms=interval_ms
            )
            return bars, "kraken", warnings
        except StrategyError as exc:
            errors.append(str(exc))
    if not errors:
        raise StrategyError(
            f"No keyless crypto data source supports interval {interval}.", reason="invalid_arguments"
        )
    raise StrategyError(
        f"All crypto history sources failed for {pair}: " + "; ".join(errors), reason="data_unavailable"
    )


# ── equities (BYO key) ─────────────────────────────────────────────────────────


def _provider_message(payload: Any, key: str | None = None) -> str:
    if isinstance(payload, dict):
        for field_name in ("message", "error", "Error Message", "Note", "Information", "detail"):
            value = payload.get(field_name)
            if isinstance(value, str) and value.strip():
                return _scrub(value.strip(), key)
    return "request failed"


def _twelvedata_daily(http: Any, symbol: str, outputsize: int, key: str) -> tuple[list[Bar], list[str]]:
    query = urllib.parse.urlencode(
        {
            "symbol": symbol,
            "interval": "1day",
            "outputsize": max(1, min(5000, int(outputsize))),
            "order": "ASC",
            "apikey": key,
        }
    )
    try:
        payload = _get_json(http, f"{TWELVEDATA_BASE}/time_series?{query}", provider="twelvedata")
    except StrategyError as exc:
        raise StrategyError(_scrub(str(exc), key), reason="data_unavailable") from exc
    if not isinstance(payload, dict):
        raise StrategyError("twelvedata: unexpected time_series response", reason="data_unavailable")
    if payload.get("status") == "error" or not isinstance(payload.get("values"), list):
        raise StrategyError(
            f"twelvedata: {_provider_message(payload, key)}", reason="data_unavailable"
        )
    values = payload["values"]
    bars: list[Bar] = []
    for row in values:
        if not isinstance(row, dict):
            continue
        bar = _make_bar(
            str(row.get("datetime") or "")[:10],
            row.get("open"),
            row.get("high"),
            row.get("low"),
            row.get("close"),
            row.get("volume"),
        )
        if bar is not None:
            bars.append(bar)
    bars = _sorted_unique(bars)
    if len(bars) < 2:
        raise StrategyError(f"twelvedata: no daily bars for {symbol}", reason="no_data")
    return bars, ["Twelve Data time_series (daily, unadjusted); free plans have credit limits."]


def _fmp_daily(http: Any, symbol: str, max_bars: int, key: str, now: float) -> tuple[list[Bar], list[str]]:
    end_day = datetime.fromtimestamp(now, timezone.utc).date()
    start_day = end_day - timedelta(days=int(max_bars * 1.7) + 14)
    query = urllib.parse.urlencode(
        {
            "symbol": symbol,
            "from": start_day.isoformat(),
            "to": end_day.isoformat(),
            "apikey": key,
        }
    )
    try:
        payload = _get_json(
            http, f"{FMP_BASE}/stable/historical-price-eod/full?{query}", provider="fmp"
        )
    except StrategyError as exc:
        raise StrategyError(_scrub(str(exc), key), reason="data_unavailable") from exc
    rows: Any = payload
    if isinstance(payload, dict):
        if isinstance(payload.get("historical"), list):
            rows = payload["historical"]
        else:
            raise StrategyError(f"fmp: {_provider_message(payload, key)}", reason="data_unavailable")
    if not isinstance(rows, list):
        raise StrategyError("fmp: unexpected history response", reason="data_unavailable")
    bars: list[Bar] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        bar = _make_bar(
            str(row.get("date") or "")[:10],
            row.get("open"),
            row.get("high"),
            row.get("low"),
            row.get("close"),
            row.get("volume"),
        )
        if bar is not None:
            bars.append(bar)
    bars = _sorted_unique(bars)
    if len(bars) < 2:
        raise StrategyError(f"fmp: no daily bars for {symbol}", reason="no_data")
    return bars, ["FMP stable historical-price-eod/full (daily, unadjusted)."]


def _alphavantage_daily(http: Any, symbol: str, key: str) -> tuple[list[Bar], list[str]]:
    query = urllib.parse.urlencode(
        {
            "function": "TIME_SERIES_DAILY",
            "symbol": symbol,
            "outputsize": "compact",
            "apikey": key,
        }
    )
    try:
        payload = _get_json(http, f"{ALPHAVANTAGE_BASE}/query?{query}", provider="alphavantage")
    except StrategyError as exc:
        raise StrategyError(_scrub(str(exc), key), reason="data_unavailable") from exc
    if not isinstance(payload, dict):
        raise StrategyError("alphavantage: unexpected response", reason="data_unavailable")
    for field_name in ("Error Message", "Note", "Information"):
        value = payload.get(field_name)
        if isinstance(value, str) and value.strip():
            raise StrategyError(
                f"alphavantage: {_scrub(value.strip(), key)}", reason="data_unavailable"
            )
    series = payload.get("Time Series (Daily)")
    if not isinstance(series, dict) or not series:
        raise StrategyError(f"alphavantage: no daily bars for {symbol}", reason="no_data")
    bars: list[Bar] = []
    for day, row in series.items():
        if not isinstance(row, dict):
            continue
        bar = _make_bar(
            str(day)[:10],
            row.get("1. open"),
            row.get("2. high"),
            row.get("3. low"),
            row.get("4. close"),
            row.get("5. volume"),
        )
        if bar is not None:
            bars.append(bar)
    bars = _sorted_unique(bars)
    if len(bars) < 2:
        raise StrategyError(f"alphavantage: no daily bars for {symbol}", reason="no_data")
    return bars, [
        "Alpha Vantage TIME_SERIES_DAILY compact: at most the latest 100 daily bars, unadjusted; "
        "free tier is 25 requests/day."
    ]


def resample_weekly(bars: Sequence[Bar]) -> list[Bar]:
    """Aggregate ascending daily bars into ISO-week (Monday 00:00 UTC) bars."""
    out: list[Bar] = []
    current_key: tuple[int, int] | None = None
    bucket: list[Bar] = []

    def flush(key: tuple[int, int], rows: list[Bar]) -> None:
        if not rows:
            return
        monday = date.fromisocalendar(key[0], key[1], 1)
        stamp = int(datetime(monday.year, monday.month, monday.day, tzinfo=timezone.utc).timestamp())
        out.append(
            Bar(
                t=stamp,
                open=rows[0].open,
                high=max(row.high for row in rows),
                low=min(row.low for row in rows),
                close=rows[-1].close,
                volume=sum(row.volume for row in rows),
            )
        )

    for bar in bars:
        day = datetime.fromtimestamp(bar.t, timezone.utc).date()
        iso = day.isocalendar()
        key = (iso[0], iso[1])
        if key != current_key:
            if bucket and current_key is not None:
                flush(current_key, bucket)
            current_key = key
            bucket = []
        bucket.append(bar)
    if bucket and current_key is not None:
        flush(current_key, bucket)
    return out


def fetch_equity_history(
    http: Any,
    secrets: Any,
    symbol: str,
    interval: str,
    *,
    max_bars: int,
    now: float,
    sleep: Callable[[float], None] | None = None,
    interval_ms: float = 0.0,
) -> tuple[list[Bar], str, list[str]]:
    """Try each configured equity key (Twelve Data, FMP, Alpha Vantage) in order."""
    if interval not in EQUITY_INTERVALS:
        raise StrategyError(
            f"Equity history supports intervals: {', '.join(EQUITY_INTERVALS)} (daily or weekly); "
            "use a crypto pair for intraday bars or a CSV data_path.",
            reason="invalid_arguments",
        )
    ticker = normalize_symbol(symbol)
    if not ticker:
        raise StrategyError("symbol must not be empty.", reason="invalid_arguments")

    def secret(name: str) -> str:
        try:
            value = secrets.get(name) if secrets is not None else None
        except Exception:  # noqa: BLE001 - a missing secret reader means "no key"
            return ""
        return str(value or "").strip()

    td_key = secret(ENV_TWELVE_DATA)
    fmp_key = secret(ENV_FMP)
    av_key = secret(ENV_ALPHA_VANTAGE)
    if not (td_key or fmp_key or av_key):
        raise StrategyError(
            f"No equity data key is configured for {symbol}. Set one of {ENV_TWELVE_DATA}, "
            f"{ENV_FMP} or {ENV_ALPHA_VANTAGE} (`eva config set` or the plugin's optional env), "
            "or pass a CSV data_path. Keyless crypto pairs such as BTC-USD work without a key.",
            reason="data_unavailable",
        )

    errors: list[str] = []
    wanted_daily = max_bars if interval == "1d" else min(5000, max_bars * 6)

    def finish(bars: list[Bar], provider: str, notes: list[str]) -> tuple[list[Bar], str, list[str]]:
        if interval == "1w":
            bars = resample_weekly(bars)
            notes = list(notes) + ["Weekly bars aggregated locally from daily bars (ISO weeks, Monday start)."]
        bars = bars[-max_bars:]
        if len(bars) < 2:
            raise StrategyError(
                f"{provider}: not enough {interval} bars for {symbol} after resampling.", reason="no_data"
            )
        return bars, provider, notes

    if td_key:
        try:
            bars, notes = _twelvedata_daily(http, ticker, wanted_daily, td_key)
            return finish(bars, "twelvedata", notes)
        except StrategyError as exc:
            errors.append(_scrub(str(exc), td_key))
    if fmp_key:
        try:
            bars, notes = _fmp_daily(http, ticker, wanted_daily, fmp_key, now)
            return finish(bars, "fmp", notes)
        except StrategyError as exc:
            errors.append(_scrub(str(exc), fmp_key))
    if av_key:
        try:
            bars, notes = _alphavantage_daily(http, ticker, av_key)
            return finish(bars, "alphavantage", notes)
        except StrategyError as exc:
            errors.append(_scrub(str(exc), av_key))
    raise StrategyError(
        f"All configured equity history providers failed for {symbol}: " + "; ".join(errors),
        reason="data_unavailable",
    )


# ── CSV (user supplied) ────────────────────────────────────────────────────────


def load_csv(
    path: str | Path,
    services: Any,
    *,
    symbol: str | None = None,
    max_bars: int | None = None,
) -> LoadedData:
    """Load OHLCV bars from a user CSV path, gated by ``services.policy.check_read``."""
    raw = str(path or "").strip()
    if not raw:
        raise StrategyError("data_path must not be empty.", reason="invalid_arguments")
    resolved = Path(raw).expanduser()
    try:
        resolved = resolved.resolve()
    except OSError as exc:
        raise StrategyError(f"Could not resolve CSV path ({type(exc).__name__}).", reason="invalid_arguments") from exc
    policy = getattr(services, "policy", None) if services is not None else None
    if policy is not None:
        try:
            refusal = policy.check_read(str(resolved))
        except Exception as exc:  # noqa: BLE001 - policy failure denies by default
            raise StrategyError(
                f"CSV read denied by host policy ({type(exc).__name__}).", reason="read_denied"
            ) from exc
        if refusal:
            raise StrategyError(f"CSV read denied: {refusal}", reason="read_denied")
    if not resolved.is_file():
        raise StrategyError(f"CSV file not found: {resolved.name}", reason="no_data")
    try:
        size = resolved.stat().st_size
    except OSError as exc:
        raise StrategyError(f"Could not stat CSV file ({type(exc).__name__}).", reason="no_data") from exc
    if size > MAX_CSV_BYTES:
        raise StrategyError(
            f"CSV file is too large ({size / 1048576:.1f} MB; max {MAX_CSV_BYTES // 1048576} MB).",
            reason="invalid_arguments",
        )
    try:
        text = resolved.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise StrategyError(f"Could not read CSV file ({type(exc).__name__}).", reason="no_data") from exc

    reader = csv.reader(io.StringIO(text))
    rows = [row for row in reader if row and any(cell.strip() for cell in row)]
    if len(rows) < 3:
        raise StrategyError(
            "CSV needs a header row and at least two data rows.", reason="invalid_arguments"
        )
    header = [cell.strip().lower() for cell in rows[0]]
    index: dict[str, int] = {}
    for position, name in enumerate(header):
        index.setdefault(name, position)
    date_column = next((name for name in CSV_DATE_COLUMNS if name in index), None)
    if date_column is None:
        raise StrategyError(
            "CSV header needs a date column named date, time, timestamp or datetime.",
            reason="invalid_arguments",
        )
    missing = [name for name in ("open", "high", "low", "close") if name not in index]
    if missing:
        raise StrategyError(
            f"CSV header is missing required column(s): {', '.join(missing)}.", reason="invalid_arguments"
        )
    volume_column = index.get("volume")

    def cell(row: list[str], column: int) -> str:
        return row[column].strip() if column < len(row) else ""

    bars: list[Bar] = []
    for line_number, row in enumerate(rows[1:], start=2):
        stamp_text = cell(row, index[date_column])
        stamp = parse_timestamp(stamp_text)
        if stamp is None:
            raise StrategyError(
                f"CSV line {line_number}: could not parse date/time '{stamp_text[:40]}'.",
                reason="invalid_arguments",
            )
        values: dict[str, Any] = {
            name: cell(row, index[name]) for name in ("open", "high", "low", "close")
        }
        values["volume"] = cell(row, volume_column) if volume_column is not None else "0"
        bar = _make_bar(stamp, values["open"], values["high"], values["low"], values["close"], values["volume"])
        if bar is None:
            raise StrategyError(
                f"CSV line {line_number}: open/high/low/close must be positive numbers, "
                "high >= low, and volume a non-negative number.",
                reason="invalid_arguments",
            )
        bars.append(bar)

    bars = _sorted_unique(bars)
    duplicates = len(rows) - 1 - len(bars)
    warnings: list[str] = [
        "User-supplied CSV: values are used exactly as given (no adjustment for splits or dividends) and "
        "bar completeness cannot be verified."
    ]
    if duplicates > 0:
        warnings.append(f"CSV contained {duplicates} duplicate timestamp row(s); the last row per timestamp was kept.")
    if volume_column is None:
        warnings.append("CSV has no volume column; volume defaults to 0.")
    if max_bars is not None and len(bars) > max_bars:
        bars = bars[-max_bars:]
    if len(bars) < 2:
        raise StrategyError("CSV needs at least two data rows.", reason="invalid_arguments")
    label = f"CSV {resolved.name}"
    return LoadedData(
        bars=bars,
        source="csv",
        label=label,
        delay="n/a",
        symbol=(symbol or resolved.stem),
        interval="1d",
        fetched_at=None,
        warnings=warnings,
    )
