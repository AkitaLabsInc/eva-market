"""Model-facing parameter models and handlers for the market-alerts tools."""

from __future__ import annotations

import logging
from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .service import AlertsError, AlertsService, RULE_PARAM_FIELDS
from .store import StoreError

logger = logging.getLogger(__name__)


class WatchArgs(ToolParams):
    action: Literal["list", "add", "remove"] = Field(
        default="list",
        description=(
            "'list' watches, 'add' a symbol/FX pair (optional label), or 'remove' one by "
            "watch_id or symbol"
        ),
    )
    symbol: str | None = Field(
        default=None,
        description=(
            "Ticker ('AAPL'), crypto pair ('BTC-USD'; bare 'BTC' becomes BTC-USD) or FX pair "
            "('EUR/USD'; 'EURUSD' is accepted). Required for add; one way to identify a watch for remove"
        ),
    )
    asset_class: Literal["auto", "crypto", "fx", "equity"] = Field(
        default="auto",
        description="Force an asset class for add when auto-detection is ambiguous (default auto)",
    )
    label: str | None = Field(
        default=None, description="Optional display label for the watch (also updates it on an existing watch)"
    )
    watch_id: int | None = Field(default=None, description="Watch id for remove (alternative to symbol)")


class RuleArgs(ToolParams):
    action: Literal["list", "add", "update", "remove"] = Field(
        default="list", description="'list' rules, 'add' one, 'update' fields of one, or 'remove' one"
    )
    rule_id: int | None = Field(default=None, description="Rule id for update or remove")
    watch_id: int | None = Field(default=None, description="Watch id a new rule is bound to (or list filter)")
    symbol: str | None = Field(
        default=None,
        description="Watch symbol a new rule is bound to, e.g. BTC-USD, EUR/USD, AAPL (or list filter)",
    )
    type: Literal[
        "price_above",
        "price_below",
        "pct_change_above",
        "pct_change_below",
        "rsi_above",
        "rsi_below",
        "sma_cross",
        "volume_spike",
        "high_52w",
        "low_52w",
        "spread_above",
    ] | None = Field(
        default=None,
        description=(
            "Rule type (required for add; immutable afterwards): price_above/price_below need "
            "threshold; pct_change_above/below need threshold and use the day change; "
            "rsi_above/below need threshold (0-100), optional period (default 14) and interval "
            "(default 1d); sma_cross takes fast (50), slow (200), direction golden|death and "
            "interval; volume_spike takes multiplier (2.0) and avg_period (20) on daily bars; "
            "high_52w/low_52w take optional lookback_days (365); spread_above needs threshold "
            "(percent) and works on crypto bid/ask"
        ),
    )
    label: str | None = Field(default=None, description="Optional rule label shown in alert text")
    threshold: float | None = Field(
        default=None,
        description="Threshold: price for price_*, percent points for pct_change_*, RSI 0-100 for rsi_*, percent of mid for spread_above",
    )
    period: int | None = Field(default=None, description="RSI period (2-100, default 14)")
    interval: str | None = Field(
        default=None,
        description="Bar interval for rsi_*/sma_cross: 1m, 5m, 15m, 30m, 1h, 4h, 6h (crypto only), 1d, 1w, 1M (equity only); default 1d",
    )
    fast: int | None = Field(default=None, description="sma_cross fast SMA period (default 50)")
    slow: int | None = Field(default=None, description="sma_cross slow SMA period (default 200); must exceed fast")
    direction: Literal["golden", "death"] | None = Field(
        default=None, description="sma_cross direction: golden (fast crosses above slow) or death (below); default golden"
    )
    multiplier: float | None = Field(default=None, description="volume_spike: multiple of average daily volume (default 2.0)")
    avg_period: int | None = Field(default=None, description="volume_spike: number of prior daily bars averaged (default 20)")
    lookback_days: int | None = Field(default=None, description="high_52w/low_52w: reference window in days (180-400, default 365)")
    cooldown_minutes: int | None = Field(
        default=None,
        description="Minutes before a still-triggered rule alerts again (0-10080; 0 = never repeat; omit to use the plugin default)",
    )
    respect_quiet_hours: bool | None = Field(
        default=None, description="Whether quiet hours hold this rule's alerts (default true)"
    )
    enabled: bool | None = Field(default=None, description="add/update: enable or disable the rule (default true on add)")


class CheckArgs(ToolParams):
    symbol: str | None = Field(
        default=None,
        description="Optional: evaluate only the rules of this watch symbol (e.g. BTC-USD, EUR/USD, AAPL)",
    )


class HistoryArgs(ToolParams):
    limit: int = Field(default=20, description="Most recent alerts to return (1-200)")
    symbol: str | None = Field(default=None, description="Only alerts for this watch symbol")
    type: Literal["triggered", "still_triggered", "resolved"] | None = Field(
        default=None, description="Only alerts of this type"
    )
    since_hours: int | None = Field(default=None, description="Only alerts from the last N hours (1-8760)")


def _redact(services: Services, exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    redaction = getattr(services, "redaction", None)
    if redaction is not None:
        try:
            return str(redaction.redact(text))
        except Exception:
            return text
    return text


def _fail(services: Services, exc: BaseException, label: str) -> ToolError:
    if isinstance(exc, ValueError):
        return ToolError(_redact(services, exc), {"reason": "invalid_arguments"})
    if isinstance(exc, AlertsError):
        return ToolError(_redact(services, exc), {"reason": exc.reason})
    if isinstance(exc, StoreError):
        return ToolError(_redact(services, exc), {"reason": exc.reason})
    logger.error("%s failed (%s)", label, type(exc).__name__)
    return ToolError(f"{label} failed ({type(exc).__name__}).")


def _rule_param_values(args: RuleArgs) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for key in RULE_PARAM_FIELDS:
        if key in args.model_fields_set:
            value = getattr(args, key)
            if value is not None:
                values[key] = value
    return values


def handle_watch(services: Services, args: WatchArgs) -> object:
    try:
        service = AlertsService(services)
        if args.action == "list":
            watches = service.list_watches()
            return {"watches": watches, "count": len(watches)}
        if args.action == "add":
            if not args.symbol or not str(args.symbol).strip():
                return ToolError(
                    "alerts_watch add needs a symbol (ticker, crypto pair or FX pair).",
                    {"reason": "invalid_arguments"},
                )
            return service.add_watch(args.symbol, args.asset_class, args.label)
        if args.watch_id is None and not (args.symbol and str(args.symbol).strip()):
            return ToolError(
                "alerts_watch remove needs watch_id or symbol.", {"reason": "invalid_arguments"}
            )
        return service.remove_watch(watch_id=args.watch_id, symbol=args.symbol)
    except (ValueError, AlertsError, StoreError) as exc:
        return _fail(services, exc, "alerts_watch")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "alerts_watch")


def handle_rule(services: Services, args: RuleArgs) -> object:
    try:
        service = AlertsService(services)
        if args.action == "list":
            rules = service.list_rules(watch_id=args.watch_id, symbol=args.symbol)
            return {"rules": rules, "count": len(rules)}
        if args.action == "add":
            if args.type is None:
                return ToolError(
                    "alerts_rule add needs a type (price_above, price_below, pct_change_above, "
                    "pct_change_below, rsi_above, rsi_below, sma_cross, volume_spike, high_52w, "
                    "low_52w or spread_above).",
                    {"reason": "invalid_arguments"},
                )
            if args.watch_id is None and not (args.symbol and str(args.symbol).strip()):
                return ToolError(
                    "alerts_rule add needs the watch symbol or watch_id the rule is bound to.",
                    {"reason": "invalid_arguments"},
                )
            return service.add_rule(
                rule_type=args.type,
                params_raw=_rule_param_values(args),
                symbol=args.symbol,
                watch_id=args.watch_id,
                label=args.label,
                cooldown_minutes=(
                    args.cooldown_minutes if "cooldown_minutes" in args.model_fields_set else None
                ),
                respect_quiet_hours=(
                    True
                    if args.respect_quiet_hours is None
                    else bool(args.respect_quiet_hours)
                ),
                enabled=True if args.enabled is None else bool(args.enabled),
            )
        if args.action == "update":
            if args.rule_id is None:
                return ToolError("alerts_rule update needs rule_id.", {"reason": "invalid_arguments"})
            changes: dict[str, Any] = _rule_param_values(args)
            if "label" in args.model_fields_set:
                changes["label"] = args.label
            if "cooldown_minutes" in args.model_fields_set:
                changes["cooldown_minutes"] = args.cooldown_minutes
            if "respect_quiet_hours" in args.model_fields_set:
                changes["respect_quiet_hours"] = args.respect_quiet_hours
            if "enabled" in args.model_fields_set:
                changes["enabled"] = args.enabled
            if not changes:
                return ToolError(
                    "alerts_rule update needs at least one field to change.",
                    {"reason": "invalid_arguments"},
                )
            return service.update_rule(args.rule_id, changes)
        if args.rule_id is None:
            return ToolError("alerts_rule remove needs rule_id.", {"reason": "invalid_arguments"})
        return service.remove_rule(args.rule_id)
    except (ValueError, AlertsError, StoreError) as exc:
        return _fail(services, exc, "alerts_rule")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "alerts_rule")


def handle_check(services: Services, args: CheckArgs) -> object:
    try:
        return AlertsService(services).check(args.symbol)
    except (ValueError, AlertsError, StoreError) as exc:
        return _fail(services, exc, "alerts_check")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "alerts_check")


def handle_history(services: Services, args: HistoryArgs) -> object:
    try:
        return AlertsService(services).history(
            limit=args.limit,
            symbol=args.symbol,
            alert_type=args.type,
            since_hours=args.since_hours,
        )
    except (ValueError, AlertsError, StoreError) as exc:
        return _fail(services, exc, "alerts_history")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "alerts_history")
