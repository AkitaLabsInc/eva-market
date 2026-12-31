"""Market data orchestration: provider fallback, cache, settings and honest labels.

``MarketService`` is the single entry point for tools and the CLI. It resolves symbols,
reads profile settings, consults the SQLite cache, walks the configured provider chains and
turns provider failures into a ``MarketError`` with a short, key-free explanation.
"""

from __future__ import annotations

import logging
import math
import re
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import providers as _p
from .cache import SqliteCache
from .transport import FetchError, HttpTransport
from .util import (
    ASSET_CLASSES,
    CRYPTO_INTERVALS,
    EQUITY_INTERVALS,
    INTRADAY_INTERVALS,
    SymbolError,
    as_float,
    as_int,
    clean_symbol,
    currency_code,
    finite_number,
    is_stale,
    iso_utc,
    normalize_interval,
    parse_iso_utc,
    resolve_asset_class,
    resolve_symbol,
    round_number,
    split_symbol_list,
    validate_date_arg,
)

logger = logging.getLogger(__name__)

MAX_QUOTE_SYMBOLS = 20
MAX_SEARCH_RESULTS = 25
DEFAULT_QUOTE_CACHE_SECONDS = 20
DEFAULT_HISTORY_LIMIT = 100

_HISTORY_TTL = 6 * 3600.0
_SEARCH_TTL = 24 * 3600.0
_FX_TTL = 6 * 3600.0
_CATALOG_TTL = 24 * 3600.0


class MarketError(RuntimeError):
    """A market request that could not be answered."""


class MarketService:
    def __init__(
        self,
        services: Any = None,
        *,
        transport: HttpTransport | None = None,
        clock=None,
        sleep=None,
        cache: SqliteCache | None = None,
    ) -> None:
        self.services = services
        self._clock = clock or time.time
        self.transport = transport or HttpTransport(
            services,
            sleep=sleep or time.sleep,
            wall_clock=self._clock,
            redact=self._redactor(),
        )
        directory: Path | None = None
        if services is not None:
            try:
                value = services.data_dir
                directory = Path(value) if value is not None else None
            except Exception:
                directory = None
        if directory is None:
            directory = Path(tempfile.gettempdir()) / "eva-markets"
        self.cache = cache or SqliteCache(directory, clock=self._clock)

    # ── profile plumbing ───────────────────────────────────────────────────

    def _redactor(self):
        services = self.services
        if services is None:
            return None
        redaction = getattr(services, "redaction", None)
        if redaction is None:
            return None

        def redact(text: str) -> str:
            return redaction.redact(text)

        return redact

    def _secret(self, name: str) -> str:
        if self.services is None:
            return ""
        try:
            return str(self.services.secrets.get(name) or "").strip()
        except Exception:
            return ""

    def _setting(self, key: str, default: str) -> str:
        if self.services is None:
            return default
        try:
            value = self.services.settings.get(key)
        except Exception:
            return default
        if value is None or isinstance(value, (bool, dict, list, tuple)):
            return default
        text = str(value).strip()
        return text or default

    @property
    def default_asset_class(self) -> str:
        value = self._setting("default_asset_class", "auto").lower()
        return value if value in ASSET_CLASSES else "auto"

    @property
    def fiat_base(self) -> str:
        value = self._setting("fiat_base", "USD").upper()
        return value if re.fullmatch(r"[A-Z]{3}", value) else "USD"

    @property
    def cache_ttl_seconds(self) -> int:
        raw = self._setting("cache_ttl_seconds", str(DEFAULT_QUOTE_CACHE_SECONDS))
        try:
            value = int(float(raw))
        except (TypeError, ValueError):
            value = DEFAULT_QUOTE_CACHE_SECONDS
        return max(0, min(86400, value))

    def _ttl(self, kind: str) -> float:
        if self.cache_ttl_seconds <= 0:
            return 0.0
        return {
            "quote": float(self.cache_ttl_seconds),
            "history": _HISTORY_TTL,
            "search": _SEARCH_TTL,
            "fx": _FX_TTL,
            "catalog": _CATALOG_TTL,
        }.get(kind, 0.0)

    # ── quotes ─────────────────────────────────────────────────────────────

    def quote(self, symbols: Any, asset_class: str = "auto") -> list[dict[str, Any]]:
        names = split_symbol_list(symbols, max_symbols=MAX_QUOTE_SYMBOLS)
        results: list[dict[str, Any]] = []
        failures: list[str] = []
        for raw in names:
            try:
                symbol, cls = resolve_symbol(
                    raw, asset_class, default_asset_class=self.default_asset_class,
                    fiat_base=self.fiat_base,
                )
            except SymbolError as exc:
                failures.append(f"{raw}: {exc}")
                results.append({"symbol": raw, "error": str(exc)})
                continue
            try:
                results.append(self._quote_one(symbol, cls))
            except MarketError as exc:
                failures.append(str(exc))
                results.append({"symbol": symbol, "error": str(exc)})
        if not any("error" not in item for item in results):
            raise MarketError("; ".join(failures[:3]) if failures else "no quotes returned")
        return results

    def _quote_one(self, symbol: str, cls: str) -> dict[str, Any]:
        now = float(self._clock())
        cache_key = f"quote:v1:{cls}:{symbol}"
        ttl = self._ttl("quote")
        cached = self.cache.get(cache_key, ttl) if ttl else None
        stale_value: dict[str, Any] | None = None
        if cached is not None:
            value, fresh = cached
            if isinstance(value, dict):
                if fresh:
                    return self._refresh_stale(value, now)
                stale_value = value
        try:
            quote = self._fetch_quote(symbol, cls, now)
        except (MarketError, FetchError) as exc:
            if stale_value is not None:
                fallback = dict(stale_value)
                fallback["stale"] = True
                return fallback
            raise MarketError(str(exc)) from exc
        quote["fetched_at"] = iso_utc(now)
        quote["stale"] = is_stale(quote.get("as_of"), str(quote.get("delay") or "eod"), now)
        if ttl:
            self.cache.set(cache_key, quote, ttl)
        return quote

    def _refresh_stale(self, quote: dict[str, Any], now: float) -> dict[str, Any]:
        out = dict(quote)
        out["stale"] = bool(quote.get("stale")) or is_stale(
            quote.get("as_of"), str(quote.get("delay") or "eod"), now
        )
        return out

    def _fetch_quote(self, symbol: str, cls: str, now: float) -> dict[str, Any]:
        if cls == "fx":
            return self._quote_fx(symbol, now)
        if cls == "crypto":
            return self._quote_crypto(symbol, now)
        return self._quote_equity(symbol, now)

    def _quote_fx(self, symbol: str, now: float) -> dict[str, Any]:
        base, _, quote_currency = symbol.partition("/")
        info = self._fx_rate(base, quote_currency, None, now)
        ref_date = str(info.get("date") or "")
        parsed = parse_iso_utc(ref_date)
        as_of = iso_utc(parsed.timestamp()) if parsed else iso_utc(now)
        return {
            "symbol": symbol,
            "price": round_number(info.get("rate"), 8),
            "currency": quote_currency,
            "change": None,
            "pct_change": None,
            "previous_close": None,
            "day_high": None,
            "day_low": None,
            "provider": info.get("provider", "frankfurter"),
            "as_of": as_of,
            "delay": "eod",
            "stale": False,
        }

    def _quote_crypto(self, symbol: str, now: float) -> dict[str, Any]:
        errors: list[str] = []
        try:
            return _p.coinbase_quote(self.transport, symbol, now=now)
        except FetchError as exc:
            errors.append(str(exc))
        try:
            return _p.kraken_quote(self.transport, symbol, now=now)
        except FetchError as exc:
            errors.append(str(exc))
        raise MarketError(f"All crypto quote providers failed for {symbol}: " + "; ".join(errors))

    def _quote_equity(self, symbol: str, now: float) -> dict[str, Any]:
        errors: list[str] = []
        configured = 0
        key = self._secret(_p.ENV_FINNHUB)
        if key:
            configured += 1
            try:
                return _p.finnhub_quote(self.transport, symbol, key, now=now)
            except FetchError as exc:
                errors.append(str(exc))
        key = self._secret(_p.ENV_TWELVE_DATA)
        if key:
            configured += 1
            try:
                return _p.twelvedata_quote(self.transport, symbol, key, now=now)
            except FetchError as exc:
                errors.append(str(exc))
        key = self._secret(_p.ENV_FMP)
        if key:
            configured += 1
            try:
                return _p.fmp_quote(self.transport, symbol, key, now=now)
            except FetchError as exc:
                errors.append(str(exc))
        key = self._secret(_p.ENV_ALPHA_VANTAGE)
        if key:
            configured += 1
            try:
                return _p.alphavantage_quote(self.transport, symbol, key, now=now)
            except FetchError as exc:
                errors.append(str(exc))
        if configured == 0:
            raise MarketError(
                f"No equity quote provider is configured for {symbol}. Set one of "
                f"{_p.ENV_FINNHUB}, {_p.ENV_TWELVE_DATA}, {_p.ENV_FMP} or "
                f"{_p.ENV_ALPHA_VANTAGE}; crypto and FX quotes need no key."
            )
        raise MarketError(f"All equity quote providers failed for {symbol}: " + "; ".join(errors))

    # ── history ────────────────────────────────────────────────────────────

    def history(
        self,
        symbol: str,
        interval: str = "1d",
        lookback_days: int | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        raw = clean_symbol(symbol)
        canonical = normalize_interval(interval)
        if lookback_days is not None:
            lookback_days = _positive_int(lookback_days, "lookback_days", 1, 3650)
        if limit is not None:
            limit = _positive_int(limit, "limit", 1, 5000)
        if lookback_days is None and limit is None:
            limit = DEFAULT_HISTORY_LIMIT

        resolved, cls = resolve_symbol(
            raw, "auto", default_asset_class=self.default_asset_class, fiat_base=self.fiat_base
        )
        if cls == "fx":
            raise MarketError(
                "FX history is not supported; use market_convert (daily ECB reference rates)."
            )
        if cls == "crypto":
            if canonical not in CRYPTO_INTERVALS:
                raise MarketError(
                    f"Crypto history supports intervals: {', '.join(sorted(CRYPTO_INTERVALS))}"
                )
        else:
            if canonical not in EQUITY_INTERVALS:
                raise MarketError(
                    f"Equity history supports intervals: {', '.join(sorted(EQUITY_INTERVALS))}"
                )

        now = float(self._clock())
        cache_key = (
            f"history:v1:{cls}:{resolved}:{canonical}:{lookback_days}:{limit}"
        )
        ttl = self._ttl("history")
        cached = self.cache.get(cache_key, ttl) if ttl else None
        stale_value: dict[str, Any] | None = None
        if cached is not None:
            value, fresh = cached
            if isinstance(value, dict) and isinstance(value.get("bars"), list):
                if fresh:
                    return value
                stale_value = value
        try:
            fetched = self._fetch_history(resolved, cls, canonical, lookback_days, limit, now)
        except (MarketError, FetchError) as exc:
            if stale_value is not None:
                fallback = dict(stale_value)
                notes = list(fallback.get("notes") or [])
                notes.append("Served from an expired local cache after provider failure.")
                fallback["notes"] = notes
                return fallback
            raise MarketError(str(exc)) from exc

        bars = _clean_bars(fetched.get("bars") or [])
        bars = _filter_bars(bars, canonical, lookback_days, limit, now)
        notes = list(fetched.get("notes") or [])
        result = {
            "symbol": resolved,
            "asset_class": cls,
            "interval": canonical,
            "bars": bars,
            "provider": fetched.get("provider", ""),
            "delay": fetched.get("delay", "eod"),
            "notes": notes,
        }
        if ttl:
            self.cache.set(cache_key, result, ttl)
        return result

    def _fetch_history(
        self, symbol: str, cls: str, interval: str,
        lookback_days: int | None, limit: int | None, now: float,
    ) -> dict[str, Any]:
        if cls == "crypto":
            return self._crypto_history(symbol, interval, lookback_days, now)
        return self._equity_history(symbol, interval, lookback_days, limit, now)

    def _crypto_history(self, symbol: str, interval: str,
                        lookback_days: int | None, now: float) -> dict[str, Any]:
        since = now - lookback_days * 86400.0 if lookback_days else None
        errors: list[str] = []
        if interval in _p._COINBASE_GRANULARITY:
            try:
                bars = _p.coinbase_candles(self.transport, symbol, interval, since=since)
                return {
                    "bars": bars,
                    "provider": "coinbase",
                    "delay": "realtime",
                    "notes": [
                        "Crypto bars use UTC interval starts; Coinbase Exchange returns at most "
                        "300 most recent candles per interval."
                    ],
                }
            except FetchError as exc:
                errors.append(str(exc))
        if interval in _p._KRAKEN_INTERVAL:
            try:
                bars = _p.kraken_candles(self.transport, symbol, interval, since=since)
                return {
                    "bars": bars,
                    "provider": "kraken",
                    "delay": "realtime",
                    "notes": [
                        "Crypto bars use UTC interval starts; Kraken OHLC returns at most "
                        "720 most recent bars per request."
                    ],
                }
            except FetchError as exc:
                errors.append(str(exc))
        if not errors:
            raise MarketError(
                f"No keyless crypto history provider supports interval {interval} for {symbol}."
            )
        raise MarketError(f"All crypto history providers failed for {symbol}: " + "; ".join(errors))

    def _equity_history(self, symbol: str, interval: str,
                        lookback_days: int | None, limit: int | None,
                        now: float) -> dict[str, Any]:
        intraday = interval in INTRADAY_INTERVALS
        errors: list[str] = []
        configured = 0
        resample_note = None
        if interval == "1w":
            resample_note = "Weekly bars aggregated locally from daily EOD bars."
        elif interval == "1M":
            resample_note = "Monthly bars aggregated locally from daily EOD bars."

        td_key = self._secret(_p.ENV_TWELVE_DATA)
        if td_key:
            configured += 1
            outputsize = _td_outputsize(interval, lookback_days, limit)
            try:
                bars = _p.twelvedata_history(
                    self.transport, symbol, interval, outputsize, td_key, now=now
                )
                delay = "eod" if interval in ("1d", "1w", "1M") else "realtime"
                return {
                    "bars": bars,
                    "provider": "twelvedata",
                    "delay": delay,
                    "notes": [
                        "Twelve Data time_series (unadjusted); free plans have credit limits "
                        "(8 credits/min)."
                    ],
                }
            except FetchError as exc:
                errors.append(str(exc))

        if intraday:
            if configured == 0:
                raise MarketError(
                    f"Intraday equity history for {symbol} needs {_p.ENV_TWELVE_DATA}; "
                    "daily/weekly/monthly also work with an FMP or Alpha Vantage key."
                )
            raise MarketError(
                f"All equity history providers failed for {symbol}: " + "; ".join(errors)
            )

        fmp_key = self._secret(_p.ENV_FMP)
        if fmp_key:
            configured += 1
            days = _fmp_lookback_days(interval, lookback_days, limit)
            end_day = datetime.fromtimestamp(now, UTC).date()
            start_day = end_day - timedelta(days=days)
            try:
                bars = _p.fmp_history(
                    self.transport, symbol, start_day.isoformat(), end_day.isoformat(), fmp_key
                )
                notes = ["FMP stable historical-price-eod/full: unadjusted end-of-day bars."]
                if interval in ("1w", "1M"):
                    bars = _p.resample_daily_bars(bars, interval)
                    notes.append(str(resample_note))
                return {
                    "bars": bars,
                    "provider": "fmp",
                    "delay": "eod",
                    "notes": notes,
                }
            except FetchError as exc:
                errors.append(str(exc))

        av_key = self._secret(_p.ENV_ALPHA_VANTAGE)
        if av_key:
            configured += 1
            try:
                bars = _p.alphavantage_history(self.transport, symbol, av_key)
                notes = [
                    "Alpha Vantage TIME_SERIES_DAILY compact: at most the latest 100 daily "
                    "bars, unadjusted; free tier 25 requests/day."
                ]
                if interval in ("1w", "1M"):
                    bars = _p.resample_daily_bars(bars, interval)
                    notes.append(str(resample_note))
                return {
                    "bars": bars,
                    "provider": "alphavantage",
                    "delay": "eod",
                    "notes": notes,
                }
            except FetchError as exc:
                errors.append(str(exc))

        if configured == 0:
            raise MarketError(
                f"No equity history provider is configured for {symbol}. Set one of "
                f"{_p.ENV_TWELVE_DATA}, {_p.ENV_FMP} or {_p.ENV_ALPHA_VANTAGE}."
            )
        raise MarketError(f"All equity history providers failed for {symbol}: " + "; ".join(errors))

    # ── search ─────────────────────────────────────────────────────────────

    def search(self, query: str, asset_class: str = "auto") -> list[dict[str, Any]]:
        text = str(query or "").strip()
        if not text:
            raise ValueError("query must not be empty")
        if len(text) > 80:
            text = text[:80]
        cls = resolve_asset_class(asset_class, self.default_asset_class)
        if cls == "fx":
            raise MarketError(
                "Symbol search is not available for FX pairs; pass a pair to market_quote "
                "instead (for example EUR/USD)."
            )
        now = float(self._clock())
        cache_key = f"search:v1:{cls}:{text.lower()}"
        ttl = self._ttl("search")
        cached = self.cache.get(cache_key, ttl) if ttl else None
        if cached is not None:
            value, fresh = cached
            if fresh and isinstance(value, list):
                return value

        results: list[dict[str, Any]] = []
        errors: list[str] = []
        if cls in ("auto", "crypto"):
            try:
                results.extend(self._search_crypto(text, now))
            except (FetchError, MarketError) as exc:
                errors.append(str(exc))
        if cls in ("auto", "equity", "etf", "index"):
            try:
                results.extend(self._search_equities(text, cls))
            except (FetchError, MarketError) as exc:
                errors.append(str(exc))
        if not results and errors:
            raise MarketError("; ".join(errors))
        cleaned = _dedupe_results(results)[:MAX_SEARCH_RESULTS]
        if ttl:
            self.cache.set(cache_key, cleaned, ttl)
        return cleaned

    def _coinbase_catalog(self, now: float) -> list[dict[str, Any]]:
        ttl = self._ttl("catalog")
        cache_key = "catalog:v1:coinbase:products"
        if ttl:
            cached = self.cache.get(cache_key, ttl)
            if cached is not None:
                value, fresh = cached
                if fresh and isinstance(value, list):
                    return value
        raw = _p.coinbase_products(self.transport)
        trimmed = [
            {
                "id": str(item.get("id") or ""),
                "base_currency": str(item.get("base_currency") or ""),
                "quote_currency": str(item.get("quote_currency") or ""),
                "display_name": str(item.get("display_name") or item.get("id") or ""),
                "status": str(item.get("status") or ""),
            }
            for item in raw
            if item.get("id")
        ]
        if ttl:
            self.cache.set(cache_key, trimmed, ttl)
        return trimmed

    def _search_crypto(self, query: str, now: float) -> list[dict[str, Any]]:
        needle = query.lower()
        products = self._coinbase_catalog(now)
        matches: list[tuple[int, dict[str, Any]]] = []
        for item in products:
            if item.get("status") and item.get("status") != "online":
                continue
            symbol = item.get("id", "")
            base = item.get("base_currency", "")
            display = item.get("display_name", symbol)
            quote_currency = item.get("quote_currency", "")
            haystacks = (symbol.lower(), base.lower(), display.lower())
            if not any(needle in value for value in haystacks):
                continue
            exact = 0 if needle in (symbol.lower(), base.lower()) else 1
            record = {
                "symbol": symbol,
                "name": display or symbol,
                "exchange": "Coinbase",
                "asset_class": "crypto",
            }
            if quote_currency:
                record["currency"] = quote_currency.upper()
            matches.append((exact, record))
        matches.sort(key=lambda pair: (pair[0], pair[1]["symbol"]))
        return [record for _, record in matches]

    def _search_equities(self, query: str, cls: str) -> list[dict[str, Any]]:
        errors: list[str] = []
        configured = 0
        providers: list[tuple[str, str, Any]] = []
        key = self._secret(_p.ENV_TWELVE_DATA)
        if key:
            providers.append(("twelvedata", key, _p.twelvedata_search))
        key = self._secret(_p.ENV_FINNHUB)
        if key:
            providers.append(("finnhub", key, _p.finnhub_search))
        key = self._secret(_p.ENV_FMP)
        if key:
            providers.append(("fmp", key, _p.fmp_search))
        configured = len(providers)
        if configured == 0:
            raise MarketError(
                "Equity symbol search needs one of "
                f"{_p.ENV_TWELVE_DATA}, {_p.ENV_FINNHUB} or {_p.ENV_FMP}; "
                "crypto search works without a key."
            )
        for name, key, fetch in providers:
            try:
                rows = fetch(self.transport, query, key)
            except FetchError as exc:
                errors.append(str(exc))
                continue
            if cls in ("etf", "index"):
                rows = [row for row in rows if row.get("asset_class") == cls]
            return rows
        raise MarketError(f"All equity search providers failed for {query!r}: " + "; ".join(errors))

    # ── FX conversion ──────────────────────────────────────────────────────

    def convert(
        self,
        amount: Any,
        from_currency: str | None = "USD",
        to_currency: str | None = None,
        date: str | None = None,
    ) -> dict[str, Any]:
        value = finite_number(amount, "amount")
        base = currency_code(from_currency or self.fiat_base, "from_currency")
        if to_currency is None or not str(to_currency).strip():
            raise ValueError("to_currency is required")
        quote = currency_code(to_currency, "to_currency")
        now = float(self._clock())
        today = datetime.fromtimestamp(now, UTC).date()
        date_str = validate_date_arg(date, today=today)
        if base == quote:
            reference = date_str or today.isoformat()
            return {
                "amount": value,
                "rate": 1.0,
                "converted": round_number(value, 6),
                "date": reference,
                "provider": "identity",
                "delay": "eod",
            }
        info = self._fx_rate(base, quote, date_str, now)
        rate = float(info["rate"])
        return {
            "amount": value,
            "rate": round_number(rate, 10),
            "converted": round_number(value * rate, 6),
            "date": str(info.get("date") or date_str or today.isoformat()),
            "provider": str(info.get("provider") or "frankfurter"),
            "delay": "eod",
        }

    def _fx_rate(self, base: str, quote: str, date_str: str | None, now: float) -> dict[str, Any]:
        cache_key = f"fx:v1:{base}:{quote}:{date_str or 'latest'}"
        ttl = self._ttl("fx")
        cached = self.cache.get(cache_key, ttl) if ttl else None
        stale_value: dict[str, Any] | None = None
        if cached is not None:
            value, fresh = cached
            if isinstance(value, dict) and as_float(value.get("rate")) is not None:
                if fresh:
                    return value
                stale_value = value
        errors: list[str] = []
        attempts: list[Any] = [
            ("frankfurter", lambda: _p.frankfurter_rate(self.transport, base, quote, date_str)),
        ]
        if date_str is None:
            attempts.append(("ecb", lambda: _p.ecb_rate(self.transport, base, quote)))
        if {base, quote} == {"USD", "CAD"}:
            attempts.append(("bank_of_canada", lambda: _p.boc_rate(self.transport, base, quote, date_str)))
        for name, call in attempts:
            try:
                info = call()
            except FetchError as exc:
                if exc.kind == "no_data":
                    errors.append(str(exc))
                else:
                    errors.append(str(exc))
                continue
            if ttl:
                self.cache.set(cache_key, info, ttl)
            return info
        if stale_value is not None:
            return stale_value
        raise MarketError(f"All FX providers failed for {base}/{quote}: " + "; ".join(errors))

    # ── provider inventory ─────────────────────────────────────────────────

    def providers(self) -> list[dict[str, Any]]:
        def configured(env: str) -> bool:
            return bool(self._secret(env))

        return [
            {
                "id": "coinbase",
                "kind": ["quote", "history", "search", "crypto"],
                "key_env": None,
                "configured": True,
                "free_limits_text": "Public Exchange API, no key; ~10 requests/s per IP; candles limited to 300 recent bars",
                "delay": "realtime",
            },
            {
                "id": "kraken",
                "kind": ["quote", "history", "crypto"],
                "key_env": None,
                "configured": True,
                "free_limits_text": "Public API, no key; ~1 request/s; OHLC limited to 720 recent bars",
                "delay": "realtime",
            },
            {
                "id": "finnhub",
                "kind": ["quote", "search"],
                "key_env": _p.ENV_FINNHUB,
                "configured": configured(_p.ENV_FINNHUB),
                "free_limits_text": "Free tier: 60 API calls/min; US stock realtime quotes",
                "delay": "realtime",
            },
            {
                "id": "twelvedata",
                "kind": ["quote", "history", "search"],
                "key_env": _p.ENV_TWELVE_DATA,
                "configured": configured(_p.ENV_TWELVE_DATA),
                "free_limits_text": "Free tier: 8 API credits/min (one credit per symbol per endpoint)",
                "delay": "realtime",
            },
            {
                "id": "fmp",
                "kind": ["quote", "history", "search"],
                "key_env": _p.ENV_FMP,
                "configured": configured(_p.ENV_FMP),
                "free_limits_text": "Free tier: 250 requests/day",
                "delay": "eod",
            },
            {
                "id": "alphavantage",
                "kind": ["quote", "history"],
                "key_env": _p.ENV_ALPHA_VANTAGE,
                "configured": configured(_p.ENV_ALPHA_VANTAGE),
                "free_limits_text": "Free tier: 25 requests/day; daily history compact = 100 bars",
                "delay": "eod",
            },
            {
                "id": "frankfurter",
                "kind": ["fx"],
                "key_env": None,
                "configured": True,
                "free_limits_text": "Free, no key; ECB daily reference rates (~30 currencies), historical by date",
                "delay": "eod",
            },
            {
                "id": "ecb",
                "kind": ["fx"],
                "key_env": None,
                "configured": True,
                "free_limits_text": "Free daily reference XML, no key; EUR-based, latest business day only",
                "delay": "eod",
            },
            {
                "id": "bank_of_canada",
                "kind": ["fx"],
                "key_env": None,
                "configured": True,
                "free_limits_text": "Valet API, no key; daily USD/CAD average rate",
                "delay": "eod",
            },
        ]


# ── helpers ────────────────────────────────────────────────────────────────────


def _positive_int(value: Any, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if number < minimum or number > maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return number


def _clean_bars(bars: list[Any]) -> list[dict[str, Any]]:
    """Sort ascending by timestamp and drop duplicate timestamps (last one wins)."""
    by_time: dict[str, dict[str, Any]] = {}
    for bar in bars:
        if not isinstance(bar, dict):
            continue
        t = str(bar.get("t") or "")
        if t:
            by_time[t] = bar
    return [by_time[t] for t in sorted(by_time)]


def _filter_bars(
    bars: list[dict[str, Any]], interval: str, lookback_days: int | None,
    limit: int | None, now: float,
) -> list[dict[str, Any]]:
    out = bars
    if lookback_days is not None:
        cutoff = now - lookback_days * 86400.0
        if interval in ("1d", "1w", "1M"):
            cutoff = math.floor(cutoff / 86400.0) * 86400.0
        filtered: list[dict[str, Any]] = []
        for bar in out:
            parsed = parse_iso_utc(bar.get("t"))
            if parsed is not None and parsed.timestamp() >= cutoff:
                filtered.append(bar)
        out = filtered
    if limit is not None and len(out) > limit:
        out = out[-limit:]
    return out


def _td_outputsize(interval: str, lookback_days: int | None, limit: int | None) -> int:
    requested = int(limit) if limit else 0
    needed = 0
    if lookback_days:
        if interval == "1m":
            per_day = 1440
        elif interval == "5m":
            per_day = 288
        elif interval == "15m":
            per_day = 96
        elif interval == "30m":
            per_day = 48
        elif interval == "1h":
            per_day = 24
        elif interval == "4h":
            per_day = 6
        elif interval == "1w":
            per_day = None
        elif interval == "1M":
            per_day = None
        else:
            per_day = 1
        if interval == "1w":
            needed = math.ceil(lookback_days / 7) + 5
        elif interval == "1M":
            needed = math.ceil(lookback_days / 30) + 3
        else:
            needed = int(lookback_days * per_day) + 5
    want = max(requested or DEFAULT_HISTORY_LIMIT, needed, 100)
    return max(1, min(5000, want))


def _fmp_lookback_days(interval: str, lookback_days: int | None, limit: int | None) -> int:
    if lookback_days:
        # Extra days cover weekends/holidays and the resampling period.
        return min(3650, max(1, int(lookback_days) + 10))
    count = int(limit) if limit else DEFAULT_HISTORY_LIMIT
    if interval == "1w":
        days = max(60, count * 8)
    elif interval == "1M":
        days = max(90, count * 32)
    else:
        days = max(30, count * 2)
    return min(3650, max(1, int(days)))


def _dedupe_results(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, Any]] = []
    for row in results:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("symbol") or "").strip()
        if not symbol:
            continue
        key = (symbol.upper(), str(row.get("exchange") or "").lower())
        if key in seen:
            continue
        seen.add(key)
        clean = {
            "symbol": symbol,
            "name": str(row.get("name") or symbol),
            "exchange": str(row.get("exchange") or ""),
            "asset_class": str(row.get("asset_class") or "equity"),
        }
        currency = row.get("currency")
        if isinstance(currency, str) and currency.strip():
            clean["currency"] = currency.strip().upper()
        out.append(clean)
    return out
