"""StrategyLabService: orchestration behind Strategy Lab tools and CLI commands.

Ties together strategy resolution (templates, saved strategies, inline YAML), data
loading (Coinbase/Kraken crypto, BYO-key equities, CSV) with the SQLite cache,
the backtest engine, walk-forward analysis and the saved-strategy store.
"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import data as data_mod
from .engine import run_engine
from .errors import StrategyError
from .metrics import summarize_engine
from .models import Bar, utc_iso
from .schema import (
    INDICATOR_TYPES,
    Strategy,
    parse_strategy,
    schema_document,
    strategy_summary,
)
from .store import SqliteStore
from .templates import TEMPLATE_NAMES, get_template, template_list
from .walkforward import OBJECTIVES, run_walk_forward

#: setting name -> (default, minimum, maximum)
SETTINGS: dict[str, tuple[float, float, float]] = {
    "fees_bps": (10.0, 0.0, 1000.0),
    "slippage_bps": (5.0, 0.0, 1000.0),
    "risk_free_rate": (0.04, -0.99, 1.0),
    "initial_cash": (10000.0, 1.0, 1e12),
    "history_cache_ttl_seconds": (21600.0, 0.0, 2592000.0),
    "stale_cache_ttl_seconds": (604800.0, 0.0, 31536000.0),
    "default_max_bars": (1000.0, 50.0, 5000.0),
    "request_interval_ms": (300.0, 0.0, 10000.0),
    "max_walk_forward_windows": (24.0, 1.0, 100.0),
    "max_grid_combinations": (64.0, 1.0, 500.0),
}

SAVED_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

ASSUMPTIONS: tuple[str, ...] = (
    "Signals use closed bars only: indicators are streaming state machines fed one bar at a time and never "
    "see a future bar. A signal generated at bar t's close is executed at bar t+1's open.",
    "No look-ahead: a rule is only true when every operand is available; during indicator warm-up conditions "
    "are unknown (no signal). Buy-and-hold therefore fills at the second bar's open, not the first bar's close.",
    "Slippage moves every fill against you by slippage_bps (buy: open x (1 + slip), sell: open x (1 - slip)); "
    "fees are charged on executed notional at fees_bps per side. Costs are applied to every fill, including "
    "risk-off rotations.",
    "Positions are all-in (100% of cash) long or flat with fractional units: no leverage, no short selling, "
    "no margin, no taxes, no dividends (price return only; provider bars may be split/dividend unadjusted).",
    "Stop-loss, trailing-stop and take-profit levels are evaluated on bar closes - not intrabar highs or lows - "
    "and exit at the next bar's open, so a gap can fill far beyond the level. Priority when several fire on the "
    "same bar: stop_loss, trailing_stop, take_profit, then the strategy exit rule.",
    "Risk rules apply while holding the primary asset only. The risk-off asset (when the strategy has a "
    "risk_off block) is held instead of cash; if its entry rule is false the strategy stays in cash.",
    "An exit only leaves the position: if the entry rule is still true on the next closed bar (for example an "
    "always-true entry with a stop-loss), the strategy can re-enter at the following open. Add a recovery or "
    "filter condition to the entry rule if you want a cooldown.",
    "Equity is marked to market at each bar's close; returns are simple period returns. Volatility, Sharpe "
    "and Sortino are annualised with periods_per_year = return observations / years in the evaluated span, "
    "so the factor follows the actual bar frequency (about 365 daily crypto, 252 daily equities, 52 weekly).",
    "Sharpe and Sortino subtract risk_free_rate / periods_per_year from each period's return (simple, not "
    "compounded). Sortino's downside deviation uses all periods: sqrt(mean(min(0, excess)^2)).",
    "Max drawdown is the largest peak-to-trough equity decline (a positive fraction) with peak, trough and "
    "recovery dates; Calmar = CAGR / max drawdown. Hit rate and profit factor use closed round-trip trades "
    "only; an open position at the end is reported separately and is not counted as a trade.",
    "Turnover = total filled notional / mean equity over the evaluated span. Exposure is the share of "
    "evaluated bars that ended with a position.",
    "One symbol's price history is used exactly as supplied: the symbol was chosen today (survivorship and "
    "selection bias), corporate actions are not corrected, and free provider data may be delayed, unadjusted "
    "or incomplete (Coinbase caps a request at 300 candles, Kraken at 720 bars, Alpha Vantage compact at 100 "
    "daily bars; the plugin paginates where the provider allows it).",
    "Backtests are hypothetical simulations of one historical path. They ignore market impact, liquidity, "
    "borrow costs, taxes and the possibility that the future differs from the past. Past performance does "
    "not predict future results and nothing here is investment advice. No orders are placed.",
)

WALK_FORWARD_ASSUMPTIONS: tuple[str, ...] = (
    "Each train window warms indicators on bars before the window (history that was already known), but "
    "trading is simulated only inside the window and starts flat at its first bar.",
    "Each test window starts flat at its first bar with indicators warmed on bars up to the train/test "
    "boundary; its first signal fills at the next bar's open. No test bar is ever used to choose parameters.",
    "The parameter set is the one with the best objective on the train window (ties broken by higher total "
    "return, then grid order); combinations whose objective is undefined (for example Sharpe with zero "
    "volatility) are skipped.",
    "Test windows are compounded in order into one out-of-sample equity curve. Gaps between windows (when "
    "step_bars > test_bars) are untested and excluded from aggregate metrics and years.",
    "Walk-forward reduces, but does not remove, overfitting: each selection is still an in-sample grid "
    "search, short windows are noisy, and one historical path is not statistical evidence.",
)


@dataclass
class ResolvedStrategy:
    strategy: Strategy
    yaml: str
    source: str  # "template" | "saved" | "inline"
    name: str


@dataclass
class Prepared:
    resolved: ResolvedStrategy
    symbol: str
    bars: list[Bar]
    risk_off_bars: list[Bar] | None
    primary_data: data_mod.LoadedData
    risk_off_data: dict[str, Any] | None
    notes: list[str] = field(default_factory=list)
    risk_off_symbol: str | None = None

    @property
    def strategy(self) -> Strategy:
        return self.resolved.strategy


class StrategyLabService:
    def __init__(self, services: Any, *, clock=None) -> None:
        self.services = services
        self._clock = clock or time.time
        self.store = SqliteStore(getattr(services, "data_dir"), services, clock=self._clock)
        self._sleep = time.sleep

    # ── settings and validated overrides ──────────────────────────────────────

    def _raw_setting(self, key: str) -> Any:
        default = SETTINGS[key][0]
        settings = getattr(self.services, "settings", None)
        if settings is None:
            return default
        try:
            return settings.get(key, default)
        except Exception:  # noqa: BLE001 - a broken reader falls back to the default
            return default

    def _setting(self, key: str) -> float:
        default, low, high = SETTINGS[key]
        raw = self._raw_setting(key)
        try:
            number = float(raw)
        except (TypeError, ValueError):
            return float(default)
        if not math.isfinite(number):
            return float(default)
        return max(low, min(high, number))

    @property
    def fees_bps(self) -> float:
        return self._setting("fees_bps")

    @property
    def slippage_bps(self) -> float:
        return self._setting("slippage_bps")

    @property
    def risk_free_rate(self) -> float:
        return self._setting("risk_free_rate")

    @property
    def initial_cash(self) -> float:
        return self._setting("initial_cash")

    @property
    def history_cache_ttl_seconds(self) -> float:
        return self._setting("history_cache_ttl_seconds")

    @property
    def stale_cache_ttl_seconds(self) -> float:
        return self._setting("stale_cache_ttl_seconds")

    @property
    def request_interval_ms(self) -> float:
        return self._setting("request_interval_ms")

    def _resolved_number(self, value: Any, key: str) -> float:
        number = self._setting(key) if value is None else value
        if isinstance(number, bool) or not isinstance(number, (int, float)):
            raise StrategyError(f"{key} must be a number.", reason="invalid_arguments")
        result = float(number)
        _, low, high = SETTINGS[key]
        if not math.isfinite(result) or result < low or result > high:
            raise StrategyError(
                f"{key} must be between {low:g} and {high:g} (got {value!r}).", reason="invalid_arguments"
            )
        return result

    def _max_bars(self, value: Any) -> int:
        if value is None:
            return int(self._setting("default_max_bars"))
        if isinstance(value, bool) or not isinstance(value, int):
            raise StrategyError("max_bars must be a whole number.", reason="invalid_arguments")
        if value < 50 or value > 5000:
            raise StrategyError("max_bars must be between 50 and 5000.", reason="invalid_arguments")
        return int(value)

    def _max_rows(self, value: Any) -> int:
        if value is None:
            return 200
        if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > 2000:
            raise StrategyError("max_rows must be between 1 and 2000.", reason="invalid_arguments")
        return int(value)

    # ── strategy listing and resolution ───────────────────────────────────────

    def list_strategies(self, *, include_yaml: bool = True) -> dict[str, Any]:
        warnings: list[str] = []
        saved: list[dict[str, Any]] = []
        try:
            saved = self.store.list_strategies()
        except StrategyError as exc:
            warnings.append(str(exc))
        result: dict[str, Any] = {
            "templates": template_list(include_yaml=include_yaml),
            "saved": saved,
            "saved_count": len(saved),
            "schema": schema_document(),
            "execution_model": {
                "signal_timing": "rules are evaluated on the closed bar t; orders fill at the open of bar t+1",
                "sizing": "all-in long or flat, fractional units, no leverage, no short selling",
                "fees": "fees_bps is charged on executed notional per side",
                "slippage": "slippage_bps moves the fill price against you per side",
                "stops": "stop-loss / trailing-stop / take-profit are checked on closes and fill at the next open",
                "risk_off": "optional second asset held instead of cash while the primary exit conditions are active",
                "warmup": "indicator values are unknown (no signal) until enough closed bars exist",
                "data": "keyless crypto via Coinbase Exchange candles (Kraken fallback), BYO-key equities, or a CSV data_path",
                "disclaimer": "backtests are hypothetical; no orders are placed and nothing here is investment advice",
            },
            "indicator_types": list(INDICATOR_TYPES),
            "objectives": list(OBJECTIVES),
            "warnings": warnings,
        }
        return result

    def resolve_strategy(self, name: str | None = None, yaml_text: str | None = None) -> ResolvedStrategy:
        clean_name = str(name).strip() if name is not None and str(name).strip() else None
        clean_yaml = yaml_text if isinstance(yaml_text, str) and yaml_text.strip() else None
        if clean_name and clean_yaml:
            raise StrategyError(
                "Provide either strategy (a template or saved name) or yaml (inline), not both.",
                reason="invalid_arguments",
            )
        if not clean_name and not clean_yaml:
            raise StrategyError(
                "Provide a strategy: a template/saved name or inline strategy YAML. "
                f"Built-in templates: {', '.join(TEMPLATE_NAMES)}.",
                reason="invalid_arguments",
            )
        if clean_name:
            template = get_template(clean_name)
            if template is not None:
                try:
                    parsed = parse_strategy(text=template["yaml"], name=template["name"])
                except StrategyError as exc:  # pragma: no cover - templates are tested
                    raise StrategyError(
                        f"Built-in template '{template['name']}' failed validation: {exc}",
                        reason="invalid_strategy",
                    ) from exc
                return ResolvedStrategy(parsed, template["yaml"], "template", template["name"])
            lookup = clean_name.lower()
            record = self.store.get_strategy(lookup)
            if record is None:
                saved_names: list[str] = []
                try:
                    saved_names = [item["name"] for item in self.store.list_strategies()]
                except StrategyError:
                    saved_names = []
                hint = f"; saved strategies: {', '.join(saved_names)}" if saved_names else ""
                raise StrategyError(
                    f"Unknown strategy '{clean_name}'. Built-in templates: {', '.join(TEMPLATE_NAMES)}{hint}.",
                    reason="unknown_strategy",
                )
            try:
                parsed = parse_strategy(text=str(record["yaml"]), name=str(record["name"]))
            except StrategyError as exc:
                raise StrategyError(
                    f"Saved strategy '{record['name']}' is not a valid strategy any more: {exc}",
                    reason="invalid_strategy",
                ) from exc
            return ResolvedStrategy(parsed, str(record["yaml"]), "saved", str(record["name"]))
        assert clean_yaml is not None
        parsed = parse_strategy(text=clean_yaml)
        return ResolvedStrategy(parsed, clean_yaml, "inline", parsed.name or "inline")

    # ── data loading with SQLite cache ────────────────────────────────────────

    def _cache_key(self, kind: str, symbol: str, interval: str, max_bars: int) -> str:
        return f"ohlcv:v1:{kind}:{symbol}:{interval}:{max_bars}"

    def _data_from_record(
        self, record: Mapping[str, Any], *, symbol: str, interval: str, cached: bool, stale: bool
    ) -> data_mod.LoadedData:
        bars = [
            Bar(
                t=int(row[0]),
                open=float(row[1]),
                high=float(row[2]),
                low=float(row[3]),
                close=float(row[4]),
                volume=float(row[5]),
            )
            for row in record.get("bars", [])
        ]
        return data_mod.LoadedData(
            bars=bars,
            source=str(record.get("source", "unknown")),
            label=str(record.get("label", "")),
            delay=str(record.get("delay", "")),
            symbol=symbol,
            interval=interval,
            fetched_at=record.get("fetched_at"),
            warnings=list(record.get("warnings") or []),
            cached=cached,
            stale=stale,
        )

    def _load_provider_data(
        self, symbol: str, asset_class: str, interval: str, max_bars: int, now: float
    ) -> data_mod.LoadedData:
        raw_symbol = data_mod.normalize_symbol(symbol)
        if not raw_symbol:
            raise StrategyError("symbol must not be empty.", reason="invalid_arguments")
        cls = data_mod.classify_symbol(raw_symbol, asset_class)
        interval = str(interval or "1d").strip().lower()
        if cls == "crypto":
            if interval not in data_mod.CRYPTO_INTERVALS:
                raise StrategyError(
                    f"Crypto history supports intervals: {', '.join(data_mod.CRYPTO_INTERVALS)}.",
                    reason="invalid_arguments",
                )
            resolved = data_mod.crypto_pair(raw_symbol)
            kind = "crypto"
        else:
            if interval not in data_mod.EQUITY_INTERVALS:
                raise StrategyError(
                    f"Equity history supports intervals: {', '.join(data_mod.EQUITY_INTERVALS)}; "
                    "use a crypto pair for intraday bars or a CSV data_path.",
                    reason="invalid_arguments",
                )
            resolved = raw_symbol
            kind = "equity"

        cache_key = self._cache_key(kind, resolved, interval, max_bars)
        ttl = self.history_cache_ttl_seconds
        stale_ttl = self.stale_cache_ttl_seconds
        if ttl > 0:
            cached = self.store.get(cache_key, ttl)
            if cached is not None:
                value, fresh = cached
                if fresh and isinstance(value, dict) and value.get("bars"):
                    return self._data_from_record(
                        value, symbol=resolved, interval=interval, cached=True, stale=False
                    )
        stale_record: dict[str, Any] | None = None
        if ttl > 0 and stale_ttl > ttl:
            entry = self.store.get(cache_key, stale_ttl)
            if (
                entry is not None
                and entry[1] is True  # inside the stale window
                and isinstance(entry[0], dict)
                and entry[0].get("bars")
            ):
                stale_record = entry[0]

        http = getattr(self.services, "http", None)
        secrets = getattr(self.services, "secrets", None)
        try:
            if cls == "crypto":
                bars, provider, warnings = data_mod.fetch_crypto_history(
                    http,
                    resolved,
                    interval,
                    max_bars=max_bars,
                    now=now,
                    sleep=self._sleep,
                    interval_ms=self.request_interval_ms,
                )
                delay = "realtime"
                label = (
                    "Coinbase Exchange public candles (keyless)"
                    if provider == "coinbase"
                    else "Kraken public OHLC (keyless)"
                )
            else:
                bars, provider, warnings = data_mod.fetch_equity_history(
                    http,
                    secrets,
                    resolved,
                    interval,
                    max_bars=max_bars,
                    now=now,
                    sleep=self._sleep,
                    interval_ms=self.request_interval_ms,
                )
                delay = "eod"
                label = {
                    "twelvedata": "Twelve Data time_series (daily, unadjusted)",
                    "fmp": "FMP historical-price-eod/full (daily, unadjusted)",
                    "alphavantage": "Alpha Vantage TIME_SERIES_DAILY compact (unadjusted)",
                }.get(provider, provider)
        except StrategyError as exc:
            if stale_record is not None:
                loaded = self._data_from_record(
                    stale_record, symbol=resolved, interval=interval, cached=True, stale=True
                )
                loaded.warnings.append(
                    f"Served from an expired local cache after provider failure: {exc}"
                )
                return loaded
            raise

        record = {
            "bars": [[bar.t, bar.open, bar.high, bar.low, bar.close, bar.volume] for bar in bars],
            "source": provider,
            "label": label,
            "delay": delay,
            "fetched_at": now,
            "warnings": list(warnings),
        }
        if ttl > 0:
            self.store.set(cache_key, record, ttl)
        return data_mod.LoadedData(
            bars=bars,
            source=provider,
            label=label,
            delay=delay,
            symbol=resolved,
            interval=interval,
            fetched_at=now,
            warnings=list(warnings),
            cached=False,
            stale=False,
        )

    def _load_bars(
        self,
        *,
        symbol: str | None,
        data_path: str | None,
        asset_class: str,
        interval: str,
        max_bars: Any,
        now: float,
    ) -> data_mod.LoadedData:
        if data_path is not None and str(data_path).strip():
            csv_limit = self._max_bars(max_bars) if max_bars is not None else None
            return data_mod.load_csv(
                str(data_path), self.services, symbol=symbol or None, max_bars=csv_limit
            )
        if not symbol or not str(symbol).strip():
            raise StrategyError(
                "symbol is required unless data_path (a CSV file) is given.", reason="invalid_arguments"
            )
        return self._load_provider_data(str(symbol), asset_class, interval, self._max_bars(max_bars), now)

    def _prepare(
        self,
        *,
        symbol: str | None,
        strategy: str | None,
        yaml_text: str | None,
        data_path: str | None,
        risk_off_data_path: str | None,
        interval: str,
        asset_class: str,
        max_bars: Any,
        risk_off_symbol: str | None,
        now: float,
    ) -> Prepared:
        resolved = self.resolve_strategy(strategy, yaml_text)
        primary = self._load_bars(
            symbol=symbol,
            data_path=data_path,
            asset_class=asset_class,
            interval=interval,
            max_bars=max_bars,
            now=now,
        )
        notes: list[str] = []
        bars = list(primary.bars)
        risk_off_bars: list[Bar] | None = None
        risk_off_data: dict[str, Any] | None = None
        effective_risk_off: str | None = None

        if resolved.strategy.risk_off is not None:
            effective_risk_off = str(risk_off_symbol or resolved.strategy.risk_off.symbol).strip().upper()
            if not effective_risk_off:
                raise StrategyError("risk_off_symbol must not be empty.", reason="invalid_arguments")
            if data_path is not None and str(data_path).strip():
                if not risk_off_data_path or not str(risk_off_data_path).strip():
                    raise StrategyError(
                        "This strategy holds a risk-off asset. With a CSV data_path you must also pass "
                        "risk_off_data_path (a CSV for the risk-off symbol on the same dates).",
                        reason="invalid_arguments",
                    )
                other = data_mod.load_csv(
                    str(risk_off_data_path), self.services, symbol=effective_risk_off, max_bars=None
                )
            else:
                other = self._load_provider_data(
                    effective_risk_off,
                    "auto",
                    primary.interval,
                    self._max_bars(max_bars),
                    now,
                )
            parent_by_time = {bar.t: bar for bar in other.bars}
            aligned_primary = [bar for bar in primary.bars if bar.t in parent_by_time]
            primary_times = {bar.t for bar in aligned_primary}
            aligned_other = [bar for bar in other.bars if bar.t in primary_times]
            if len(aligned_primary) < 2:
                raise StrategyError(
                    f"The primary series and the risk-off series ({effective_risk_off}) share fewer than two "
                    "timestamps; they cannot be aligned into one backtest.",
                    reason="no_data",
                )
            dropped_primary = len(primary.bars) - len(aligned_primary)
            dropped_other = len(other.bars) - len(aligned_other)
            if dropped_primary or dropped_other:
                notes.append(
                    f"Aligned primary and risk-off bars on common timestamps: dropped {dropped_primary} "
                    f"primary bar(s) and {dropped_other} risk-off bar(s) without a match."
                )
            bars = aligned_primary
            risk_off_bars = aligned_other
            risk_off_data = {
                "symbol": effective_risk_off,
                "source": other.source,
                "label": other.label,
                "delay": other.delay,
                "bars": len(other.bars),
                "aligned_bars": len(aligned_other),
                "first_bar": utc_iso(aligned_other[0].t),
                "last_bar": utc_iso(aligned_other[-1].t),
                "cache": "stale" if other.stale else ("hit" if other.cached else ("miss" if other.fetched_at else "none")),
                "stale": other.stale,
                "warnings": list(other.warnings),
            }
        else:
            if risk_off_symbol:
                raise StrategyError(
                    "risk_off_symbol was given, but the strategy has no 'risk_off' block "
                    "(add one to the YAML to hold a defensive asset).",
                    reason="invalid_arguments",
                )
            if risk_off_data_path:
                raise StrategyError(
                    "risk_off_data_path was given, but the strategy has no 'risk_off' block.",
                    reason="invalid_arguments",
                )

        return Prepared(
            resolved=resolved,
            symbol=(primary.symbol or (str(symbol).strip().upper() if symbol and str(symbol).strip() else "")),
            bars=bars,
            risk_off_bars=risk_off_bars,
            primary_data=primary,
            risk_off_data=risk_off_data,
            notes=notes,
            risk_off_symbol=effective_risk_off,
        )

    # ── result blocks ─────────────────────────────────────────────────────────

    def _strategy_block(self, prepared: Prepared) -> dict[str, Any]:
        strategy = prepared.strategy
        summary = strategy_summary(strategy)
        if prepared.risk_off_symbol is not None:
            summary["risk_off_symbol"] = prepared.risk_off_symbol
        return {
            "name": prepared.resolved.name,
            "source": prepared.resolved.source,
            "description": strategy.description,
            "yaml": prepared.resolved.yaml,
            "summary": summary,
        }

    def _data_block(self, prepared: Prepared) -> dict[str, Any]:
        loaded = prepared.primary_data
        bars = prepared.bars
        cache_label = (
            "stale"
            if loaded.stale
            else ("hit" if loaded.cached else ("miss" if loaded.fetched_at is not None else "none"))
        )
        return {
            "symbol": prepared.symbol,
            "source": loaded.source,
            "label": loaded.label,
            "delay": loaded.delay,
            "interval": loaded.interval,
            "bars": len(bars),
            "first_bar": utc_iso(bars[0].t),
            "last_bar": utc_iso(bars[-1].t),
            "fetched_at": utc_iso(loaded.fetched_at) if loaded.fetched_at is not None else None,
            "cache": cache_label,
            "stale": loaded.stale,
            "warnings": list(loaded.warnings),
        }

    # ── tools ─────────────────────────────────────────────────────────────────

    def backtest(
        self,
        *,
        symbol: str | None = None,
        strategy: str | None = None,
        yaml_text: str | None = None,
        data_path: str | None = None,
        risk_off_data_path: str | None = None,
        interval: str = "1d",
        asset_class: str = "auto",
        max_bars: Any = None,
        risk_off_symbol: str | None = None,
        fees_bps: Any = None,
        slippage_bps: Any = None,
        initial_cash: Any = None,
        risk_free_rate: Any = None,
        include_trades: bool = True,
        include_fills: bool = True,
        include_equity_curve: bool = False,
        max_rows: Any = 200,
    ) -> dict[str, Any]:
        now = float(self._clock())
        fees = self._resolved_number(fees_bps, "fees_bps")
        slippage = self._resolved_number(slippage_bps, "slippage_bps")
        cash = self._resolved_number(initial_cash, "initial_cash")
        rf = self._resolved_number(risk_free_rate, "risk_free_rate")
        limit = self._max_rows(max_rows)

        prepared = self._prepare(
            symbol=symbol,
            strategy=strategy,
            yaml_text=yaml_text,
            data_path=data_path,
            risk_off_data_path=risk_off_data_path,
            interval=interval,
            asset_class=asset_class,
            max_bars=max_bars,
            risk_off_symbol=risk_off_symbol,
            now=now,
        )
        engine = run_engine(
            prepared.bars,
            prepared.strategy,
            risk_off_bars=prepared.risk_off_bars,
            eval_start=0,
            fees_bps=fees,
            slippage_bps=slippage,
            initial_cash=cash,
        )
        metrics, equity_summary, warnings = summarize_engine(
            engine,
            fees_bps=fees,
            slippage_bps=slippage,
            initial_cash=cash,
            risk_free_rate=rf,
        )
        warmup = prepared.strategy.warmup_bars
        if len(prepared.bars) <= warmup:
            warnings.append(
                f"Only {len(prepared.bars)} bar(s) for a strategy whose indicators need {warmup} bars of "
                "warm-up: no signal could be generated. Load more bars (max_bars) or shorten the indicator periods."
            )
        all_trades = engine["trades"]
        all_fills = engine["fills"]
        trades_out = all_trades[:limit] if include_trades else []
        fills_out = all_fills[:limit] if include_fills else []
        result: dict[str, Any] = {
            "symbol": prepared.symbol,
            "generated_at": utc_iso(now),
            "strategy": self._strategy_block(prepared),
            "data": self._data_block(prepared),
            "risk_off_data": prepared.risk_off_data,
            "costs": {
                "fees_bps": fees,
                "slippage_bps": slippage,
                "initial_cash": cash,
                "total_fees": metrics["total_fees"],
                "total_slippage": metrics["total_slippage"],
                "total_costs": metrics["total_costs"],
            },
            "equity_summary": equity_summary,
            "metrics": metrics,
            "trades": trades_out,
            "trade_count": len(all_trades),
            "trades_truncated": include_trades and len(all_trades) > len(trades_out),
            "fills": fills_out,
            "fill_count": len(all_fills),
            "fills_truncated": include_fills and len(all_fills) > len(fills_out),
            "notes": list(prepared.notes),
            "warnings": warnings,
            "assumptions": list(ASSUMPTIONS),
        }
        if include_equity_curve:
            result["equity_curve"] = [
                {"date": utc_iso(stamp), "equity": value, "position": position}
                for stamp, value, position in zip(engine["dates"], engine["equity"], engine["positions"])
            ]
        return result

    def walk_forward(
        self,
        *,
        symbol: str | None = None,
        strategy: str | None = None,
        yaml_text: str | None = None,
        data_path: str | None = None,
        risk_off_data_path: str | None = None,
        interval: str = "1d",
        asset_class: str = "auto",
        max_bars: Any = None,
        risk_off_symbol: str | None = None,
        grid: Mapping[str, Sequence[float]] | None = None,
        train_bars: int = 252,
        test_bars: int = 63,
        step_bars: int | None = None,
        objective: str = "sharpe",
        fees_bps: Any = None,
        slippage_bps: Any = None,
        initial_cash: Any = None,
        risk_free_rate: Any = None,
        include_windows: bool = True,
    ) -> dict[str, Any]:
        now = float(self._clock())
        fees = self._resolved_number(fees_bps, "fees_bps")
        slippage = self._resolved_number(slippage_bps, "slippage_bps")
        cash = self._resolved_number(initial_cash, "initial_cash")
        rf = self._resolved_number(risk_free_rate, "risk_free_rate")

        prepared = self._prepare(
            symbol=symbol,
            strategy=strategy,
            yaml_text=yaml_text,
            data_path=data_path,
            risk_off_data_path=risk_off_data_path,
            interval=interval,
            asset_class=asset_class,
            max_bars=max_bars,
            risk_off_symbol=risk_off_symbol,
            now=now,
        )
        analysis = run_walk_forward(
            bars=prepared.bars,
            strategy_raw=prepared.strategy.raw,
            risk_off_bars=prepared.risk_off_bars,
            grid=grid if grid is not None else {},
            train_bars=train_bars,
            test_bars=test_bars,
            step_bars=step_bars,
            objective=objective,
            fees_bps=fees,
            slippage_bps=slippage,
            initial_cash=cash,
            risk_free_rate=rf,
            max_combinations=int(self._setting("max_grid_combinations")),
            max_windows=int(self._setting("max_walk_forward_windows")),
        )
        warnings = list(analysis.get("warnings") or [])
        windows = analysis.get("windows") or []
        if not include_windows:
            windows = [
                {key: value for key, value in record.items() if key not in ("test_trades",)}
                for record in windows
            ]
        walk_forward_block = {
            "objective": analysis["objective"],
            "train_bars": analysis["train_bars"],
            "test_bars": analysis["test_bars"],
            "step_bars": analysis["step_bars"],
            "grid": analysis["grid"],
            "grid_size": analysis["grid_size"],
            "windows_total": analysis["windows_total"],
            "windows_valid": analysis["windows_valid"],
            "windows": windows if include_windows else [],
            "oos_aggregate": analysis["oos_aggregate"],
        }
        return {
            "symbol": prepared.symbol,
            "generated_at": utc_iso(now),
            "strategy": self._strategy_block(prepared),
            "data": self._data_block(prepared),
            "risk_off_data": prepared.risk_off_data,
            "costs": {
                "fees_bps": fees,
                "slippage_bps": slippage,
                "initial_cash": cash,
            },
            "walk_forward": walk_forward_block,
            "notes": list(prepared.notes),
            "warnings": warnings,
            "assumptions": list(ASSUMPTIONS) + list(WALK_FORWARD_ASSUMPTIONS),
        }

    # ── saved strategies ──────────────────────────────────────────────────────

    def _clean_saved_name(self, name: Any, *, for_write: bool) -> str:
        clean = str(name or "").strip().lower()
        if not clean:
            raise StrategyError("name must not be empty.", reason="invalid_arguments")
        if for_write and not SAVED_NAME_RE.match(clean):
            raise StrategyError(
                "Strategy names must be 1-64 characters: lowercase letters, digits, '_' or '-', "
                "starting with a letter or digit.",
                reason="invalid_arguments",
            )
        return clean

    def save_strategy(
        self,
        name: str,
        yaml_text: str,
        *,
        description: str | None = None,
        overwrite: bool = True,
    ) -> dict[str, Any]:
        clean = self._clean_saved_name(name, for_write=True)
        if get_template(clean) is not None:
            raise StrategyError(
                f"'{clean}' is a built-in template name; save your strategy under another name.",
                reason="invalid_arguments",
            )
        if not isinstance(yaml_text, str) or not yaml_text.strip():
            raise StrategyError("yaml must not be empty.", reason="invalid_arguments")
        parsed = parse_strategy(text=yaml_text, name=clean)
        existing = self.store.get_strategy(clean)
        text_description = None
        if description is not None and str(description).strip():
            text_description = str(description).strip()[:400]
        final_description = text_description or parsed.description
        record = self.store.save_strategy(
            clean, yaml_text, final_description, overwrite=bool(overwrite)
        )
        return {
            "saved": True,
            "name": record["name"],
            "created": existing is None,
            "description": record["description"],
            "created_at": utc_iso(record["created_at"]),
            "updated_at": utc_iso(record["updated_at"]),
            "summary": strategy_summary(parsed),
            "yaml": yaml_text,
            "note": "Run it with strategy_backtest(strategy=name, symbol=...) or the CLI.",
        }

    def get_strategy(self, name: str) -> dict[str, Any]:
        clean = self._clean_saved_name(name, for_write=False)
        record = self.store.get_strategy(clean)
        if record is not None:
            parsed = parse_strategy(text=str(record["yaml"]), name=str(record["name"]))
            return {
                "found": True,
                "name": record["name"],
                "source": "saved",
                "saved": True,
                "description": record["description"],
                "created_at": utc_iso(record["created_at"]),
                "updated_at": utc_iso(record["updated_at"]),
                "yaml": record["yaml"],
                "summary": strategy_summary(parsed),
            }
        template = get_template(clean)
        if template is not None:
            parsed = parse_strategy(text=template["yaml"], name=template["name"])
            return {
                "found": True,
                "name": template["name"],
                "source": "template",
                "saved": False,
                "description": template["summary"],
                "created_at": None,
                "updated_at": None,
                "yaml": template["yaml"],
                "summary": strategy_summary(parsed),
            }
        saved_names: list[str] = []
        try:
            saved_names = [item["name"] for item in self.store.list_strategies()]
        except StrategyError:
            saved_names = []
        raise StrategyError(
            f"No strategy named '{clean}'."
            + (f" Saved strategies: {', '.join(saved_names)}." if saved_names else "")
            + f" Built-in templates: {', '.join(TEMPLATE_NAMES)}.",
            reason="not_found",
        )

    def delete_strategy(self, name: str) -> dict[str, Any]:
        clean = self._clean_saved_name(name, for_write=False)
        if get_template(clean) is not None:
            raise StrategyError(
                f"'{clean}' is a built-in template and cannot be deleted; saved strategies only.",
                reason="invalid_arguments",
            )
        deleted = self.store.delete_strategy(clean)
        if not deleted:
            raise StrategyError(f"No saved strategy named '{clean}'.", reason="not_found")
        return {"deleted": True, "name": clean}

    # ── CLI helper: read a YAML file through the host policy ──────────────────

    def read_text_file(self, path: str, *, max_chars: int = 20000) -> str:
        raw = str(path or "").strip()
        if not raw:
            raise StrategyError("file path must not be empty.", reason="invalid_arguments")
        resolved = Path(raw).expanduser()
        try:
            resolved = resolved.resolve()
        except OSError as exc:
            raise StrategyError(
                f"Could not resolve file path ({type(exc).__name__}).", reason="invalid_arguments"
            ) from exc
        policy = getattr(self.services, "policy", None)
        if policy is not None:
            try:
                refusal = policy.check_read(str(resolved))
            except Exception as exc:  # noqa: BLE001 - policy failure denies by default
                raise StrategyError(
                    f"Read denied by host policy ({type(exc).__name__}).", reason="read_denied"
                ) from exc
            if refusal:
                raise StrategyError(f"Read denied: {refusal}", reason="read_denied")
        if not resolved.is_file():
            raise StrategyError(f"File not found: {resolved.name}", reason="not_found")
        try:
            if resolved.stat().st_size > max_chars * 4:
                raise StrategyError(
                    f"File is too large to be a strategy YAML (max {max_chars} characters).",
                    reason="invalid_arguments",
                )
            text = resolved.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise StrategyError(f"Could not read file ({type(exc).__name__}).", reason="no_data") from exc
        if len(text) > max_chars:
            raise StrategyError(
                f"File is too large to be a strategy YAML (max {max_chars} characters).",
                reason="invalid_arguments",
            )
        return text

    def schema_document(self) -> dict[str, Any]:
        return schema_document()
