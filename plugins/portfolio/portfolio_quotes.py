"""Optional market quotes and FX rates for the Portfolio plugin.

Every outbound request goes through ``services.http.request`` (the host applies
its network policy and SSRF checks).  Nothing is fetched for a symbol priced
manually, and every failure degrades to a cached or manual price or the cost
basis with an explicit ``priced_by`` / ``stale`` marker — valuation never
depends on the network being available.

Providers (all optional, keys from the profile's declared ``optional_env``):

* Coinbase Exchange public ticker — crypto, keyless
* Finnhub — ``EVA_FINANCE_FINNHUB_API_KEY``
* Twelve Data — ``EVA_FINANCE_TWELVE_DATA_API_KEY``
* Financial Modeling Prep — ``EVA_FINANCE_FMP_API_KEY``
* Alpha Vantage — ``EVA_FINANCE_ALPHA_VANTAGE_API_KEY``

FX: Frankfurter (ECB reference rates), keyless — current and historical
(trade-date) lookups, cached in SQLite.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote as url_quote, urlencode

from .portfolio_math import (
    ONE,
    ZERO,
    FxRate,
    fmt_rate,
    is_crypto_symbol,
    now_utc,
    parse_iso_datetime,
)

PROVIDER_ENV = {
    "finnhub": "EVA_FINANCE_FINNHUB_API_KEY",
    "twelve_data": "EVA_FINANCE_TWELVE_DATA_API_KEY",
    "fmp": "EVA_FINANCE_FMP_API_KEY",
    "alpha_vantage": "EVA_FINANCE_ALPHA_VANTAGE_API_KEY",
}
PROVIDER_ORDER = ("finnhub", "twelve_data", "fmp", "alpha_vantage")

COINBASE_TICKER = "https://api.exchange.coinbase.com/products/{product}/ticker"
FINNHUB_QUOTE = "https://finnhub.io/api/v1/quote?{query}"
TWELVE_PRICE = "https://api.twelvedata.com/price?{query}"
FMP_STABLE = "https://financialmodelingprep.com/stable/quote?{query}"
FMP_V3 = "https://financialmodelingprep.com/api/v3/quote/{symbol}?{query}"
ALPHA_VANTAGE = "https://www.alphavantage.co/query?{query}"
FRANKFURTER_LATEST = "https://api.frankfurter.dev/v1/latest?{query}"
FRANKFURTER_DATE = "https://api.frankfurter.dev/v1/{day}?{query}"

USER_AGENT = "Eva-Portfolio/0.1.0"
PRODUCT_RE = re.compile(r"^[A-Z0-9]{1,15}-[A-Z0-9]{2,8}$")


@dataclass(frozen=True)
class PriceQuote:
    price: Decimal
    priced_by: str
    priced_at: str
    stale: bool = False
    stale_reason: str = ""
    from_cache: bool = False


@dataclass(frozen=True)
class QuoteFetch:
    price: Decimal
    source: str
    quoted_at: str


def _secret(services: Any, name: str) -> str:
    try:
        value = services.secrets.get(name)
    except Exception:
        return ""
    return str(value).strip() if value else ""


def _now_iso() -> str:
    return now_utc().replace(microsecond=0).isoformat()


def _to_price(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        price = Decimal(str(value).strip().replace(",", ""))
    except (InvalidOperation, ValueError):
        return None
    if not price.is_finite() or price <= 0:
        return None
    return price


def _get_json(services: Any, url: str, timeout: float = 15.0) -> Any:
    """GET a JSON document through the host HTTP service; ``None`` on any failure."""
    try:
        response = services.http.request(
            "GET",
            url,
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            timeout=timeout,
        )
    except Exception:
        return None
    status = getattr(response, "status", 0)
    if status != 200:
        return None
    try:
        body = response.body if hasattr(response, "body") else response.content
        return json.loads(body.decode("utf-8") if isinstance(body, (bytes, bytearray)) else str(body))
    except Exception:
        return None


def _parse_quoted_at(value: Any) -> str:
    """Normalise a provider timestamp to an ISO-8601 UTC string."""
    if value is None:
        return _now_iso()
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            dt = datetime.fromtimestamp(float(value), tz=timezone.utc)
            return dt.replace(microsecond=0).isoformat()
        text = str(value).strip()
        if not text:
            return _now_iso()
        if text.isdigit():
            dt = datetime.fromtimestamp(int(text), tz=timezone.utc)
            return dt.replace(microsecond=0).isoformat()
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()
    except Exception:
        return _now_iso()


# ── provider adapters ───────────────────────────────────────────────────────


def _coinbase_product(symbol: str, currency: str) -> str | None:
    product = symbol.upper()
    if "-" not in product:
        product = f"{product}-{currency.upper()}"
    if not PRODUCT_RE.match(product):
        return None
    return product


def fetch_coinbase(services: Any, symbol: str, currency: str) -> QuoteFetch | None:
    product = _coinbase_product(symbol, currency)
    if not product:
        return None
    url = COINBASE_TICKER.format(product=url_quote(product, safe="-"))
    data = _get_json(services, url)
    if not isinstance(data, dict):
        return None
    price = _to_price(data.get("price"))
    if price is None:
        return None
    return QuoteFetch(price, "coinbase", _parse_quoted_at(data.get("time")))


def fetch_finnhub(services: Any, symbol: str, key: str) -> QuoteFetch | None:
    query = urlencode({"symbol": symbol, "token": key})
    data = _get_json(services, FINNHUB_QUOTE.format(query=query))
    if not isinstance(data, dict):
        return None
    price = _to_price(data.get("c"))
    if price is None:
        return None
    quoted_at = _parse_quoted_at(data.get("t")) if data.get("t") else _now_iso()
    return QuoteFetch(price, "finnhub", quoted_at)


def fetch_twelve_data(services: Any, symbol: str, key: str) -> QuoteFetch | None:
    query = urlencode({"symbol": symbol, "apikey": key})
    data = _get_json(services, TWELVE_PRICE.format(query=query))
    if not isinstance(data, dict):
        return None
    price = _to_price(data.get("price"))
    if price is None:
        return None
    return QuoteFetch(price, "twelve_data", _parse_quoted_at(data.get("timestamp")))


def fetch_fmp(services: Any, symbol: str, key: str) -> QuoteFetch | None:
    # FMP's current "stable" endpoint; fall back to the legacy v3 shape.
    query = urlencode({"symbol": symbol, "apikey": key})
    candidates = [
        FMP_STABLE.format(query=query),
        FMP_V3.format(symbol=url_quote(symbol, safe=""), query=urlencode({"apikey": key})),
    ]
    for url in candidates:
        data = _get_json(services, url)
        rows = data if isinstance(data, list) else None
        if not rows and isinstance(data, dict):
            # some accounts return a single object or an error envelope
            rows = [data] if "price" in data else None
        if rows:
            row = rows[0]
            if isinstance(row, dict):
                price = _to_price(row.get("price"))
                if price is not None:
                    quoted_at = _parse_quoted_at(row.get("timestamp")) if row.get("timestamp") else _now_iso()
                    return QuoteFetch(price, "fmp", quoted_at)
    return None


def fetch_alpha_vantage(services: Any, symbol: str, key: str) -> QuoteFetch | None:
    query = urlencode({"function": "GLOBAL_QUOTE", "symbol": symbol, "apikey": key})
    data = _get_json(services, ALPHA_VANTAGE.format(query=query))
    if not isinstance(data, dict):
        return None
    quote_block = data.get("Global Quote")
    if not isinstance(quote_block, dict):
        return None
    price = _to_price(quote_block.get("05. price"))
    if price is None:
        return None
    quoted_at = _parse_quoted_at(quote_block.get("07. latest trading day"))
    return QuoteFetch(price, "alpha_vantage", quoted_at)


def fetch_quote(
    services: Any, symbol: str, currency: str, asset_class: str | None = None
) -> QuoteFetch | None:
    """Try the keyless crypto ticker (for crypto) and keyed providers in order."""
    crypto_like = (asset_class or "").lower() == "crypto" or is_crypto_symbol(symbol)
    if crypto_like:
        result = fetch_coinbase(services, symbol, currency)
        if result is not None:
            return result
    for provider in PROVIDER_ORDER:
        key = _secret(services, PROVIDER_ENV[provider])
        if not key:
            continue
        try:
            if provider == "finnhub":
                result = fetch_finnhub(services, symbol, key)
            elif provider == "twelve_data":
                result = fetch_twelve_data(services, symbol, key)
            elif provider == "fmp":
                result = fetch_fmp(services, symbol, key)
            else:
                result = fetch_alpha_vantage(services, symbol, key)
        except Exception:
            result = None
        if result is not None:
            return result
    return None


# ── price resolution with manual override + SQLite cache ────────────────────


def _parse_ts(value: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


class QuoteResolver:
    """Resolve one position's unit price: manual → provider/cache → cost."""

    def __init__(self, services: Any, db: Any, base_currency: str, ttl_seconds: int) -> None:
        self.services = services
        self.db = db
        self.base_currency = base_currency
        self.ttl = max(0, int(ttl_seconds))
        self.requests_used = 0

    def _is_fresh(self, fetched_at: str, now: datetime) -> bool:
        if self.ttl <= 0:
            return False
        parsed = _parse_ts(fetched_at)
        if parsed is None:
            return False
        age = (now - parsed).total_seconds()
        return 0 <= age <= self.ttl

    def _age_label(self, fetched_at: str, now: datetime) -> str:
        parsed = _parse_ts(fetched_at)
        if parsed is None:
            return "unknown age"
        seconds = max(0, int((now - parsed).total_seconds()))
        if seconds >= 86400:
            return f"{seconds // 86400}d old"
        if seconds >= 3600:
            return f"{seconds // 3600}h old"
        if seconds >= 60:
            return f"{seconds // 60}m old"
        return f"{seconds}s old"

    def resolve(self, symbol: str, currency: str, asset_class: str | None, cost_hint: Decimal) -> PriceQuote:
        symbol = symbol.upper()
        currency = currency.upper()
        now = now_utc()

        manual = self.db.get_manual_price(symbol, currency)
        if manual is not None:
            try:
                manual_price = Decimal(str(manual["price"]))
            except (InvalidOperation, ValueError):
                manual_price = None
            if (
                manual_price is not None
                and manual_price.is_finite()
                and manual_price >= 0
            ):
                return PriceQuote(manual_price, "manual", str(manual["as_of"]), False, "")

        cached = self.db.get_quote_cache(symbol, currency)
        if cached is not None and self._is_fresh(cached["fetched_at"], now):
            price = _to_price(cached["price"])
            if price is not None:
                return PriceQuote(
                    price,
                    str(cached["source"]),
                    str(cached["quoted_at"]),
                    False,
                    "",
                    from_cache=True,
                )

        fetched = fetch_quote(self.services, symbol, currency, asset_class)
        if fetched is not None:
            self.requests_used += 1
            now_iso = now.replace(microsecond=0).isoformat()
            self.db.put_quote_cache(
                symbol=symbol,
                currency=currency,
                price=fmt_rate(fetched.price),
                source=fetched.source,
                quoted_at=fetched.quoted_at,
                fetched_at=now_iso,
            )
            self.db.commit()
            return PriceQuote(fetched.price, fetched.source, fetched.quoted_at, False, "")

        if cached is not None:
            price = _to_price(cached["price"])
            if price is not None:
                return PriceQuote(
                    price,
                    str(cached["source"]),
                    str(cached["quoted_at"]),
                    True,
                    f"provider unavailable; using cached quote {self._age_label(cached['fetched_at'], now)} (TTL {self.ttl}s)",
                    from_cache=True,
                )

        return PriceQuote(
            cost_hint if cost_hint > 0 else ZERO,
            "cost",
            now.replace(microsecond=0).isoformat(),
            True,
            "no provider quote, cache entry or manual price; priced at cost basis",
        )


# ── FX (Frankfurter / ECB) ──────────────────────────────────────────────────


class FxService:
    """Currency→base rates with SQLite cache and historical trade-date lookups."""

    def __init__(self, services: Any, db: Any, base_currency: str, ttl_seconds: int) -> None:
        self.services = services
        self.db = db
        self.base = base_currency.upper()
        self.ttl = max(0, int(ttl_seconds))
        self._memo: dict[tuple[str, str], FxRate] = {}
        self.fallbacks: list[dict[str, Any]] = []

    def _fresh(self, fetched_at: str, now: datetime) -> bool:
        if self.ttl <= 0:
            return False
        parsed = _parse_ts(fetched_at)
        if parsed is None:
            return False
        age = (now - parsed).total_seconds()
        return 0 <= age <= self.ttl

    def _record_fallback(self, currency: str, on_date: date | None, quote: FxRate) -> None:
        entry = {
            "currency": currency,
            "date": on_date.isoformat() if on_date else "current",
            "rate": fmt_rate(quote.rate),
            "source": quote.source,
        }
        if entry not in self.fallbacks:
            self.fallbacks.append(entry)

    def _fetch_frankfurter(self, currency: str, day: date | None) -> tuple[Decimal, str | None] | None:
        if day is None:
            url = FRANKFURTER_LATEST.format(query=urlencode({"base": currency, "symbols": self.base}))
        else:
            url = FRANKFURTER_DATE.format(
                day=day.isoformat(), query=urlencode({"base": currency, "symbols": self.base})
            )
        data = _get_json(self.services, url)
        if not isinstance(data, dict):
            return None
        rates = data.get("rates")
        if not isinstance(rates, dict):
            return None
        value = rates.get(self.base)
        if value is None:
            value = rates.get(self.base.upper())
        try:
            rate = Decimal(str(value))
        except (InvalidOperation, ValueError):
            return None
        if not rate.is_finite() or rate <= 0:
            return None
        effective = data.get("date")
        return rate, (str(effective) if effective else None)

    def rate(self, currency: str, on_date: date | None = None) -> FxRate:
        currency = currency.upper()
        if currency == self.base:
            return FxRate(ONE, "same", None, False)
        key = (currency, on_date.isoformat() if on_date else "latest")
        if key in self._memo:
            return self._memo[key]

        now = now_utc()
        cache_key = "latest" if on_date is None else on_date.isoformat()
        cached = self.db.get_fx_cache(currency, self.base, cache_key)
        if cached is not None:
            fresh = self._fresh(cached["fetched_at"], now) if on_date is None else True
            if fresh:
                try:
                    rate = Decimal(str(cached["rate"]))
                except (InvalidOperation, ValueError):
                    rate = ZERO
                if rate > 0:
                    result = FxRate(rate, str(cached["source"]), cached.get("effective_date"), False)
                    self._memo[key] = result
                    return result

        fetched = self._fetch_frankfurter(currency, on_date)
        if fetched is None and on_date is not None:
            # step back a couple of days for dates before the first ECB publication
            for back in (1, 2):
                fetched = self._fetch_frankfurter(currency, on_date - timedelta(days=back))
                if fetched is not None:
                    break
        if fetched is not None:
            rate, effective = fetched
            now_iso = now.replace(microsecond=0).isoformat()
            self.db.put_fx_cache(
                base=currency,
                quote=self.base,
                date_key=cache_key,
                effective_date=effective,
                rate=fmt_rate(rate),
                source="frankfurter",
                fetched_at=now_iso,
            )
            self.db.commit()
            result = FxRate(rate, "frankfurter", effective, False)
            self._memo[key] = result
            return result

        if on_date is not None:
            # Trade-date rate unavailable: fall back to current FX, disclosed.
            current = self.rate(currency, None)
            if current.source == "frankfurter":
                source = "frankfurter-current-fallback"
            elif current.source == "unavailable":
                source = "unavailable"
            else:
                source = f"{current.source}-current-fallback"
            result = FxRate(current.rate, source, current.as_of, True)
            self._record_fallback(currency, on_date, result)
            self._memo[key] = result
            return result

        if cached is not None:
            try:
                rate = Decimal(str(cached["rate"]))
            except (InvalidOperation, ValueError):
                rate = ZERO
            if rate > 0:
                result = FxRate(rate, str(cached["source"]), cached.get("effective_date"), True)
                self._record_fallback(currency, None, result)
                self._memo[key] = result
                return result

        result = FxRate(ONE, "unavailable", None, True)
        self._record_fallback(currency, None, result)
        self._memo[key] = result
        return result


__all__ = [
    "PROVIDER_ENV",
    "PROVIDER_ORDER",
    "PriceQuote",
    "QuoteFetch",
    "QuoteResolver",
    "FxService",
    "fetch_quote",
    "fetch_coinbase",
]
