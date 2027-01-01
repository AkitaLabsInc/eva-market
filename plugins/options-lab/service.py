"""OptionsService: provider chain, cache/history plumbing and analytics assembly.

Network access happens only through ``services.http.request`` (never urllib), secrets
only through ``services.secrets.get``, settings through ``services.settings.get``, and
all local storage under ``services.data_dir`` after ``services.policy`` checks.
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

from hermes_sdk import HttpError

from . import bs, chains
from .cache import SqliteStore
from .chains import OptionsError

logger = logging.getLogger(__name__)

USER_AGENT = "EvaOptionsLab/0.1 (options-lab Eva plugin; +https://github.com/AkitaLabsInc/eva-market)"

CBOE_URL = "https://cdn-api.cboe.com/api/global/delayed_quotes/options/{symbol}.json"
DERIBIT_BOOK_URL = (
    "https://www.deribit.com/api/v2/public/get_book_summary_by_currency"
    "?currency={currency}&kind=option"
)
DERIBIT_INSTRUMENTS_URL = (
    "https://www.deribit.com/api/v2/public/get_instruments?currency={currency}&kind=option"
)
MARKETDATA_URL = "https://api.marketdata.app/v1/options/chain/{symbol}/?expiration=all"
MARKETDATA_KEY_ENV = "EVA_FINANCE_MARKETDATA_API_KEY"
MARKETDATA_KEY_URL = "https://www.marketdata.app/pricing/"

MAX_BODY_BYTES = 60 * 1024 * 1024
PROVIDERS = ("auto", "cboe", "deribit", "marketdata")

DEFAULT_RISK_FREE_RATE = 0.04
DEFAULT_DIVIDEND_YIELD = 0.0
DEFAULT_CHAIN_TTL = 120
DEFAULT_INSTRUMENTS_TTL = 21600
DEFAULT_MAX_ROWS = 500
DEFAULT_IV_WINDOW_DAYS = 365
DEFAULT_IV_MIN_SAMPLES = 20
MAX_IV = chains.MAX_IV

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _round(value: Any, places: int = 6) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    rounded = round(number, places)
    if rounded == 0.0:
        rounded = 0.0
    return rounded


def _parse_iso_date(value: Any, field: str = "expiry") -> date:
    text = str(value or "").strip()
    if not _ISO_DATE_RE.match(text):
        raise ValueError(f"{field} must be an ISO date YYYY-MM-DD")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{field} must be a valid ISO date YYYY-MM-DD") from exc


def _parse_iso_datetime(value: Any) -> datetime | None:
    try:
        text = str(value or "").strip().replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _ratio(numerator: float, denominator: float) -> float | None:
    if denominator <= 0:
        return None
    return _round(numerator / denominator, 4)


def atm_iv_for_rows(rows: list[dict[str, Any]], spot: float | None) -> dict[str, Any] | None:
    """ATM IV at the strike nearest *spot* that has at least one valid IV."""
    if spot is None or spot <= 0:
        return None
    by_strike: dict[float, dict[str, float]] = {}
    for row in rows:
        iv = row.get("iv")
        if iv is None or not (0 < iv <= MAX_IV):
            continue
        by_strike.setdefault(float(row["strike"]), {})[str(row["type"])] = float(iv)
    if not by_strike:
        return None
    strike = min(by_strike, key=lambda k: (abs(k - spot), k))
    sides = by_strike[strike]
    call_iv = sides.get("call")
    put_iv = sides.get("put")
    values = [v for v in (call_iv, put_iv) if v is not None]
    if not values:
        return None
    iv = sum(values) / len(values)
    if call_iv is not None and put_iv is not None:
        source = "call+put"
    elif call_iv is not None:
        source = "call"
    else:
        source = "put"
    return {
        "strike": chains.clean_number(strike),
        "iv": _round(iv, 6),
        "iv_percent": _round(iv * 100.0, 2),
        "source": source,
        "method": "nearest_strike_to_spot",
    }


def max_pain_for_rows(rows: list[dict[str, Any]], spot: float | None = None) -> float | int | None:
    """Strike minimising total in-the-money open-interest payout at expiry.

    Uses O(n log n) prefix/suffix sums over sorted strikes. Returns the strike
    (closest to *spot* on ties), or None when the expiry has no open interest.
    """
    calls: dict[float, float] = {}
    puts: dict[float, float] = {}
    for row in rows:
        strike = row.get("strike")
        oi = row.get("open_interest")
        if strike is None or oi is None or oi <= 0:
            continue
        target = calls if row.get("type") == "call" else puts
        target[float(strike)] = target.get(float(strike), 0.0) + float(oi)
    strikes = sorted(set(calls) | set(puts))
    if not strikes:
        return None
    n = len(strikes)
    c_vals = [calls.get(k, 0.0) for k in strikes]
    p_vals = [puts.get(k, 0.0) for k in strikes]
    prefix_c = [0.0] * n
    prefix_cs = [0.0] * n
    running_c = 0.0
    running_cs = 0.0
    for i, strike in enumerate(strikes):
        running_c += c_vals[i]
        running_cs += c_vals[i] * strike
        prefix_c[i] = running_c
        prefix_cs[i] = running_cs
    suffix_p = [0.0] * n
    suffix_ps = [0.0] * n
    running_p = 0.0
    running_ps = 0.0
    for i in range(n - 1, -1, -1):
        strike = strikes[i]
        running_p += p_vals[i]
        running_ps += p_vals[i] * strike
        suffix_p[i] = running_p
        suffix_ps[i] = running_ps

    best_k: float | None = None
    best_pay: float | None = None
    for i, strike in enumerate(strikes):
        call_pay = strike * prefix_c[i] - prefix_cs[i]
        put_pay = suffix_ps[i] - strike * suffix_p[i]
        total = call_pay + put_pay
        if best_pay is None or total < best_pay - 1e-9:
            best_k, best_pay = strike, total
        elif abs(total - best_pay) <= 1e-9 and spot is not None and best_k is not None:
            if abs(strike - spot) < abs(best_k - spot) - 1e-12:
                best_k = strike
    return chains.clean_number(best_k)


class OptionsService:
    def __init__(self, services: Any, *, clock: Any = None) -> None:
        self.services = services
        if clock is None:
            self._now_ts = lambda: time.time()
        elif callable(clock):
            self._now_ts = clock
        else:
            fixed = float(clock)
            self._now_ts = lambda: fixed
        self.store = SqliteStore(services.data_dir, services, clock=self._now_ts)

    # ── time / settings ──────────────────────────────────────────────────────

    def _now(self) -> datetime:
        return datetime.fromtimestamp(float(self._now_ts()), tz=timezone.utc)

    def _now_iso(self) -> str:
        return self._now().strftime("%Y-%m-%dT%H:%M:%SZ")

    def _setting(self, key: str, default: Any) -> Any:
        try:
            value = self.services.settings.get(key)
        except Exception:  # noqa: BLE001 - settings failure falls back to default
            return default
        if value is None or isinstance(value, (bool, dict, list, tuple)):
            return default
        return value

    def _float_setting(self, key: str, default: float, low: float, high: float) -> float:
        try:
            value = float(self._setting(key, default))
        except (TypeError, ValueError):
            return default
        if not math.isfinite(value):
            return default
        return min(max(value, low), high)

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        try:
            value = int(float(self._setting(key, default)))
        except (TypeError, ValueError):
            return default
        return min(max(value, low), high)

    @property
    def risk_free_rate(self) -> float:
        return self._float_setting("risk_free_rate", DEFAULT_RISK_FREE_RATE, -0.05, 0.50)

    @property
    def dividend_yield(self) -> float:
        return self._float_setting("default_dividend_yield", DEFAULT_DIVIDEND_YIELD, 0.0, 0.50)

    @property
    def chain_ttl(self) -> int:
        return self._int_setting("chain_ttl_seconds", DEFAULT_CHAIN_TTL, 0, 3600)

    @property
    def deribit_instruments_ttl(self) -> int:
        return self._int_setting(
            "deribit_instruments_ttl_seconds", DEFAULT_INSTRUMENTS_TTL, 0, 604800
        )

    @property
    def max_rows(self) -> int:
        return self._int_setting("max_rows", DEFAULT_MAX_ROWS, 10, 5000)

    @property
    def iv_window_days(self) -> int:
        return self._int_setting("iv_rank_window_days", DEFAULT_IV_WINDOW_DAYS, 30, 1825)

    @property
    def iv_min_samples(self) -> int:
        return self._int_setting("iv_rank_min_samples", DEFAULT_IV_MIN_SAMPLES, 5, 250)

    # ── secrets / redaction ──────────────────────────────────────────────────

    def _secret(self, name: str) -> str:
        try:
            return str(self.services.secrets.get(name) or "").strip()
        except Exception:  # noqa: BLE001 - missing secrets service means no key
            return ""

    def _redact(self, text: Any, secret: str | None = None) -> str:
        out = str(text)
        if secret:
            out = out.replace(secret, "[REDACTED]")
        redaction = getattr(self.services, "redaction", None)
        if redaction is not None:
            try:
                out = str(redaction.redact(out))
            except Exception:  # noqa: BLE001
                pass
        return out

    # ── HTTP (only services.http.request) ────────────────────────────────────

    def _http_get(
        self, label: str, url: str, *, headers: dict[str, str] | None = None, secret: str | None = None
    ) -> tuple[int, bytes]:
        http = getattr(self.services, "http", None)
        if http is None:
            raise OptionsError(
                "network access is unavailable: this host did not provide services.http",
                reason="unavailable",
            )
        request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if headers:
            request_headers.update(headers)
        try:
            response = http.request("GET", url, headers=request_headers, timeout=30.0)
        except HttpError as exc:
            reason = "blocked" if getattr(exc, "reason", "failed") == "refused" else "unavailable"
            raise OptionsError(
                f"{label}: {self._redact(str(exc) or 'request failed', secret)}", reason=reason
            ) from exc
        except Exception as exc:  # noqa: BLE001 - host transport boundary
            raise OptionsError(
                f"{label}: request failed ({type(exc).__name__})", reason="unavailable"
            ) from exc
        status = int(getattr(response, "status", 0) or 0)
        body = bytes(getattr(response, "body", b"") or b"")
        if len(body) > MAX_BODY_BYTES:
            raise OptionsError(
                f"{label}: response exceeds the {MAX_BODY_BYTES // (1024 * 1024)} MiB limit",
                reason="unavailable",
            )
        return status, body

    # ── provider planning ────────────────────────────────────────────────────

    def _provider_plan(self, request: dict[str, Any], provider: str | None) -> list[str]:
        name = str(provider or "auto").strip().lower()
        if name not in PROVIDERS:
            raise ValueError(f"provider must be one of: {', '.join(PROVIDERS)}")
        crypto = request.get("crypto_currency")
        if name == "auto":
            if crypto:
                return [chains.SOURCE_DERIBIT]
            plan = [chains.SOURCE_CBOE]
            if self._secret(MARKETDATA_KEY_ENV):
                plan.append(chains.SOURCE_MARKETDATA)
            return plan
        if name == "deribit":
            if not crypto:
                raise ValueError(
                    "provider='deribit' supports crypto option currencies (BTC, ETH, USDC); "
                    f"'{request['symbol']}' is not one"
                )
            return [chains.SOURCE_DERIBIT]
        if crypto:
            raise ValueError(
                f"provider='{name}' supports US equity/index option chains only; use "
                "'deribit' (or provider='auto') for crypto options"
            )
        if name == "marketdata":
            if not self._secret(MARKETDATA_KEY_ENV):
                raise OptionsError(
                    "marketdata.app is not configured. Set EVA_FINANCE_MARKETDATA_API_KEY in "
                    "the profile .env (or use the keyless Cboe provider).",
                    reason="missing_api_key",
                )
            return [chains.SOURCE_MARKETDATA]
        return [chains.SOURCE_CBOE]

    # ── provider fetchers ────────────────────────────────────────────────────

    def _fetch_cboe(self, request: dict[str, Any], now_iso: str) -> dict[str, Any]:
        symbol = quote(str(request["cboe_symbol"]), safe="")
        url = CBOE_URL.format(symbol=symbol)
        status, body = self._http_get(
            "Cboe", url, headers={"Referer": "https://www.cboe.com/"}
        )
        if 200 <= status < 300:
            try:
                payload = json.loads(body.decode("utf-8", "replace"))
            except (ValueError, TypeError) as exc:
                raise OptionsError(
                    "Cboe returned a response that was not valid JSON", reason="parse"
                ) from exc
            return chains.parse_cboe_chain(payload, request, fetched_at=now_iso)
        if status in (403, 404):
            raise OptionsError(
                f"Cboe delayed-quotes endpoint returned no chain for "
                f"'{request['cboe_symbol']}' (HTTP {status}) — the symbol may not be optionable, "
                "or the CBOE CDN refused this host (the required Referer header was sent).",
                reason="not_found",
            )
        if 300 <= status < 400:
            raise OptionsError(
                f"Cboe returned an unexpected redirect (HTTP {status}); the endpoint may have moved",
                reason="unavailable",
            )
        raise OptionsError(f"Cboe delayed-quotes request failed (HTTP {status})", reason="unavailable")

    def _deribit_json(self, url: str, label: str) -> dict[str, Any]:
        status, body = self._http_get(f"Deribit {label}", url)
        text = body.decode("utf-8", "replace")
        try:
            payload = json.loads(text)
        except (ValueError, TypeError) as exc:
            if 200 <= status < 300:
                raise OptionsError(
                    f"Deribit {label} returned a response that was not valid JSON", reason="parse"
                ) from exc
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            error = payload["error"]
            message = str(error.get("message") or "request failed")
            detail = error.get("data")
            reason_text = detail.get("reason") if isinstance(detail, dict) else None
            if reason_text:
                message = f"{message}: {reason_text}"
            code = error.get("code")
            suffix = f" (code {code})" if code is not None else ""
            raise OptionsError(f"Deribit {label}: {message}{suffix}", reason="unavailable")
        if not (200 <= status < 300):
            if 300 <= status < 400:
                raise OptionsError(
                    f"Deribit {label} returned an unexpected redirect (HTTP {status})",
                    reason="unavailable",
                )
            raise OptionsError(f"Deribit {label} request failed (HTTP {status})", reason="unavailable")
        if not isinstance(payload, dict):
            raise OptionsError(f"Deribit {label} returned an unexpected response shape", reason="parse")
        return payload

    def _deribit_instruments(self, currency: str) -> tuple[dict[str, Any] | None, str | None]:
        key = f"deribit_instruments:v1:{currency}"
        ttl = self.deribit_instruments_ttl
        hit = self.store.get(key, ttl) if ttl > 0 else None
        if hit is not None and hit[1]:
            return hit[0], None  # type: ignore[return-value]
        url = DERIBIT_INSTRUMENTS_URL.format(currency=quote(currency, safe=""))
        try:
            payload = self._deribit_json(url, f"instruments for {currency}")
        except OptionsError as exc:
            if ttl > 0:
                stale = self.store.get(key, 10**12)
                if stale is not None:
                    return stale[0], f"using cached instruments ({exc})"  # type: ignore[return-value]
            return None, str(exc)
        if ttl > 0:
            self.store.set(key, payload, ttl)
        return payload, None

    def _fetch_deribit(self, request: dict[str, Any], now_iso: str) -> dict[str, Any]:
        currency = str(request["crypto_currency"])
        book_url = DERIBIT_BOOK_URL.format(currency=quote(currency, safe=""))
        book_payload = self._deribit_json(book_url, f"book summary for {currency}")
        instruments_payload, instrument_error = self._deribit_instruments(currency)
        return chains.parse_deribit_chain(
            book_payload,
            instruments_payload,
            currency,
            request,
            fetched_at=now_iso,
            instrument_error=instrument_error,
        )

    def _marketdata_key(self) -> str:
        return self._secret(MARKETDATA_KEY_ENV)

    def _fetch_marketdata(self, request: dict[str, Any], now_iso: str) -> dict[str, Any]:
        key = self._marketdata_key()
        if not key:
            raise OptionsError(
                "marketdata.app is not configured. Set EVA_FINANCE_MARKETDATA_API_KEY in the "
                "profile .env (or use the keyless Cboe provider).",
                reason="missing_api_key",
            )
        symbol = quote(str(request["cboe_symbol"] or request["symbol"]), safe="")
        url = MARKETDATA_URL.format(symbol=symbol) + "&token=" + quote(key, safe="")
        status, body = self._http_get("marketdata.app", url, secret=key)
        if status in (401, 403):
            raise OptionsError(
                f"marketdata.app rejected the API key (HTTP {status})", reason="unauthorized"
            )
        if 300 <= status < 400:
            raise OptionsError(
                f"marketdata.app returned an unexpected redirect (HTTP {status})", reason="unavailable"
            )
        if not (200 <= status < 300):
            raise OptionsError(
                f"marketdata.app request failed (HTTP {status})", reason="unavailable"
            )
        try:
            payload = json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise OptionsError(
                "marketdata.app returned a response that was not valid JSON", reason="parse"
            ) from exc
        try:
            chain = chains.parse_marketdata_chain(payload, request, fetched_at=now_iso)
        except OptionsError as exc:
            raise OptionsError(self._redact(str(exc), key), reason=exc.reason) from exc
        chain["notes"] = [self._redact(note, key) for note in chain.get("notes", [])]
        return chain

    # ── chain fetch + cache ──────────────────────────────────────────────────

    def _chain_from_cache(
        self, source: str, request: dict[str, Any], now_iso: str
    ) -> dict[str, Any]:
        cache_symbol = (
            request["crypto_currency"] if source == chains.SOURCE_DERIBIT else request["cboe_symbol"]
        )
        key = f"chain:v1:{source}:{cache_symbol}"
        ttl = self.chain_ttl
        if ttl > 0:
            hit = self.store.get(key, ttl)
            if hit is not None and hit[1] and isinstance(hit[0], dict):
                payload = dict(hit[0])
                payload["stale"] = False
                payload["stale_note"] = None
                return payload
        try:
            if source == chains.SOURCE_CBOE:
                payload = self._fetch_cboe(request, now_iso)
            elif source == chains.SOURCE_DERIBIT:
                payload = self._fetch_deribit(request, now_iso)
            else:
                payload = self._fetch_marketdata(request, now_iso)
        except OptionsError as exc:
            if ttl > 0:
                stale = self.store.get(key, 10**12)
                if stale is not None and isinstance(stale[0], dict):
                    payload = dict(stale[0])
                    payload["stale"] = True
                    payload["stale_note"] = (
                        f"{chains.SOURCE_NAMES.get(source, source)} request failed ({exc}); "
                        f"showing the cached snapshot fetched at {payload.get('fetched_at')}."
                    )
                    return payload
            raise
        payload["stale"] = False
        payload["stale_note"] = None
        if ttl > 0:
            self.store.set(key, payload, ttl)
        return payload

    def get_chain(self, symbol: str, *, provider: str | None = "auto") -> dict[str, Any]:
        request = chains.normalize_request_symbol(symbol)
        plan = self._provider_plan(request, provider)
        now_iso = self._now_iso()
        errors: list[tuple[str, OptionsError]] = []
        for index, source in enumerate(plan):
            try:
                payload = self._chain_from_cache(source, request, now_iso)
            except OptionsError as exc:
                errors.append((source, exc))
                continue
            if index > 0 and errors:
                first_source, first_exc = errors[0]
                payload = dict(payload)
                payload["notes"] = [
                    f"{chains.SOURCE_NAMES.get(first_source, first_source)} was unavailable "
                    f"({first_exc}); this chain came from {chains.SOURCE_NAMES.get(source, source)}."
                ] + list(payload.get("notes") or [])
                payload["fallback"] = True
            else:
                payload = dict(payload)
                payload["fallback"] = False
            return payload
        detail = "; ".join(f"{src}: {exc}" for src, exc in errors)
        reasons = [exc.reason for _, exc in errors]
        if "missing_api_key" in reasons:
            reason = "missing_api_key"
        else:
            reason = errors[0][1].reason if errors else "unavailable"
        raise OptionsError(f"Could not fetch an option chain for {request['symbol']}: {detail}", reason=reason)

    # ── row enrichment (greeks) ──────────────────────────────────────────────

    def enriched_rows(self, chain: dict[str, Any]) -> list[dict[str, Any]]:
        as_of_dt = _parse_iso_datetime(chain.get("as_of")) or self._now()
        as_of_date = as_of_dt.date()
        default_rate = self.risk_free_rate
        default_q = self.dividend_yield
        is_deribit = chain.get("source") == chains.SOURCE_DERIBIT
        rows: list[dict[str, Any]] = []
        for rec in chain.get("records") or []:
            try:
                expiry_date = date.fromisoformat(str(rec.get("expiry")))
            except (TypeError, ValueError):
                continue
            strike = rec.get("strike")
            if strike is None or strike <= 0:
                continue
            dte = (expiry_date - as_of_date).days
            spot = rec.get("underlying_price")
            if spot is None or spot <= 0:
                spot = chain.get("underlying_price")
            if is_deribit:
                expiry_time = bs.year_fraction(as_of_dt, expiry_date, hour_utc=8)
                rate = rec.get("interest_rate")
                rate = float(rate) if isinstance(rate, (int, float)) else 0.0
                q = 0.0
            else:
                expiry_time = bs.year_fraction(as_of_dt, expiry_date, new_york=True)
                rate = default_rate
                q = default_q
            iv = rec.get("iv")
            if iv is not None and not (0 < iv <= MAX_IV):
                iv = None
            provider_greeks = rec.get("provider_greeks") or {}
            computed: dict[str, Any] | None = None
            computed_failed = False
            greeks: dict[str, float | None] = {}
            used_provider = 0
            used_computed = 0
            for name in ("delta", "gamma", "theta", "vega", "rho"):
                value = provider_greeks.get(name)
                if value is not None:
                    greeks[name] = float(value)
                    used_provider += 1
                    continue
                if iv is not None and not computed_failed:
                    if computed is None:
                        try:
                            computed = bs.bs_greeks(
                                str(rec["type"]), float(spot), float(strike), expiry_time,
                                rate, float(iv), q,
                            )
                        except (ValueError, TypeError):
                            computed = None
                            computed_failed = True
                    if computed is not None:
                        greeks[name] = float(computed[name])
                        used_computed += 1
                        continue
                greeks[name] = None
            if used_provider and used_computed:
                greeks_source = "mixed"
            elif used_provider:
                greeks_source = "provider"
            elif used_computed:
                greeks_source = "computed"
            else:
                greeks_source = "none"
            bid = rec.get("bid")
            ask = rec.get("ask")
            mid = rec.get("mid")
            if (
                bid is not None
                and ask is not None
                and bid >= 0
                and ask > 0
                and ask >= bid
            ):
                mid = (bid + ask) / 2.0
            in_money = rec.get("in_the_money")
            if in_money is None and spot is not None and spot > 0:
                in_money = (spot > strike) if rec["type"] == "call" else (spot < strike)
            rows.append(
                {
                    "symbol": rec["symbol"],
                    "root": rec.get("root"),
                    "type": rec["type"],
                    "expiry": rec["expiry"],
                    "dte": dte,
                    "strike": chains.clean_number(strike),
                    "bid": chains.clean_number(bid),
                    "bid_size": chains.clean_number(rec.get("bid_size")),
                    "ask": chains.clean_number(ask),
                    "ask_size": chains.clean_number(rec.get("ask_size")),
                    "mid": _round(mid, 6),
                    "last": chains.clean_number(rec.get("last")),
                    "volume": chains.clean_number(rec.get("volume")),
                    "open_interest": chains.clean_number(rec.get("open_interest")),
                    "iv": _round(iv, 6),
                    "iv_percent": _round(iv * 100.0, 2) if iv is not None else None,
                    "delta": _round(greeks["delta"], 6),
                    "gamma": _round(greeks["gamma"], 6),
                    "theta": _round(greeks["theta"], 6),
                    "vega": _round(greeks["vega"], 6),
                    "rho": _round(greeks["rho"], 6),
                    "greeks_source": greeks_source,
                    "in_the_money": in_money if isinstance(in_money, bool) else None,
                    "premium_currency": chain.get("premium_currency") or "USD",
                    "theo": _round(rec.get("theo"), 6),
                    "last_trade_time": rec.get("last_trade_time"),
                    "contract_size": chains.clean_number(rec.get("contract_size")),
                }
            )
        return rows

    def _base_result(self, chain: dict[str, Any]) -> dict[str, Any]:
        return {
            "symbol": chain["symbol"],
            "underlying": chain.get("underlying"),
            "underlying_price": chains.clean_number(chain.get("underlying_price")),
            "asset_class": chain.get("asset_class"),
            "premium_currency": chain.get("premium_currency") or "USD",
            "source": chain.get("source"),
            "source_name": chain.get("source_name"),
            "delay": chain.get("delay"),
            "delay_minutes": chain.get("delay_minutes"),
            "as_of": chain.get("as_of"),
            "fetched_at": chain.get("fetched_at"),
            "stale": bool(chain.get("stale")),
            "stale_note": chain.get("stale_note"),
            "fallback": bool(chain.get("fallback")),
        }

    def _notes(self, chain: dict[str, Any], extra: list[str] | None = None) -> list[str]:
        notes = list(chain.get("notes") or [])
        if extra:
            notes.extend(extra)
        notes.append(chains.DISCLAIMER)
        return notes

    # ── options_chain ────────────────────────────────────────────────────────

    def chain(
        self,
        symbol: str,
        *,
        provider: str | None = "auto",
        expiry: str | None = None,
        option_type: str | None = "both",
        min_strike: float | None = None,
        max_strike: float | None = None,
        min_dte: int | None = None,
        max_dte: int | None = None,
        min_open_interest: float | None = None,
        min_volume: float | None = None,
        limit: int | None = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        expiry_filter = None
        if expiry is not None and str(expiry).strip() not in ("", "all"):
            expiry_filter = _parse_iso_date(expiry).isoformat()
        kind = str(option_type or "both").strip().lower()
        if kind in ("c", "call"): kind = "call"
        elif kind in ("p", "put"): kind = "put"
        elif kind in ("both", "all", ""): kind = "both"
        else: raise ValueError("option_type must be 'call', 'put' or 'both'")
        try:
            limit_value = int(limit)
        except (TypeError, ValueError):
            raise ValueError("limit must be an integer") from None
        if limit_value < 1:
            raise ValueError("limit must be at least 1")
        try:
            offset_value = int(offset)
        except (TypeError, ValueError):
            raise ValueError("offset must be an integer") from None
        if offset_value < 0:
            raise ValueError("offset must not be negative")
        for name, value in (
            ("min_strike", min_strike), ("max_strike", max_strike),
            ("min_open_interest", min_open_interest), ("min_volume", min_volume),
        ):
            if value is not None and (not math.isfinite(float(value)) or float(value) < 0):
                raise ValueError(f"{name} must be a non-negative number")
        for name, value in (("min_dte", min_dte), ("max_dte", max_dte)):
            if value is not None and int(value) < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if min_strike is not None and max_strike is not None and float(min_strike) > float(max_strike):
            raise ValueError("min_strike must not exceed max_strike")
        if min_dte is not None and max_dte is not None and int(min_dte) > int(max_dte):
            raise ValueError("min_dte must not exceed max_dte")

        max_rows = self.max_rows
        clamped = limit_value > max_rows
        effective_limit = min(limit_value, max_rows)

        chain = self.get_chain(symbol, provider=provider)
        rows = self.enriched_rows(chain)
        live = [row for row in rows if row["dte"] >= 0]
        expired_excluded = len(rows) - len(live)
        available_expiries = sorted({row["expiry"] for row in live})

        filtered = live
        if expiry_filter is not None:
            filtered = [row for row in filtered if row["expiry"] == expiry_filter]
        if kind != "both":
            filtered = [row for row in filtered if row["type"] == kind]
        if min_strike is not None:
            filtered = [row for row in filtered if row["strike"] >= float(min_strike)]
        if max_strike is not None:
            filtered = [row for row in filtered if row["strike"] <= float(max_strike)]
        if min_dte is not None:
            filtered = [row for row in filtered if row["dte"] >= int(min_dte)]
        if max_dte is not None:
            filtered = [row for row in filtered if row["dte"] <= int(max_dte)]
        if min_open_interest is not None and float(min_open_interest) > 0:
            filtered = [
                row for row in filtered
                if (row["open_interest"] or 0) >= float(min_open_interest)
            ]
        if min_volume is not None and float(min_volume) > 0:
            filtered = [row for row in filtered if (row["volume"] or 0) >= float(min_volume)]
        filtered.sort(key=lambda r: (r["expiry"], float(r["strike"]), 0 if r["type"] == "call" else 1, r["symbol"]))
        total = len(filtered)
        page = filtered[offset_value : offset_value + effective_limit]
        extra: list[str] = []
        if expired_excluded:
            extra.append(
                f"{expired_excluded} expired contracts (expiry before the quote date) were excluded."
            )
        if clamped:
            extra.append(f"limit {limit_value} was clamped to max_rows={max_rows}.")
        if expiry_filter is not None and total == 0:
            preview = ", ".join(available_expiries[:12])
            suffix = " ..." if len(available_expiries) > 12 else ""
            extra.append(
                f"No contracts matched expiry {expiry_filter}; available expiries: {preview}{suffix}."
            )

        result = self._base_result(chain)
        result.update(
            {
                "underlying_iv30": _round(chain.get("underlying_iv30"), 6),
                "contracts_total": len(live),
                "expiries_available": available_expiries,
                "filters": {
                    "expiry": expiry_filter,
                    "option_type": kind,
                    "min_strike": min_strike,
                    "max_strike": max_strike,
                    "min_dte": min_dte,
                    "max_dte": max_dte,
                    "min_open_interest": min_open_interest,
                    "min_volume": min_volume,
                    "limit": effective_limit,
                    "offset": offset_value,
                },
                "count": total,
                "returned": len(page),
                "offset": offset_value,
                "limit": effective_limit,
                "has_more": offset_value + len(page) < total,
                "next_offset": offset_value + len(page) if offset_value + len(page) < total else None,
                "rows": page,
                "notes": self._notes(chain, extra),
            }
        )
        return result

    # ── options_summary ──────────────────────────────────────────────────────

    def summary(
        self, symbol: str, *, provider: str | None = "auto", expiry: str | None = None
    ) -> dict[str, Any]:
        expiry_filter = None
        if expiry is not None and str(expiry).strip() not in ("", "all"):
            expiry_filter = _parse_iso_date(expiry).isoformat()
        chain = self.get_chain(symbol, provider=provider)
        rows = self.enriched_rows(chain)
        live = [row for row in rows if row["dte"] >= 0]
        expired_excluded = len(rows) - len(live)
        available = sorted({row["expiry"] for row in live})
        if expiry_filter is not None:
            live = [row for row in live if row["expiry"] == expiry_filter]
            if not live:
                preview = ", ".join(available[:12])
                suffix = " ..." if len(available) > 12 else ""
                raise OptionsError(
                    f"No unexpired contracts for {chain['symbol']} on expiry {expiry_filter}; "
                    f"available expiries: {preview}{suffix}",
                    reason="no_data",
                )
        if not live:
            raise OptionsError(
                f"No unexpired option contracts were returned for {chain['symbol']}", reason="no_data"
            )
        spot = float(chain["underlying_price"])
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in live:
            grouped[row["expiry"]].append(row)

        expiries: list[dict[str, Any]] = []
        total_call_vol = total_put_vol = 0.0
        total_call_oi = total_put_oi = 0.0
        for expiry_key in sorted(grouped):
            group = grouped[expiry_key]
            call_rows = [r for r in group if r["type"] == "call"]
            put_rows = [r for r in group if r["type"] == "put"]
            call_vol = sum(float(r["volume"] or 0) for r in call_rows)
            put_vol = sum(float(r["volume"] or 0) for r in put_rows)
            call_oi = sum(float(r["open_interest"] or 0) for r in call_rows)
            put_oi = sum(float(r["open_interest"] or 0) for r in put_rows)
            total_call_vol += call_vol
            total_put_vol += put_vol
            total_call_oi += call_oi
            total_put_oi += put_oi
            expiry_dte = int(group[0]["dte"])
            expiries.append(
                {
                    "expiry": expiry_key,
                    "dte": expiry_dte,
                    "contracts": len(group),
                    "volume": chains.clean_number(call_vol + put_vol),
                    "open_interest": chains.clean_number(call_oi + put_oi),
                    "call_volume": chains.clean_number(call_vol),
                    "put_volume": chains.clean_number(put_vol),
                    "call_open_interest": chains.clean_number(call_oi),
                    "put_open_interest": chains.clean_number(put_oi),
                    "put_call_volume_ratio": _ratio(put_vol, call_vol),
                    "put_call_oi_ratio": _ratio(put_oi, call_oi),
                    "max_pain": max_pain_for_rows(group, spot),
                    "atm_iv": atm_iv_for_rows(group, spot),
                }
            )

        headline = None
        for entry in expiries:
            if entry["atm_iv"] is not None:
                headline = {
                    "expiry": entry["expiry"],
                    "dte": entry["dte"],
                    **entry["atm_iv"],
                }
                break

        obs_date = _parse_iso_datetime(chain.get("as_of"))
        obs_day = (obs_date.date() if obs_date is not None else self._now().date()).isoformat()
        iv_rank, snapshot = self._iv_rank(
            chain["symbol"], chain["source"], headline["iv"] if headline else None,
            obs_day, spot,
        )

        totals = {
            "volume": chains.clean_number(total_call_vol + total_put_vol),
            "open_interest": chains.clean_number(total_call_oi + total_put_oi),
            "call_volume": chains.clean_number(total_call_vol),
            "put_volume": chains.clean_number(total_put_vol),
            "call_open_interest": chains.clean_number(total_call_oi),
            "put_open_interest": chains.clean_number(total_put_oi),
            "put_call_volume_ratio": _ratio(total_put_vol, total_call_vol),
            "put_call_oi_ratio": _ratio(total_put_oi, total_call_oi),
        }

        extra = [
            "Max pain is the strike that minimises total in-the-money open-interest payout at "
            "expiry, computed from this chain's open interest.",
            "ATM IV uses the strike nearest the underlying price with a valid IV (average of the "
            "call and put when both exist); the headline ATM IV comes from the nearest expiry "
            "that has one.",
            "Put/call ratios divide put values by call values and are null when call volume or "
            "open interest is zero.",
        ]
        if expired_excluded:
            extra.append(f"{expired_excluded} expired contracts were excluded from the summary.")
        result = self._base_result(chain)
        result.update(
            {
                "underlying_iv30": _round(chain.get("underlying_iv30"), 6),
                "expiry_filter": expiry_filter,
                "expiry_count": len(expiries),
                "contracts_total": len(live),
                "expiries": expiries,
                "totals": totals,
                "atm_iv": headline,
                "iv_rank": iv_rank,
                "snapshot": snapshot,
                "notes": self._notes(chain, extra),
            }
        )
        return result

    def _iv_rank(
        self,
        symbol: str,
        source: str,
        atm_iv: float | None,
        obs_date: str,
        spot: float,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        window_days = self.iv_window_days
        min_samples = self.iv_min_samples
        if atm_iv is None:
            rank = {
                "status": "unavailable",
                "reason": "no_atm_iv",
                "value": None,
                "percentile": None,
                "samples": 0,
                "min_samples": min_samples,
                "window_days": window_days,
                "note": "No valid at-the-money IV was available, so no snapshot was recorded.",
            }
            return rank, {"recorded": False, "obs_date": obs_date, "reason": "no_atm_iv"}
        recorded = self.store.record_snapshot(symbol, source, obs_date, atm_iv, spot)
        snapshot = {
            "recorded": bool(recorded),
            "obs_date": obs_date,
            "reason": None if recorded else "storage_denied_or_unavailable",
        }
        try:
            anchor = date.fromisoformat(obs_date)
        except ValueError:
            anchor = self._now().date()
            obs_date = anchor.isoformat()
        start_date = (anchor - timedelta(days=window_days)).isoformat()
        history = self.store.snapshot_history(symbol, source, start_date, obs_date) or []
        by_day = {item["date"]: float(item["atm_iv"]) for item in history if item.get("atm_iv")}
        by_day[obs_date] = float(atm_iv)  # today's observation always counts
        ordered = sorted(by_day)
        values = [by_day[day] for day in ordered]
        samples = len(values)
        base = {
            "samples": samples,
            "min_samples": min_samples,
            "window_days": window_days,
            "history_start": ordered[0] if ordered else None,
            "history_end": ordered[-1] if ordered else None,
            "current_atm_iv": _round(atm_iv, 6),
            "current_atm_iv_percent": _round(atm_iv * 100.0, 2),
        }
        if samples < min_samples:
            base.update(
                {
                    "status": "insufficient_history",
                    "value": None,
                    "percentile": None,
                    "needed": min_samples - samples,
                    "low": None,
                    "high": None,
                    "note": (
                        f"IV rank needs at least {min_samples} distinct daily ATM-IV snapshots "
                        f"for {symbol} from {source} within the trailing {window_days} days; "
                        f"{samples} available. Keep calling options_summary on different days to "
                        "accumulate history — this metric is the plugin's own record, not "
                        "exchange-provided data."
                    ),
                }
            )
            return base, snapshot
        low, high = min(values), max(values)
        value = 50.0 if high - low < 1e-12 else (atm_iv - low) / (high - low) * 100.0
        percentile = sum(1 for v in values if v <= atm_iv + 1e-12) / samples * 100.0
        base.update(
            {
                "status": "ok",
                "value": _round(value, 2),
                "percentile": _round(percentile, 2),
                "needed": 0,
                "low": _round(low, 6),
                "high": _round(high, 6),
                "note": (
                    "IV rank = (current − low) / (high − low) × 100 and IV percentile = share of "
                    "daily snapshots at or below the current ATM IV, both over the plugin's own "
                    "rolling daily snapshots for this symbol and source (one per day, trailing "
                    f"{window_days} days). This is not exchange-provided IV rank."
                ),
            }
        )
        return base, snapshot

    # ── options_greeks ───────────────────────────────────────────────────────

    def greeks(
        self,
        *,
        symbol: str | None = None,
        strike: float | None = None,
        option_type: str | None = None,
        expiry: str | None = None,
        dte: int | None = None,
        underlying_price: float | None = None,
        market_price: float | None = None,
        volatility: float | None = None,
        risk_free_rate: float | None = None,
        dividend_yield: float | None = None,
        provider: str | None = "auto",
    ) -> dict[str, Any]:
        kind = str(option_type or "").strip().lower()
        if kind not in ("call", "put"):
            raise ValueError("option_type must be 'call' or 'put'")
        if strike is None:
            raise ValueError("strike is required")
        strike_v = float(strike)
        if not math.isfinite(strike_v) or strike_v <= 0:
            raise ValueError("strike must be a positive number")
        now_dt = self._now()
        today = now_dt.date()
        if expiry is None and dte is None:
            raise ValueError("provide expiry (YYYY-MM-DD) or dte (days to expiry)")
        expiry_given = expiry is not None and str(expiry).strip() not in ("", "all")
        if expiry_given:
            expiry_date = _parse_iso_date(expiry)
            days = (expiry_date - today).days
            if days < 0:
                raise ValueError(
                    f"expiry {expiry_date.isoformat()} is in the past (today is {today.isoformat()})"
                )
            if dte is not None and int(dte) != days:
                raise ValueError(
                    f"expiry and dte disagree: expiry {expiry_date.isoformat()} is {days} days "
                    f"away, dte says {int(dte)}"
                )
            time_to_expiry = bs.year_fraction(now_dt, expiry_date, new_york=True)
        else:
            days = int(dte)  # type: ignore[arg-type]
            if days < 0:
                raise ValueError("dte must not be negative")
            expiry_date = today + timedelta(days=days)
            time_to_expiry = days / 365.0

        def opt_positive(value: Any, name: str) -> float | None:
            if value is None:
                return None
            number = float(value)
            if not math.isfinite(number) or number <= 0:
                raise ValueError(f"{name} must be a positive number")
            return number

        spot_v = opt_positive(underlying_price, "underlying_price")
        price_v = opt_positive(market_price, "market_price")
        vol_v = opt_positive(volatility, "volatility")
        if vol_v is not None and vol_v > bs.DEFAULT_MAX_VOLATILITY:
            raise ValueError(
                "volatility must be a decimal fraction (0.25 = 25%) no greater than 5.0"
            )
        price_was_given = price_v is not None
        quoted_source = "explicit" if price_was_given else None
        chain: dict[str, Any] | None = None
        contract: dict[str, Any] | None = None
        matched_count = 0
        request = chains.normalize_request_symbol(symbol) if symbol else None
        need_lookup = symbol is not None and (
            spot_v is None or (price_v is None and vol_v is None)
        )
        provider_iv: float | None = None
        if need_lookup:
            chain = self.get_chain(symbol, provider=provider)  # type: ignore[arg-type]
            if spot_v is None:
                spot_v = float(chain["underlying_price"])
            matched = [
                row for row in self.enriched_rows(chain)
                if row["type"] == kind
                and row["expiry"] == expiry_date.isoformat()
                and abs(float(row["strike"]) - strike_v) <= 1e-6
            ]
            matched_count = len(matched)
            if matched:
                matched.sort(
                    key=lambda r: (
                        0 if r.get("root") == (request["symbol"] if request else None) else 1,
                        r["symbol"],
                    )
                )
                contract = matched[0]
                if price_v is None:
                    if contract["mid"] is not None and contract["mid"] > 0:
                        price_v = float(contract["mid"])
                        quoted_source = "chain_mid"
                    elif contract["last"] is not None and contract["last"] > 0:
                        price_v = float(contract["last"])
                        quoted_source = "chain_last"
                if contract["iv"] is not None and 0 < contract["iv"] <= MAX_IV:
                    provider_iv = float(contract["iv"])
            elif spot_v is None or (price_v is None and vol_v is None):
                raise OptionsError(
                    f"No listed {kind} contract for {request['symbol'] if request else symbol} "
                    f"with strike {strike_v:g} and expiry {expiry_date.isoformat()} in the "
                    f"{chain['source']} option chain.",
                    reason="not_found",
                )
        if spot_v is None:
            raise ValueError(
                "underlying_price (spot) is required when no symbol chain lookup is used"
            )
        is_crypto_chain = chain is not None and chain.get("source") == chains.SOURCE_DERIBIT
        if is_crypto_chain and expiry_given:
            # Deribit options settle at 08:00 UTC, not the US 16:00 New York close.
            time_to_expiry = bs.year_fraction(now_dt, expiry_date, hour_utc=8)
        if risk_free_rate is None:
            rate = 0.0 if is_crypto_chain else self.risk_free_rate
        else:
            rate = float(risk_free_rate)
            if not math.isfinite(rate) or not (-0.05 <= rate <= 0.5):
                raise ValueError("risk_free_rate must be between -0.05 and 0.50 (0.04 = 4%)")
        if dividend_yield is None:
            q = 0.0 if is_crypto_chain else self.dividend_yield
        else:
            q = float(dividend_yield)
            if not math.isfinite(q) or not (0.0 <= q <= 0.5):
                raise ValueError("dividend_yield must be between 0 and 0.50 (0.02 = 2%)")

        iv_solution: dict[str, Any] = {
            "status": "not_attempted",
            "iv": None,
            "method": None,
            "iterations": 0,
            "converged": False,
            "reason": None,
            "source": None,
        }
        solved_iv: float | None = None
        if price_v is not None:
            solution = bs.implied_volatility(price_v, kind, spot_v, strike_v, time_to_expiry, rate, q)
            raw_iv = solution["iv"]
            if raw_iv is not None and bool(solution["converged"]):
                solved_iv = float(raw_iv)
            iv_solution = {
                "status": "ok" if solved_iv is not None else "failed",
                "iv": _round(solved_iv, 6) if solved_iv is not None else None,
                "method": solution["method"],
                "iterations": solution["iterations"],
                "converged": bool(solution["converged"]),
                "reason": solution["reason"],
                "source": "market_price",
            }
        elif vol_v is not None:
            iv_solution["source"] = "assumed_volatility"
            iv_solution["reason"] = "no_market_price"
        elif provider_iv is not None:
            iv_solution["source"] = "provider_iv"
            iv_solution["reason"] = "no_market_price"
            iv_solution["iv"] = _round(provider_iv, 6)

        if vol_v is not None:
            effective_vol = vol_v
            vol_source = "user"
            fair_basis = "user_volatility"
        elif provider_iv is not None:
            effective_vol = provider_iv
            vol_source = "provider_iv"
            fair_basis = "provider_iv"
        elif solved_iv is not None:
            effective_vol = solved_iv
            vol_source = "solved_from_price"
            fair_basis = "solved_iv"
        else:
            raise OptionsError(
                "Could not determine a volatility: supply volatility or market_price, or look up "
                "a listed contract that carries a provider IV.",
                reason="no_volatility",
            )

        model = bs.bs_greeks(kind, spot_v, strike_v, time_to_expiry, rate, effective_vol, q)
        fair_value = float(model["price"])
        intrinsic = bs.intrinsic_value(kind, spot_v, strike_v)
        time_value = max((price_v if price_v is not None else fair_value) - intrinsic, 0.0)
        time_value_basis = "quoted" if price_v is not None else "fair_value"
        difference = (price_v - fair_value) if price_v is not None else None
        difference_pct = (
            difference / fair_value * 100.0
            if difference is not None and fair_value > 0
            else None
        )
        now_iso = self._now_iso()
        notes: list[str] = [
            "European Black-Scholes with continuous dividend yield; theta per calendar day, vega "
            "per 1 volatility point (1%), rho per 1 rate point (1%).",
        ]
        if is_crypto_chain:
            notes.append(
                "Crypto contract lookup uses Deribit's 08:00 UTC expiry and a zero rate and "
                "dividend yield unless you override them, matching the chain's computed greeks."
            )
        if contract is not None:
            notes.append(
                f"Matched listed contract {contract['symbol']} ({contract['greeks_source']} chain "
                f"row); quoted price source: {quoted_source}."
            )
        else:
            notes.append("No listed contract was matched; pricing is a local model calculation.")
        if matched_count > 1:
            notes.append(
                f"{matched_count} listed contracts matched this strike/expiry/type (for example "
                "SPX vs SPXW roots); using the first after preferring the requested root."
            )
        if fair_basis == "solved_iv":
            notes.append(
                "Fair value uses the IV solved from the quoted price, so it equals the quote by "
                "construction; supply volatility or look up a contract with a provider IV to "
                "compare rich/cheap."
            )
        if iv_solution["status"] == "failed":
            notes.append(
                f"Implied-volatility solve failed ({iv_solution['reason']}); the quoted price may "
                "be outside no-arbitrage bounds or beyond the solver's 500% cap."
            )
        if chain is not None:
            notes.extend(chain.get("notes") or [])
        notes.append(chains.DISCLAIMER)

        result: dict[str, Any] = {
            "symbol": chain["symbol"] if chain is not None else (request["symbol"] if request else None),
            "underlying": chain.get("underlying") if chain is not None else None,
            "contract_symbol": contract["symbol"] if contract is not None else None,
            "option_type": kind,
            "style": "european",
            "pricing_model": "black_scholes_continuous_dividend",
            "spot": _round(spot_v, 6),
            "strike": _round(strike_v, 6),
            "expiry": expiry_date.isoformat(),
            "days_to_expiry": int(days),
            "time_to_expiry_years": _round(time_to_expiry, 8),
            "risk_free_rate": _round(rate, 6),
            "dividend_yield": _round(q, 6),
            "volatility_used": _round(effective_vol, 6),
            "volatility_source": vol_source,
            "provider_iv": _round(provider_iv, 6) if provider_iv is not None else None,
            "implied_volatility": _round(solved_iv, 6) if solved_iv is not None else None,
            "implied_volatility_percent": _round(solved_iv * 100.0, 2) if solved_iv is not None else None,
            "iv_solution": iv_solution,
            "quoted_price": _round(price_v, 6) if price_v is not None else None,
            "quoted_source": quoted_source,
            "fair_value": _round(fair_value, 6),
            "quoted_vs_fair": {
                "fair_value_basis": fair_basis,
                "difference": _round(difference, 6) if difference is not None else None,
                "difference_percent": _round(difference_pct, 4) if difference_pct is not None else None,
            },
            "intrinsic_value": _round(intrinsic, 6),
            "time_value": _round(time_value, 6),
            "time_value_basis": time_value_basis,
            "fair_intrinsic_value": _round(intrinsic, 6),
            "fair_time_value": _round(model["time_value"], 6),
            "price": _round(fair_value, 6),
            "delta": _round(model["delta"], 6),
            "gamma": _round(model["gamma"], 6),
            "theta": _round(model["theta"], 6),
            "vega": _round(model["vega"], 6),
            "rho": _round(model["rho"], 6),
            "greeks_units": {
                "delta": "per 1.00 change in underlying",
                "gamma": "per 1.00 change in underlying",
                "theta": "per calendar day",
                "vega": "per 1 percentage point of volatility",
                "rho": "per 1 percentage point of risk-free rate",
            },
            "contract": None
            if contract is None
            else {
                "symbol": contract["symbol"],
                "root": contract.get("root"),
                "bid": contract.get("bid"),
                "ask": contract.get("ask"),
                "mid": contract.get("mid"),
                "last": contract.get("last"),
                "volume": contract.get("volume"),
                "open_interest": contract.get("open_interest"),
                "iv": contract.get("iv"),
                "greeks_source": contract.get("greeks_source"),
                "in_the_money": contract.get("in_the_money"),
            },
            "source": chain.get("source") if chain is not None else "black_scholes",
            "source_name": chain.get("source_name") if chain is not None else "Local Black-Scholes model",
            "delay": chain.get("delay") if chain is not None else None,
            "delay_minutes": chain.get("delay_minutes") if chain is not None else None,
            "as_of": chain.get("as_of") if chain is not None else now_iso,
            "fetched_at": now_iso,
            "stale": bool(chain.get("stale")) if chain is not None else False,
            "stale_note": chain.get("stale_note") if chain is not None else None,
            "notes": notes,
        }
        return result

    # ── options_screener ─────────────────────────────────────────────────────

    def screener(
        self,
        symbol: str,
        *,
        provider: str | None = "auto",
        strategy: str | None = "covered_call",
        expiry: str | None = None,
        min_dte: int | None = 14,
        max_dte: int | None = 45,
        target_delta: float | None = 0.30,
        delta_tolerance: float | None = 0.15,
        min_open_interest: float | None = 100,
        min_volume: float | None = 10,
        limit: int | None = 10,
    ) -> dict[str, Any]:
        raw_strategy = str(strategy or "covered_call").strip().lower().replace("-", "_")
        if raw_strategy in ("covered_call", "coveredcall", "cc", "call"):
            strategy_key = "covered_call"
        elif raw_strategy in ("cash_secured_put", "cashsecuredput", "csp", "put"):
            strategy_key = "cash_secured_put"
        else:
            raise ValueError("strategy must be 'covered_call' or 'cash_secured_put'")
        expiry_filter = None
        if expiry is not None and str(expiry).strip() not in ("", "all"):
            expiry_filter = _parse_iso_date(expiry).isoformat()
        try:
            min_dte_v = int(min_dte if min_dte is not None else 14)
            max_dte_v = int(max_dte if max_dte is not None else 45)
        except (TypeError, ValueError):
            raise ValueError("min_dte and max_dte must be integers") from None
        if min_dte_v < 0 or max_dte_v < 0:
            raise ValueError("min_dte and max_dte must not be negative")
        if min_dte_v > max_dte_v:
            raise ValueError("min_dte must not exceed max_dte")
        delta_target = float(target_delta if target_delta is not None else 0.30)
        tolerance = float(delta_tolerance if delta_tolerance is not None else 0.15)
        if not (0.0 < delta_target <= 1.0):
            raise ValueError("target_delta must be a magnitude between 0 and 1 (e.g. 0.30)")
        if not (0.0 <= tolerance <= 1.0):
            raise ValueError("delta_tolerance must be between 0 and 1")
        min_oi = float(min_open_interest if min_open_interest is not None else 100)
        min_vol = float(min_volume if min_volume is not None else 10)
        if min_oi < 0 or min_vol < 0:
            raise ValueError("min_open_interest and min_volume must not be negative")
        try:
            limit_v = int(limit if limit is not None else 10)
        except (TypeError, ValueError):
            raise ValueError("limit must be an integer") from None
        if limit_v < 1:
            raise ValueError("limit must be at least 1")
        limit_v = min(limit_v, 100)

        chain = self.get_chain(symbol, provider=provider)
        asset_class = chain.get("asset_class")
        if asset_class == "crypto":
            raise OptionsError(
                "options_screener supports share-settled US equity/ETF option chains; crypto "
                "options from Deribit are coin-settled and are not screened here.",
                reason="unsupported",
            )
        if asset_class == "index":
            raise OptionsError(
                "options_screener supports share-settled US equity/ETF option chains; index "
                "options (cash-settled, no shares to cover) are not screened here.",
                reason="unsupported",
            )
        spot = float(chain["underlying_price"])
        rows = [row for row in self.enriched_rows(chain) if row["dte"] >= 0]
        want_type = "call" if strategy_key == "covered_call" else "put"
        signed_target = delta_target if want_type == "call" else -delta_target

        filtered: list[dict[str, Any]] = []
        skipped_no_bid = 0
        skipped_no_delta = 0
        for row in rows:
            if row["type"] != want_type:
                continue
            if expiry_filter is not None and row["expiry"] != expiry_filter:
                continue
            if expiry_filter is None and not (min_dte_v <= row["dte"] <= max_dte_v):
                continue
            if (row["open_interest"] or 0) < min_oi:
                continue
            if (row["volume"] or 0) < min_vol:
                continue
            bid = row["bid"]
            if bid is None or bid <= 0:
                skipped_no_bid += 1
                continue
            delta = row["delta"]
            if delta is None:
                skipped_no_delta += 1
                continue
            if abs(float(delta) - signed_target) > tolerance:
                continue
            premium = float(bid)
            dte = int(row["dte"])
            if strategy_key == "covered_call":
                static_return = (premium + float(row["strike"]) - spot) / spot
                return_if_unchanged = premium / spot
                breakeven = spot - premium
                downside_protection = premium / spot
                otm_percent = (float(row["strike"]) - spot) / spot * 100.0
                collateral = spot * 100.0
                max_profit = (float(row["strike"]) - spot + premium) * 100.0
            else:
                static_return = premium / float(row["strike"])
                return_if_unchanged = static_return
                breakeven = float(row["strike"]) - premium
                downside_protection = (spot - breakeven) / spot
                otm_percent = (spot - float(row["strike"])) / spot * 100.0
                collateral = float(row["strike"]) * 100.0
                max_profit = premium * 100.0
            annualized = static_return * 365.0 / dte if dte > 0 else None
            annualized_unchanged = return_if_unchanged * 365.0 / dte if dte > 0 else None
            candidate = {
                "contract_symbol": row["symbol"],
                "root": row.get("root"),
                "type": row["type"],
                "expiry": row["expiry"],
                "dte": dte,
                "strike": row["strike"],
                "spot": chains.clean_number(spot),
                "bid": row["bid"],
                "ask": row["ask"],
                "mid": row["mid"],
                "last": row["last"],
                "volume": row["volume"],
                "open_interest": row["open_interest"],
                "iv": row["iv"],
                "iv_percent": row["iv_percent"],
                "delta": delta,
                "gamma": row["gamma"],
                "theta": row["theta"],
                "vega": row["vega"],
                "greeks_source": row["greeks_source"],
                "in_the_money": row["in_the_money"],
                "premium_currency": row["premium_currency"],
                "premium": _round(premium, 6),
                "premium_per_contract": _round(premium * 100.0, 2),
                "breakeven": _round(breakeven, 6),
                "static_return": _round(static_return, 6),
                "static_return_percent": _round(static_return * 100.0, 2),
                "annualized_static_return": _round(annualized, 6) if annualized is not None else None,
                "annualized_static_return_percent": _round(annualized * 100.0, 2)
                if annualized is not None else None,
                "return_if_unchanged": _round(return_if_unchanged, 6),
                "annualized_return_if_unchanged": _round(annualized_unchanged, 6)
                if annualized_unchanged is not None else None,
                "downside_protection": _round(downside_protection, 6),
                "downside_protection_percent": _round(downside_protection * 100.0, 2),
                "otm_percent": _round(otm_percent, 2),
                "collateral_per_contract": _round(collateral, 2),
                "max_profit_per_contract": _round(max_profit, 2),
                "delta_target_distance": _round(abs(float(delta) - signed_target), 4),
            }
            filtered.append(candidate)

        filtered.sort(
            key=lambda c: (
                -(c["annualized_static_return"] if c["annualized_static_return"] is not None else -1e9),
                c["delta_target_distance"],
                c["expiry"],
                float(c["strike"]),
            )
        )
        for index, candidate in enumerate(filtered, start=1):
            candidate["rank"] = index
        page = filtered[:limit_v]
        extra = [
            "Sell-side premiums use the bid (conservative); mid and ask are included for context. "
            "Static return assumes a US equity/ETF option multiplier of 100 shares.",
            "Covered call: static return = (bid + strike − spot) / spot (return if called at the "
            "strike); cash-secured put: static return = bid / strike (return on cash collateral). "
            "Annualised = static return × 365 / DTE, simple, before fees, taxes, dividends, early "
            "assignment and share-price changes.",
            "Downside protection is the fall in the underlying before the position breaks even: "
            "bid / spot for covered calls; (spot − (strike − bid)) / spot for cash-secured puts.",
            "Filters: positive bid, delta within target ± tolerance, DTE range (unless an exact "
            "expiry was given), minimum open interest and volume. No orders are placed; not "
            "investment advice.",
        ]
        if skipped_no_bid:
            extra.append(f"{skipped_no_bid} contracts with no positive bid were skipped.")
        if skipped_no_delta:
            extra.append(f"{skipped_no_delta} contracts without a usable delta were skipped.")
        if not filtered:
            extra.append(
                "No contracts matched the filters; try widening the DTE range or delta tolerance, "
                "or lowering the open-interest/volume minimums."
            )
        result = self._base_result(chain)
        result.update(
            {
                "strategy": strategy_key,
                "filters": {
                    "strategy": strategy_key,
                    "expiry": expiry_filter,
                    "min_dte": min_dte_v,
                    "max_dte": max_dte_v,
                    "target_delta": delta_target,
                    "signed_target_delta": signed_target,
                    "delta_tolerance": tolerance,
                    "min_open_interest": min_oi,
                    "min_volume": min_vol,
                    "limit": limit_v,
                },
                "candidate_count": len(filtered),
                "returned": len(page),
                "has_more": len(filtered) > len(page),
                "candidates": page,
                "notes": self._notes(chain, extra),
            }
        )
        return result

    # ── options_unusual ──────────────────────────────────────────────────────

    def unusual(
        self,
        symbol: str,
        *,
        provider: str | None = "auto",
        expiry: str | None = None,
        option_type: str | None = "both",
        min_volume: float | None = 50,
        min_volume_oi_ratio: float | None = 1.0,
        limit: int | None = 20,
    ) -> dict[str, Any]:
        expiry_filter = None
        if expiry is not None and str(expiry).strip() not in ("", "all"):
            expiry_filter = _parse_iso_date(expiry).isoformat()
        kind = str(option_type or "both").strip().lower()
        if kind in ("c", "call"): kind = "call"
        elif kind in ("p", "put"): kind = "put"
        elif kind in ("both", "all", ""): kind = "both"
        else: raise ValueError("option_type must be 'call', 'put' or 'both'")
        min_vol = float(min_volume if min_volume is not None else 50)
        min_ratio = float(min_volume_oi_ratio if min_volume_oi_ratio is not None else 1.0)
        if min_vol < 0 or min_ratio < 0:
            raise ValueError("min_volume and min_volume_oi_ratio must not be negative")
        try:
            limit_v = int(limit if limit is not None else 20)
        except (TypeError, ValueError):
            raise ValueError("limit must be an integer") from None
        if limit_v < 1:
            raise ValueError("limit must be at least 1")
        limit_v = min(limit_v, 200)

        chain = self.get_chain(symbol, provider=provider)
        spot = float(chain["underlying_price"])
        asset_class = chain.get("asset_class")
        rows = [row for row in self.enriched_rows(chain) if row["dte"] >= 0]
        candidates: list[dict[str, Any]] = []
        for row in rows:
            if expiry_filter is not None and row["expiry"] != expiry_filter:
                continue
            if kind != "both" and row["type"] != kind:
                continue
            volume = row["volume"]
            if volume is None or volume <= 0 or volume < min_vol:
                continue
            oi = row["open_interest"]
            oi_value = float(oi) if oi is not None and oi > 0 else 0.0
            ratio = float(volume) / max(oi_value, 1.0)
            if ratio < min_ratio:
                continue
            mid = row["mid"]
            turnover = None
            if asset_class != "crypto" and mid is not None:
                turnover = mid * float(volume) * 100.0
            candidates.append(
                {
                    "contract_symbol": row["symbol"],
                    "root": row.get("root"),
                    "type": row["type"],
                    "expiry": row["expiry"],
                    "dte": row["dte"],
                    "strike": row["strike"],
                    "volume": row["volume"],
                    "open_interest": row["open_interest"],
                    "volume_oi_ratio": _round(ratio, 3),
                    "open_interest_zero": oi_value == 0.0,
                    "iv": row["iv"],
                    "iv_percent": row["iv_percent"],
                    "bid": row["bid"],
                    "ask": row["ask"],
                    "mid": mid,
                    "last": row["last"],
                    "delta": row["delta"],
                    "in_the_money": row["in_the_money"],
                    "premium_currency": row["premium_currency"],
                    "estimated_premium_turnover": _round(turnover, 2) if turnover is not None else None,
                    "unusual_rank": 0,
                }
            )
        candidates.sort(
            key=lambda c: (-(c["volume_oi_ratio"] or 0), -float(c["volume"] or 0), c["expiry"], c["contract_symbol"])
        )
        for index, candidate in enumerate(candidates, start=1):
            candidate["unusual_rank"] = index
        page = candidates[:limit_v]
        extra = [
            "volume_oi_ratio = volume / max(open_interest, 1); contracts with zero open interest "
            "are ranked on volume alone and flagged open_interest_zero.",
            "High volume against open interest can reflect new positioning, rolls, hedging or "
            "closing trades — it is not a directional signal.",
            "estimated_premium_turnover = mid × volume × 100 for US equity/ETF options; null for "
            "crypto (coin-quoted contracts, no 100-share multiplier).",
            "Filters: volume ≥ min_volume and volume_oi_ratio ≥ min_volume_oi_ratio. Not "
            "investment advice; no orders are placed.",
        ]
        result = self._base_result(chain)
        result.update(
            {
                "filters": {
                    "expiry": expiry_filter,
                    "option_type": kind,
                    "min_volume": min_vol,
                    "min_volume_oi_ratio": min_ratio,
                    "limit": limit_v,
                },
                "candidate_count": len(candidates),
                "returned": len(page),
                "has_more": len(candidates) > len(page),
                "rows": page,
                "notes": self._notes(chain, extra),
            }
        )
        return result
