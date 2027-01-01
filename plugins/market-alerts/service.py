"""AlertsService: settings, cache, provider fetching, watch/rule CRUD and the check run.

The single entry point for tools and the CLI. Network access is only through
``providers`` (which uses ``services.http.request``); state lives in one SQLite file
under ``services.data_dir`` (path-checked through ``services.policy``); API keys come
from ``services.secrets``; settings from ``services.settings.get``.
"""

from __future__ import annotations

import logging
import math
import shlex
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from . import engine, providers, store
from .util import (
    INTRADAY_INTERVALS,
    SymbolError,
    as_float,
    clean_symbol,
    iso_utc,
    is_stale,
    parse_iso_utc,
    quiet_hours_state,
    resolve_symbol,
    round_number,
)

logger = logging.getLogger(__name__)

DEFAULT_COOLDOWN_MINUTES = 60
DEFAULT_QUOTE_CACHE_MINUTES = 1
DEFAULT_FX_CACHE_MINUTES = 360
DEFAULT_HISTORY_CACHE_MINUTES = 360
DEFAULT_TIMEOUT_SECONDS = 20
MAX_COOLDOWN_MINUTES = 10080
MAX_TIMEOUT_SECONDS = 120

JOB_NAME = "market-alerts-check"
CRON_PROMPT = (
    "Run the market-alerts check. Call the alerts_check tool. "
    "If its text field is non-empty, reply with that text exactly and nothing else. "
    "If text is empty, reply with only [SILENT]."
)
DELIVERY_NOTE = (
    "This plugin does not push notifications. `text` is ready to send and was logged in "
    "alerts_history; delivery happens only where the caller routes it (for example the "
    "Eva cron job printed by `eva alerts schedule`, whose prompt replies [SILENT] when "
    "text is empty)."
)

#: History lookback is rounded up to one of these calendar-day buckets so rules sharing a
#: symbol/interval reuse one fetch and one cache entry.
LOOKBACK_BUCKETS: tuple[int, ...] = (1, 2, 5, 10, 20, 30, 60, 90, 180, 400, 800, 1600, 3200, 6400)
MAX_LOOKBACK_DAYS = LOOKBACK_BUCKETS[-1]
INTERVAL_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "6h": 21600}

RULE_PARAM_FIELDS = (
    "threshold",
    "period",
    "interval",
    "fast",
    "slow",
    "direction",
    "multiplier",
    "avg_period",
    "lookback_days",
)


class AlertsError(RuntimeError):
    """A market-alerts request that could not be answered."""

    def __init__(self, message: str, *, reason: str = "unavailable") -> None:
        super().__init__(message)
        self.reason = reason  # unavailable | not_found | invalid_arguments | no_data | storage


def bucketize(days: float) -> int:
    """Smallest lookback bucket that covers ``days``."""
    for bucket in LOOKBACK_BUCKETS:
        if days <= bucket:
            return bucket
    return MAX_LOOKBACK_DAYS


def lookback_days_for(interval: str, need_bars: int, asset_class: str) -> int:
    """Calendar-day lookback that should yield at least ``need_bars`` bars of ``interval``."""
    if interval == "1d":
        if asset_class == "equity":
            days = math.ceil(need_bars * 7 / 5) + 7
        else:
            days = math.ceil(need_bars * 1.1) + 7
    elif interval == "1w":
        days = need_bars * 7 + 21
    elif interval == "1mo":
        days = need_bars * 31 + 45
    else:
        seconds = INTERVAL_SECONDS[interval]
        if asset_class == "equity":
            bars_per_day = (6.5 * 3600 / seconds) * (5 / 7)
            days = math.ceil(need_bars / max(bars_per_day, 0.01)) + 4
        else:
            bars_per_day = 86400 / seconds
            days = math.ceil(need_bars / bars_per_day * 1.15) + 2
    return max(1, min(MAX_LOOKBACK_DAYS, int(days)))


def _td_outputsize(interval: str, days: int) -> int:
    if interval == "1d":
        size = int(days * 5 / 7) + 12
    elif interval == "1w":
        size = int(days / 7) + 6
    elif interval == "1mo":
        size = int(days / 30) + 4
    else:
        seconds = INTERVAL_SECONDS[interval]
        size = int(days * 5 / 7 * (6.5 * 3600 / seconds)) + 15
    return max(10, min(5000, size))


def _bar_epoch(bar: dict[str, Any]) -> float:
    parsed = parse_iso_utc(bar.get("t"))
    return parsed.timestamp() if parsed is not None else 0.0


class AlertsService:
    def __init__(self, services: Any, *, clock=None) -> None:
        self.services = services
        self._clock = clock or time.time

    def _now(self) -> float:
        return float(self._clock())

    # ── profile plumbing ──────────────────────────────────────────────────────

    def _raw_setting(self, key: str, default: Any) -> Any:
        services = self.services
        if services is None:
            return default
        try:
            value = services.settings.get(key)
        except Exception:
            return default
        return default if value is None else value

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        value = self._raw_setting(key, default)
        if isinstance(value, bool):
            return default
        try:
            number = int(float(value))
        except (TypeError, ValueError):
            return default
        return max(low, min(high, number))

    def _str_setting(self, key: str, default: str) -> str:
        value = self._raw_setting(key, default)
        if isinstance(value, (bool, dict, list, tuple)):
            return default
        text = str(value).strip()
        return text if text else default

    def config(self) -> dict[str, Any]:
        return {
            "default_cooldown_minutes": self._int_setting(
                "default_cooldown_minutes", DEFAULT_COOLDOWN_MINUTES, 0, MAX_COOLDOWN_MINUTES
            ),
            "quiet_hours_start": self._str_setting("quiet_hours_start", ""),
            "quiet_hours_end": self._str_setting("quiet_hours_end", ""),
            "timezone": self._str_setting("timezone", "UTC"),
            "quote_cache_minutes": self._int_setting(
                "quote_cache_minutes", DEFAULT_QUOTE_CACHE_MINUTES, 0, 1440
            ),
            "fx_cache_minutes": self._int_setting(
                "fx_cache_minutes", DEFAULT_FX_CACHE_MINUTES, 0, MAX_COOLDOWN_MINUTES
            ),
            "history_cache_minutes": self._int_setting(
                "history_cache_minutes", DEFAULT_HISTORY_CACHE_MINUTES, 0, MAX_COOLDOWN_MINUTES
            ),
            "request_timeout_seconds": self._int_setting(
                "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS, 5, MAX_TIMEOUT_SECONDS
            ),
            "deliver": self._str_setting("deliver", ""),
        }

    def _secret(self, name: str) -> str:
        if self.services is None:
            return ""
        try:
            return str(self.services.secrets.get(name) or "").strip()
        except Exception:
            return ""

    def _clean_label(self, label: Any, field: str = "label") -> str:
        text = "" if label is None else str(label).strip()
        if len(text) > 120:
            raise ValueError(f"{field} must be at most 120 characters")
        return " ".join(text.split())

    # ── watches ───────────────────────────────────────────────────────────────

    def add_watch(self, symbol: Any, asset_class: Any = "auto", label: Any = None) -> dict[str, Any]:
        resolved, cls = resolve_symbol(symbol, asset_class)
        clean_label = self._clean_label(label) if label is not None else None
        now_iso = iso_utc(self._now())
        with store.open_db(self.services) as conn:
            existing = store.find_watch(conn, resolved)
            if existing is not None:
                if clean_label is not None and clean_label != existing["label"]:
                    existing = store.update_watch_label(conn, existing["id"], clean_label) or existing
                return {"created": False, "watch": store.public_watch(existing)}
            watch = store.add_watch(
                conn,
                symbol=resolved,
                asset_class=cls,
                label=clean_label or "",
                created_at=now_iso,
            )
            return {"created": True, "watch": store.public_watch(watch)}

    def list_watches(self) -> list[dict[str, Any]]:
        with store.open_db(self.services) as conn:
            watches = store.fetch_watches(conn)
            counts = store.rule_counts(conn)
            out: list[dict[str, Any]] = []
            for watch in watches:
                total, enabled = counts.get(watch["id"], (0, 0))
                out.append(store.public_watch(watch, rule_count=total, enabled_rules=enabled))
            return out

    def _find_watch(
        self,
        conn: Any,
        *,
        watch_id: int | None = None,
        symbol: Any = None,
    ) -> dict[str, Any]:
        watch: dict[str, Any] | None = None
        if watch_id is not None:
            watch = store.get_watch(conn, int(watch_id))
        elif symbol is not None and str(symbol).strip():
            raw = str(symbol).strip()
            candidate = clean_symbol(raw)
            try:
                candidate, _ = resolve_symbol(raw, "auto")
            except SymbolError:
                pass
            watch = store.find_watch(conn, candidate) or store.find_watch(conn, raw)
        else:
            raise ValueError("a watch symbol or watch_id is required")
        if watch is None:
            which = f"#{watch_id}" if watch_id is not None else repr(symbol)
            raise AlertsError(f"watch {which} was not found; add it with alerts_watch first", reason="not_found")
        return watch

    def remove_watch(self, *, watch_id: int | None = None, symbol: Any = None) -> dict[str, Any]:
        with store.open_db(self.services) as conn:
            watch = self._find_watch(conn, watch_id=watch_id, symbol=symbol)
            removed, rules_removed = store.remove_watch(conn, watch["id"])
            assert removed is not None
            return {"removed": store.public_watch(removed), "rules_removed": rules_removed}

    # ── rules ─────────────────────────────────────────────────────────────────

    def public_rule(self, raw: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
        cooldown = engine.effective_cooldown(raw, cfg)
        if raw.get("pending_alert") and raw.get("state"):
            state = "pending"
        elif raw.get("state"):
            state = "triggered"
        else:
            state = "ok"
        params = raw.get("params") or {}
        return {
            "id": raw["id"],
            "watch_id": raw["watch_id"],
            "symbol": raw.get("symbol", ""),
            "asset_class": raw.get("asset_class", ""),
            "watch_label": raw.get("watch_label", ""),
            "type": raw["rule_type"],
            "label": raw.get("label") or "",
            "params": params,
            "condition": engine.condition_text(raw["rule_type"], params),
            "cooldown_minutes": cooldown,
            "cooldown_explicit": raw.get("cooldown_minutes") is not None,
            "respect_quiet_hours": bool(raw.get("respect_quiet_hours")),
            "enabled": bool(raw.get("enabled")),
            "state": state,
            "last_value": raw.get("last_value"),
            "last_alert_type": raw.get("last_alert_type"),
            "last_alert_at": store.iso_from_ts(raw.get("last_alert_at")),
            "last_triggered_at": store.iso_from_ts(raw.get("last_triggered_at")),
            "last_checked_at": raw.get("last_checked_at"),
            "last_note": raw.get("last_note"),
            "pending_since": store.iso_from_ts(raw.get("pending_since")),
            "created_at": raw.get("created_at"),
            "updated_at": raw.get("updated_at"),
        }

    def add_rule(
        self,
        *,
        rule_type: Any,
        params_raw: dict[str, Any],
        symbol: Any = None,
        watch_id: int | None = None,
        label: Any = None,
        cooldown_minutes: Any = None,
        respect_quiet_hours: Any = True,
        enabled: Any = True,
    ) -> dict[str, Any]:
        if not isinstance(rule_type, str) or rule_type not in engine.RULE_TYPES:
            raise ValueError(f"type must be one of {', '.join(engine.RULE_TYPES)}")
        params = engine.normalize_rule_params(rule_type, params_raw)
        cooldown = (
            None
            if cooldown_minutes is None
            else engine.int_param(cooldown_minutes, "cooldown_minutes", 0, MAX_COOLDOWN_MINUTES)
        )
        clean_label = self._clean_label(label) if label is not None else ""
        now_iso = iso_utc(self._now())
        with store.open_db(self.services) as conn:
            watch = self._find_watch(conn, watch_id=watch_id, symbol=symbol)
            engine.check_rule_for_asset(rule_type, params, watch["asset_class"])
            rule = store.add_rule(
                conn,
                watch_id=watch["id"],
                rule_type=rule_type,
                label=clean_label,
                params=params,
                cooldown_minutes=cooldown,
                respect_quiet_hours=bool(respect_quiet_hours),
                enabled=bool(enabled),
                created_at=now_iso,
            )
        return {"rule": self.public_rule(rule, self.config())}

    def list_rules(
        self, *, watch_id: int | None = None, symbol: Any = None
    ) -> list[dict[str, Any]]:
        cfg = self.config()
        with store.open_db(self.services) as conn:
            filter_id = watch_id
            if symbol is not None and str(symbol).strip():
                filter_id = self._find_watch(conn, symbol=symbol)["id"]
            elif watch_id is not None:
                if store.get_watch(conn, int(watch_id)) is None:
                    raise AlertsError(f"watch #{watch_id} was not found", reason="not_found")
            rules = store.fetch_rules(conn, watch_id=filter_id)
            return [self.public_rule(rule, cfg) for rule in rules]

    def update_rule(self, rule_id: int, changes: dict[str, Any]) -> dict[str, Any]:
        try:
            rid = int(rule_id)
        except (TypeError, ValueError) as exc:
            raise ValueError("rule_id must be an integer") from exc
        now_iso = iso_utc(self._now())
        with store.open_db(self.services) as conn:
            existing = store.get_rule(conn, rid)
            if existing is None:
                raise AlertsError(f"rule #{rid} was not found", reason="not_found")
            rule_type = existing["rule_type"]
            supplied_params = {
                key: value
                for key, value in changes.items()
                if key in RULE_PARAM_FIELDS and value is not None
            }
            db_changes: dict[str, Any] = {}
            if "label" in changes and changes["label"] is not None:
                db_changes["label"] = self._clean_label(changes["label"])
            if "cooldown_minutes" in changes and changes["cooldown_minutes"] is not None:
                db_changes["cooldown_minutes"] = engine.int_param(
                    changes["cooldown_minutes"], "cooldown_minutes", 0, MAX_COOLDOWN_MINUTES
                )
            if "respect_quiet_hours" in changes and changes["respect_quiet_hours"] is not None:
                db_changes["respect_quiet_hours"] = bool(changes["respect_quiet_hours"])
            enabled_changed = False
            if "enabled" in changes and changes["enabled"] is not None:
                db_changes["enabled"] = bool(changes["enabled"])
                enabled_changed = bool(changes["enabled"]) != bool(existing["enabled"])
            params_changed = bool(supplied_params)
            if params_changed:
                params = engine.normalize_rule_params(rule_type, supplied_params, existing=existing["params"])
                engine.check_rule_for_asset(rule_type, params, existing["asset_class"])
                db_changes["params"] = params
            if not db_changes:
                return {"rule": self.public_rule(existing, self.config())}
            db_changes["updated_at"] = now_iso
            updated = store.update_rule_fields(conn, rid, db_changes)
            assert updated is not None
            if params_changed or enabled_changed:
                updated = store.reset_rule_state(conn, rid, updated_at=now_iso) or updated
            return {"rule": self.public_rule(updated, self.config())}

    def remove_rule(self, rule_id: int) -> dict[str, Any]:
        try:
            rid = int(rule_id)
        except (TypeError, ValueError) as exc:
            raise ValueError("rule_id must be an integer") from exc
        with store.open_db(self.services) as conn:
            removed = store.remove_rule(conn, rid)
            if removed is None:
                raise AlertsError(f"rule #{rid} was not found", reason="not_found")
            return {"removed": self.public_rule(removed, self.config())}

    # ── alert log ─────────────────────────────────────────────────────────────

    def history(
        self,
        *,
        limit: Any = 20,
        symbol: Any = None,
        alert_type: Any = None,
        since_hours: Any = None,
    ) -> dict[str, Any]:
        clean_limit = engine.int_param(limit, "limit", 1, 200)
        kind = None
        if alert_type is not None and str(alert_type).strip():
            kind = str(alert_type).strip().lower()
            if kind not in ("triggered", "still_triggered", "resolved"):
                raise ValueError("alert_type must be triggered, still_triggered or resolved")
        hours = None
        if since_hours is not None:
            hours = engine.int_param(since_hours, "since_hours", 1, 8760)
        sym = None
        if symbol is not None and str(symbol).strip():
            raw = str(symbol).strip()
            try:
                sym, _ = resolve_symbol(raw, "auto")
            except SymbolError:
                sym = clean_symbol(raw)
        since_ts = self._now() - hours * 3600.0 if hours is not None else None
        with store.open_db(self.services) as conn:
            rows = store.fetch_alerts(
                conn, limit=clean_limit, symbol=sym, alert_type=kind, since_ts=since_ts
            )
            return {
                "alerts": rows,
                "count": len(rows),
                "filters": {
                    "limit": clean_limit,
                    "symbol": sym,
                    "type": kind,
                    "since_hours": hours,
                },
                "note": "Alerts are the entries alerts_check emitted and logged; the plugin does not push notifications.",
            }

    # ── fetching quotes ───────────────────────────────────────────────────────

    def _finish_quote(
        self, quote: dict[str, Any], symbol: str, asset_class: str, now: float
    ) -> dict[str, Any]:
        quote["symbol"] = symbol
        quote["asset_class"] = asset_class
        quote["fetched_at"] = iso_utc(now)
        quote["source"] = "live"
        quote["stale"] = is_stale(quote.get("as_of"), str(quote.get("delay") or "eod"), now)
        return quote

    def _finish_fx_quote(
        self, symbol: str, quote_code: str, info: dict[str, Any], now: float
    ) -> dict[str, Any]:
        rate = as_float(info.get("rate"))
        if rate is None or rate <= 0:
            raise AlertsError(f"FX provider returned no usable rate for {symbol}", reason="no_data")
        parsed = parse_iso_utc(str(info.get("date") or "")[:10])
        as_of = iso_utc(parsed.timestamp()) if parsed is not None else iso_utc(now)
        quote = {
            "symbol": symbol,
            "price": round_number(rate, 8),
            "currency": quote_code,
            "change": None,
            "pct_change": None,
            "previous_close": None,
            "day_high": None,
            "day_low": None,
            "volume": None,
            "bid": None,
            "ask": None,
            "week52_high": None,
            "week52_low": None,
            "provider": str(info.get("provider") or "frankfurter"),
            "as_of": as_of,
            "delay": "eod",
            "reference_date": str(info.get("date") or ""),
        }
        return self._finish_quote(quote, symbol, "fx", now)

    def _fetch_quote(self, symbol: str, asset_class: str, now: float, cfg: dict[str, Any]) -> dict[str, Any]:
        timeout = cfg["request_timeout_seconds"]
        if asset_class == "crypto":
            errors: list[str] = []
            for name, call in (
                ("coinbase", lambda: providers.coinbase_quote(self.services, symbol, now=now, timeout=timeout)),
                ("kraken", lambda: providers.kraken_quote(self.services, symbol, now=now, timeout=timeout)),
            ):
                try:
                    return self._finish_quote(call(), symbol, asset_class, now)
                except providers.FetchError as exc:
                    errors.append(str(exc))
            raise AlertsError(
                f"all crypto quote providers failed for {symbol}: " + "; ".join(errors),
                reason="no_data",
            )
        if asset_class == "fx":
            base, _, quote_code = symbol.partition("/")
            errors = []
            for call in (
                lambda: providers.frankfurter_rate(self.services, base, quote_code, timeout=timeout),
                lambda: providers.ecb_rate(self.services, base, quote_code, timeout=timeout),
            ):
                try:
                    return self._finish_fx_quote(symbol, quote_code, call(), now)
                except providers.FetchError as exc:
                    errors.append(str(exc))
            raise AlertsError(
                f"all FX quote providers failed for {symbol}: " + "; ".join(errors),
                reason="no_data",
            )
        attempts: list[tuple[str, Any]] = []
        key = self._secret(providers.ENV_FINNHUB)
        if key:
            attempts.append(
                ("finnhub", lambda k=key: providers.finnhub_quote(self.services, symbol, k, now=now, timeout=timeout))
            )
        key = self._secret(providers.ENV_TWELVE_DATA)
        if key:
            attempts.append(
                ("twelvedata", lambda k=key: providers.twelvedata_quote(self.services, symbol, k, now=now, timeout=timeout))
            )
        key = self._secret(providers.ENV_FMP)
        if key:
            attempts.append(
                ("fmp", lambda k=key: providers.fmp_quote(self.services, symbol, k, now=now, timeout=timeout))
            )
        key = self._secret(providers.ENV_ALPHA_VANTAGE)
        if key:
            attempts.append(
                ("alphavantage", lambda k=key: providers.alphavantage_quote(self.services, symbol, k, now=now, timeout=timeout))
            )
        if not attempts:
            raise AlertsError(
                f"no equity quote provider is configured for {symbol}; set one of "
                f"{providers.ENV_FINNHUB}, {providers.ENV_TWELVE_DATA}, "
                f"{providers.ENV_FMP} or {providers.ENV_ALPHA_VANTAGE}",
                reason="no_data",
            )
        errors = []
        for name, call in attempts:
            try:
                return self._finish_quote(call(), symbol, asset_class, now)
            except providers.FetchError as exc:
                errors.append(str(exc))
        raise AlertsError(
            f"all equity quote providers failed for {symbol}: " + "; ".join(errors),
            reason="no_data",
        )

    def _get_quote(self, watch: dict[str, Any], cfg: dict[str, Any], now: float) -> dict[str, Any]:
        cls = watch["asset_class"]
        symbol = watch["symbol"]
        ttl_minutes = cfg["fx_cache_minutes"] if cls == "fx" else cfg["quote_cache_minutes"]
        ttl_seconds = ttl_minutes * 60.0
        key = f"quote:v1:{cls}:{symbol}"
        if ttl_seconds > 0:
            with store.open_db(self.services) as conn:
                cached = store.cache_get(conn, key)
            if (
                cached is not None
                and cached["expires_at"] > now
                and isinstance(cached["value"], dict)
            ):
                quote = dict(cached["value"])
                quote["source"] = "cache"
                quote["cache_age_seconds"] = round(now - cached["fetched_at"], 1)
                quote["stale"] = is_stale(
                    quote.get("as_of"), str(quote.get("delay") or "eod"), now
                )
                return quote
        quote = self._fetch_quote(symbol, cls, now, cfg)
        if ttl_seconds > 0:
            with store.open_db(self.services) as conn:
                store.cache_set(conn, key, quote, now_ts=now, ttl_seconds=ttl_seconds)
        return quote

    # ── fetching history ──────────────────────────────────────────────────────

    def _fetch_history(
        self,
        watch: dict[str, Any],
        interval: str,
        bucket: int,
        cfg: dict[str, Any],
        now: float,
        min_bars: int,
    ) -> dict[str, Any]:
        cls = watch["asset_class"]
        symbol = watch["symbol"]
        timeout = cfg["request_timeout_seconds"]
        since = now - bucket * 86400.0
        if cls == "fx":
            raise AlertsError(
                "FX history is not supported: FX quotes are daily ECB reference rates",
                reason="no_data",
            )
        if cls == "crypto":
            order = (
                ["kraken", "coinbase"]
                if interval == "1d" and min_bars >= 300
                else ["coinbase", "kraken"]
            )
            support = []
            for name in order:
                if (name == "coinbase" and interval in providers.COINBASE_GRANULARITY) or (
                    name == "kraken" and interval in providers.KRAKEN_INTERVAL
                ):
                    support.append(name)
            if not support:
                raise AlertsError(
                    f"no keyless crypto provider supports interval {interval} for {symbol}",
                    reason="no_data",
                )
            errors: list[str] = []
            best: tuple[str, list[dict[str, Any]]] | None = None
            for name in support:
                try:
                    if name == "coinbase":
                        bars = providers.coinbase_candles(
                            self.services, symbol, interval, since=since, timeout=timeout
                        )
                    else:
                        bars = providers.kraken_candles(
                            self.services, symbol, interval, since=since, timeout=timeout
                        )
                except providers.FetchError as exc:
                    errors.append(str(exc))
                    continue
                bars = [bar for bar in bars if _bar_epoch(bar) >= since]
                if not bars:
                    errors.append(f"{name}: no {interval} bars inside the {bucket}-day window")
                    continue
                if min_bars and len(bars) < min_bars:
                    errors.append(f"{name}: only {len(bars)} bars (needed {min_bars})")
                    if best is None or len(bars) > len(best[1]):
                        best = (name, bars)
                    continue
                return {
                    "bars": bars,
                    "provider": name,
                    "delay": "realtime",
                    "notes": [f"{name} crypto {interval} candles, UTC interval starts."],
                }
            if best is not None:
                return {
                    "bars": best[1],
                    "provider": best[0],
                    "delay": "realtime",
                    "notes": [
                        f"Only {len(best[1])} {interval} bars were available from {best[0]} "
                        f"(wanted {min_bars}); rules check coverage before evaluating."
                    ],
                }
            raise AlertsError(
                f"all crypto history providers failed for {symbol} {interval}: " + "; ".join(errors),
                reason="no_data",
            )

        # equity
        intraday = interval in INTRADAY_INTERVALS
        errors = []
        best_equity: tuple[str, list[dict[str, Any]]] | None = None
        configured = 0
        resample_note = None
        if interval == "1w":
            resample_note = "Weekly bars aggregated locally from daily EOD bars."
        elif interval == "1mo":
            resample_note = "Monthly bars aggregated locally from daily EOD bars."

        def consider(
            name: str, bars: list[dict[str, Any]], delay: str, notes: list[str]
        ) -> dict[str, Any] | None:
            nonlocal best_equity
            bars = [bar for bar in bars if _bar_epoch(bar) >= since]
            if not bars:
                errors.append(f"{name}: no {interval} bars inside the {bucket}-day window")
                return None
            if min_bars and len(bars) < min_bars:
                errors.append(f"{name}: only {len(bars)} bars (needed {min_bars})")
                if best_equity is None or len(bars) > len(best_equity[1]):
                    best_equity = (name, bars)
                return None
            return {"bars": bars, "provider": name, "delay": delay, "notes": notes}

        td_key = self._secret(providers.ENV_TWELVE_DATA)
        if td_key and interval in providers.TWELVEDATA_INTERVAL:
            configured += 1
            try:
                bars = providers.twelvedata_history(
                    self.services,
                    symbol,
                    interval,
                    _td_outputsize(interval, bucket),
                    td_key,
                    now=now,
                    timeout=timeout,
                )
                delay = "eod" if interval in ("1d", "1w", "1mo") else "realtime"
                picked = consider(
                    "twelvedata",
                    bars,
                    delay,
                    [
                        "Twelve Data time_series (unadjusted); free plans have credit "
                        "limits (8 credits/min)."
                    ],
                )
                if picked is not None:
                    return picked
            except providers.FetchError as exc:
                errors.append(str(exc))

        if intraday:
            if configured == 0:
                raise AlertsError(
                    f"intraday equity history for {symbol} needs "
                    f"{providers.ENV_TWELVE_DATA} (daily/weekly/monthly also work with an "
                    f"{providers.ENV_FMP} or {providers.ENV_ALPHA_VANTAGE} key)",
                    reason="no_data",
                )
            raise AlertsError(
                f"all equity history providers failed for {symbol} {interval}: " + "; ".join(errors),
                reason="no_data",
            )

        fmp_key = self._secret(providers.ENV_FMP)
        if fmp_key:
            configured += 1
            end_day = datetime.fromtimestamp(now, UTC).date()
            start_day = end_day - timedelta(days=bucket)
            try:
                bars = providers.fmp_history(
                    self.services,
                    symbol,
                    start_day.isoformat(),
                    end_day.isoformat(),
                    fmp_key,
                    timeout=timeout,
                )
                notes = ["FMP historical-price-eod/full: unadjusted end-of-day bars."]
                if interval in ("1w", "1mo"):
                    bars = providers.resample_daily_bars(bars, interval)
                    notes.append(str(resample_note))
                picked = consider("fmp", bars, "eod", notes)
                if picked is not None:
                    return picked
            except providers.FetchError as exc:
                errors.append(str(exc))

        av_key = self._secret(providers.ENV_ALPHA_VANTAGE)
        if av_key:
            configured += 1
            try:
                bars = providers.alphavantage_history(
                    self.services, symbol, av_key, timeout=timeout
                )
                notes = [
                    "Alpha Vantage TIME_SERIES_DAILY compact: at most the latest 100 daily "
                    "bars, unadjusted; free tier 25 requests/day."
                ]
                if interval in ("1w", "1mo"):
                    bars = providers.resample_daily_bars(bars, interval)
                    notes.append(str(resample_note))
                picked = consider("alphavantage", bars, "eod", notes)
                if picked is not None:
                    return picked
            except providers.FetchError as exc:
                errors.append(str(exc))

        if configured == 0:
            raise AlertsError(
                f"no equity history provider is configured for {symbol}; set one of "
                f"{providers.ENV_TWELVE_DATA}, {providers.ENV_FMP} or "
                f"{providers.ENV_ALPHA_VANTAGE}",
                reason="no_data",
            )
        if best_equity is not None:
            return {
                "bars": best_equity[1],
                "provider": best_equity[0],
                "delay": "eod",
                "notes": [
                    f"Only {len(best_equity[1])} {interval} bars were available from "
                    f"{best_equity[0]} (wanted {min_bars}); rules check coverage before evaluating."
                ],
            }
        raise AlertsError(
            f"all equity history providers failed for {symbol} {interval}: " + "; ".join(errors),
            reason="no_data",
        )

    def _get_history(
        self,
        watch: dict[str, Any],
        interval: str,
        bucket: int,
        cfg: dict[str, Any],
        now: float,
        min_bars: int,
    ) -> dict[str, Any]:
        cls = watch["asset_class"]
        symbol = watch["symbol"]
        ttl_seconds = cfg["history_cache_minutes"] * 60.0
        key = f"history:v1:{cls}:{symbol}:{interval}:{bucket}"
        if ttl_seconds > 0:
            with store.open_db(self.services) as conn:
                cached = store.cache_get(conn, key)
            if (
                cached is not None
                and cached["expires_at"] > now
                and isinstance(cached["value"], dict)
                and isinstance(cached["value"].get("bars"), list)
            ):
                entry = dict(cached["value"])
                entry["source"] = "cache"
                entry["cache_age_seconds"] = round(now - cached["fetched_at"], 1)
                return entry
        try:
            fetched = self._fetch_history(watch, interval, bucket, cfg, now, min_bars)
        except (AlertsError, providers.FetchError) as exc:
            return {"error": str(exc)}
        entry = {
            **fetched,
            "symbol": symbol,
            "asset_class": cls,
            "interval": interval,
            "lookback_days": bucket,
            "fetched_at": iso_utc(now),
            "source": "live",
        }
        if ttl_seconds > 0:
            with store.open_db(self.services) as conn:
                store.cache_set(conn, key, entry, now_ts=now, ttl_seconds=ttl_seconds)
        return entry

    # ── history planning ──────────────────────────────────────────────────────

    def _history_need(
        self, rule: dict[str, Any], quote: dict[str, Any]
    ) -> tuple[str, int, int] | None:
        """``(interval, lookback_days, min_bars)`` a rule needs, or None when it needs no bars."""
        rule_type = rule["rule_type"]
        params = rule.get("params") or {}
        cls = rule.get("asset_class", "equity")
        if rule_type in ("rsi_above", "rsi_below"):
            interval = params.get("interval", "1d")
            need_bars = int(params.get("period", 14)) + 1
        elif rule_type == "sma_cross":
            interval = params.get("interval", "1d")
            need_bars = int(params.get("slow", 200)) + 1
        elif rule_type == "volume_spike":
            return ("1d", lookback_days_for("1d", int(params.get("avg_period", 20)) + 1, cls), int(params.get("avg_period", 20)) + 1)
        elif rule_type in ("high_52w", "low_52w"):
            field = "week52_high" if rule_type == "high_52w" else "week52_low"
            if quote.get(field) is not None:
                return None
            lookback = int(params.get("lookback_days", 365))
            min_bars = 330 if cls == "crypto" else 180
            return ("1d", lookback + 5, min_bars)
        else:
            return None
        lookback = lookback_days_for(interval, need_bars, cls)
        return (interval, lookback, need_bars)

    # ── check ─────────────────────────────────────────────────────────────────

    def check(self, symbol: Any = None) -> dict[str, Any]:
        cfg = self.config()
        now = self._now()
        now_iso = iso_utc(now)
        quiet = quiet_hours_state(
            now, cfg["quiet_hours_start"], cfg["quiet_hours_end"], cfg["timezone"]
        )
        filter_symbol: str | None = None
        if symbol is not None and str(symbol).strip():
            raw = str(symbol).strip()
            try:
                filter_symbol, _ = resolve_symbol(raw, "auto")
            except SymbolError:
                filter_symbol = clean_symbol(raw)

        with store.open_db(self.services) as conn:
            watches_all = store.fetch_watches(conn)
            rules_all = store.fetch_rules(conn, enabled_only=True)

        if filter_symbol is not None:
            raw_upper = clean_symbol(symbol)
            watches = [
                watch
                for watch in watches_all
                if watch["symbol"].upper() in (filter_symbol, raw_upper)
            ]
            if not watches:
                raise AlertsError(
                    f"no watch matches symbol {symbol!r}; list watches with alerts_watch",
                    reason="not_found",
                )
        else:
            watches = watches_all
        watch_ids = {watch["id"] for watch in watches}
        rules = [rule for rule in rules_all if rule["watch_id"] in watch_ids]
        rules_by_watch: dict[int, list[dict[str, Any]]] = {}
        for rule in rules:
            rules_by_watch.setdefault(rule["watch_id"], []).append(rule)
        watches = [watch for watch in watches if watch["id"] in rules_by_watch]
        watch_by_id = {watch["id"]: watch for watch in watches}

        base_result: dict[str, Any] = {
            "checked_at": now_iso,
            "quiet_hours": quiet,
            "settings": {
                "default_cooldown_minutes": cfg["default_cooldown_minutes"],
                "timezone": cfg["timezone"],
            },
            "watches_checked": len(watches),
            "rules_checked": len(rules),
            "rules_evaluated": 0,
            "alerts_count": 0,
            "alerts": [],
            "triggered": [],
            "dedupe": [],
            "suppressed": [],
            "skipped": [],
            "errors": [],
            "text": "",
            "delivery": {"pushed": False, "note": DELIVERY_NOTE},
        }
        if filter_symbol is not None:
            base_result["filter"] = {"symbol": filter_symbol}
        if not watches:
            return base_result

        errors: list[dict[str, Any]] = base_result["errors"]
        skipped: list[dict[str, Any]] = base_result["skipped"]
        alerts: list[dict[str, Any]] = base_result["alerts"]
        triggered_now: list[dict[str, Any]] = base_result["triggered"]
        dedupe: list[dict[str, Any]] = base_result["dedupe"]
        suppressed: list[dict[str, Any]] = base_result["suppressed"]

        quotes: dict[int, dict[str, Any]] = {}
        for watch in watches:
            try:
                quotes[watch["id"]] = self._get_quote(watch, cfg, now)
            except (AlertsError, providers.FetchError, store.StoreError) as exc:
                errors.append(
                    {"symbol": watch["symbol"], "source": "quote", "error": str(exc)}
                )

        # Crypto quotes without a provider day change: derive it from daily candles when a
        # pct_change rule needs it (Coinbase's ticker carries no previous close).
        fetched_sources: dict[tuple[int, str], dict[str, Any]] = {}
        for watch in watches:
            quote = quotes.get(watch["id"])
            if quote is None or watch["asset_class"] != "crypto":
                continue
            if as_float(quote.get("pct_change")) is not None:
                continue
            needs_pct = any(
                rule["rule_type"] in ("pct_change_above", "pct_change_below")
                for rule in rules_by_watch.get(watch["id"], [])
            )
            if not needs_pct:
                continue
            entry = self._get_history(watch, "1d", 30, cfg, now, 2)
            fetched_sources[(watch["id"], "1d")] = {"bucket": 30, "min_bars": 2, "entry": entry}
            if entry.get("error"):
                errors.append(
                    {
                        "symbol": watch["symbol"],
                        "source": "history",
                        "interval": "1d",
                        "error": str(entry["error"]),
                    }
                )
                continue
            bars = entry.get("bars") or []
            if len(bars) >= 2:
                prev_close = as_float(bars[-2].get("c"))
                price = as_float(quote.get("price"))
                if prev_close is not None and prev_close > 0 and price is not None:
                    change = price - prev_close
                    quote["change"] = round_number(change, 8)
                    quote["previous_close"] = round_number(prev_close, 8)
                    quote["pct_change"] = round_number(change / prev_close * 100.0, 6)
                    quote["pct_change_source"] = (
                        f"derived from {entry.get('provider')} daily closes"
                    )

        # Plan one history fetch per (watch, interval), sized for the hungriest rule.
        plans: dict[tuple[int, str], dict[str, int]] = {}
        for watch in watches:
            quote = quotes.get(watch["id"])
            if quote is None:
                continue
            for rule in rules_by_watch.get(watch["id"], []):
                need = self._history_need(rule, quote)
                if need is None:
                    continue
                interval, lookback, min_bars = need
                plan = plans.setdefault((watch["id"], interval), {"bucket": 0, "min_bars": 0})
                plan["bucket"] = max(plan["bucket"], bucketize(lookback))
                plan["min_bars"] = max(plan["min_bars"], min_bars)

        histories: dict[tuple[int, str], dict[str, Any]] = {}
        for (watch_id, interval), plan in plans.items():
            watch = watch_by_id[watch_id]
            existing = fetched_sources.get((watch_id, interval))
            if (
                existing is not None
                and not existing["entry"].get("error")
                and existing["bucket"] >= plan["bucket"]
                and existing["min_bars"] >= plan["min_bars"]
            ):
                histories[(watch_id, interval)] = existing["entry"]
                continue
            entry = self._get_history(watch, interval, plan["bucket"], cfg, now, plan["min_bars"])
            histories[(watch_id, interval)] = entry
            if entry.get("error"):
                errors.append(
                    {
                        "symbol": watch["symbol"],
                        "source": "history",
                        "interval": interval,
                        "error": str(entry["error"]),
                    }
                )

        evaluated = 0
        with store.open_db(self.services) as conn:
            # Re-read the enabled rules inside the write transaction so the state changes
            # apply to the current rows (not the snapshot read before the network calls).
            fresh_rules = {
                rule["id"]: rule for rule in store.fetch_rules(conn, enabled_only=True)
            }
            for rule in rules:
                current = fresh_rules.get(rule["id"], rule)
                watch = watch_by_id[current["watch_id"]]
                quote = quotes.get(watch["id"])
                if quote is None:
                    reason = "quote unavailable for this symbol (see errors)"
                    skipped.append(
                        {
                            "rule_id": current["id"],
                            "symbol": watch["symbol"],
                            "rule_type": current["rule_type"],
                            "reason": reason,
                        }
                    )
                    dedupe.append(
                        {
                            "rule_id": current["id"],
                            "symbol": watch["symbol"],
                            "rule_type": current["rule_type"],
                            "state": "unknown",
                            "last_value": current.get("last_value"),
                            "last_checked_at": current.get("last_checked_at"),
                            "last_alert_type": current.get("last_alert_type"),
                            "last_alert_at": store.iso_from_ts(current.get("last_alert_at")),
                            "next_repeat_at": None,
                            "cooldown_minutes": engine.effective_cooldown(current, cfg),
                            "pending_since": store.iso_from_ts(current.get("pending_since")),
                            "last_note": current.get("last_note"),
                            "suppressed": None,
                        }
                    )
                    continue
                rule_history = {
                    interval: entry
                    for (wid, interval), entry in histories.items()
                    if wid == watch["id"]
                }
                try:
                    evaluation = engine.evaluate_rule(
                        current, quote, rule_history, now_ts=now
                    )
                except Exception as exc:  # noqa: BLE001 - one bad rule must not stop the check
                    logger.warning(
                        "market-alerts: rule %s evaluation failed (%s)",
                        current["id"],
                        type(exc).__name__,
                    )
                    skipped.append(
                        {
                            "rule_id": current["id"],
                            "symbol": watch["symbol"],
                            "rule_type": current["rule_type"],
                            "reason": f"evaluation failed ({type(exc).__name__})",
                        }
                    )
                    continue
                outcome = engine.transition(
                    current, evaluation, cfg=cfg, now_ts=now, quiet=quiet
                )
                updated = store.update_rule_fields(
                    conn, current["id"], {**outcome["updates"], "updated_at": now_iso}
                )
                if updated is None:
                    continue
                alert = outcome["alert"]
                alert_emitted = False
                if alert is not None:
                    alert_id = store.insert_alert(conn, alert, now_ts=now)
                    alert["id"] = alert_id
                    alerts.append(alert)
                    alert_emitted = True
                if evaluation.triggered is None:
                    skipped.append(
                        {
                            "rule_id": current["id"],
                            "symbol": watch["symbol"],
                            "rule_type": current["rule_type"],
                            "reason": evaluation.note,
                        }
                    )
                    state_label = "unknown"
                else:
                    evaluated += 1
                    if updated.get("pending_alert") and updated.get("state"):
                        state_label = "pending"
                    elif updated.get("state"):
                        state_label = "triggered"
                    else:
                        state_label = "ok"
                suppressed_reason = outcome["suppressed"]
                if suppressed_reason:
                    suppressed.append(
                        {
                            "rule_id": current["id"],
                            "symbol": watch["symbol"],
                            "rule_type": current["rule_type"],
                            "reason": suppressed_reason,
                            "detail": outcome["suppressed_detail"],
                        }
                    )
                cooldown = engine.effective_cooldown(current, cfg)
                last_alert_at = updated.get("last_alert_at")
                next_repeat_at = None
                if (
                    state_label == "triggered"
                    and current["rule_type"] != "sma_cross"
                    and cooldown > 0
                    and last_alert_at is not None
                ):
                    next_repeat_at = iso_utc(float(last_alert_at) + cooldown * 60.0)
                dedupe.append(
                    {
                        "rule_id": current["id"],
                        "symbol": watch["symbol"],
                        "rule_type": current["rule_type"],
                        "state": state_label,
                        "last_value": updated.get("last_value"),
                        "last_checked_at": updated.get("last_checked_at"),
                        "last_alert_type": updated.get("last_alert_type"),
                        "last_alert_at": store.iso_from_ts(updated.get("last_alert_at")),
                        "next_repeat_at": next_repeat_at,
                        "cooldown_minutes": cooldown,
                        "pending_since": store.iso_from_ts(updated.get("pending_since")),
                        "last_note": updated.get("last_note"),
                        "suppressed": suppressed_reason,
                    }
                )
                if evaluation.triggered is True:
                    triggered_now.append(
                        {
                            "rule_id": current["id"],
                            "watch_id": watch["id"],
                            "symbol": watch["symbol"],
                            "label": current.get("label") or watch.get("label") or "",
                            "rule_type": current["rule_type"],
                            "condition": evaluation.condition,
                            "value": evaluation.value,
                            "alert_emitted": alert_emitted,
                            "suppressed": suppressed_reason,
                        }
                    )
            conn.commit()

        base_result["rules_evaluated"] = evaluated
        base_result["alerts_count"] = len(alerts)
        base_result["text"] = engine.render_alert_text(alerts)
        return base_result

    # ── cron recommendation ───────────────────────────────────────────────────

    def schedule_spec(self, *, minutes: Any = 15, deliver: Any = None) -> dict[str, Any]:
        cfg = self.config()
        clean_minutes = engine.int_param(minutes if minutes is not None else 15, "minutes", 1, 1440)
        target = (
            self._str_setting("deliver", "")
            if deliver is None or not str(deliver).strip()
            else str(deliver).strip()
        )
        schedule = f"{clean_minutes}m"
        parts = ["eva", "cron", "create", schedule, CRON_PROMPT, "--name", JOB_NAME]
        if target:
            parts += ["--deliver", target]
        parts.append("--no-wrap-response")
        command = " ".join(shlex.quote(part) for part in parts)
        return {
            "name": JOB_NAME,
            "schedule": schedule,
            "minutes": clean_minutes,
            "prompt": CRON_PROMPT,
            "deliver": target,
            "deliver_label": target or "Eva's default cron delivery target",
            "command": command,
            "note": (
                "The plugin does not push notifications. This job runs `alerts_check`; the "
                "agent replies with the returned text, or [SILENT] when it is empty, and Eva "
                "cron delivers that reply to the target."
            ),
        }

    def provider_status(self) -> list[dict[str, Any]]:
        """Which providers are usable now (for README/CLI diagnostics)."""
        return [
            {
                "id": "coinbase",
                "kind": ["quote", "history"],
                "key_env": None,
                "configured": True,
                "delay": "realtime",
            },
            {
                "id": "kraken",
                "kind": ["quote", "history"],
                "key_env": None,
                "configured": True,
                "delay": "realtime",
            },
            {
                "id": "frankfurter",
                "kind": ["fx"],
                "key_env": None,
                "configured": True,
                "delay": "eod",
            },
            {
                "id": "ecb",
                "kind": ["fx"],
                "key_env": None,
                "configured": True,
                "delay": "eod",
            },
            {
                "id": "finnhub",
                "kind": ["quote"],
                "key_env": providers.ENV_FINNHUB,
                "configured": bool(self._secret(providers.ENV_FINNHUB)),
                "delay": "realtime",
            },
            {
                "id": "twelvedata",
                "kind": ["quote", "history"],
                "key_env": providers.ENV_TWELVE_DATA,
                "configured": bool(self._secret(providers.ENV_TWELVE_DATA)),
                "delay": "realtime",
            },
            {
                "id": "fmp",
                "kind": ["quote", "history"],
                "key_env": providers.ENV_FMP,
                "configured": bool(self._secret(providers.ENV_FMP)),
                "delay": "eod",
            },
            {
                "id": "alphavantage",
                "kind": ["quote", "history"],
                "key_env": providers.ENV_ALPHA_VANTAGE,
                "configured": bool(self._secret(providers.ENV_ALPHA_VANTAGE)),
                "delay": "eod",
            },
        ]
