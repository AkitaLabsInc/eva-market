"""Rule validation, indicator evaluation and dedupe/cooldown transitions for market-alerts.

Pure functions: nothing here touches SQLite or the network. ``service.py`` supplies a rule
row, a quote and any history bars, then persists the state updates this module returns.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import indicators
from .util import (
    CRYPTO_INTERVALS,
    EQUITY_INTERVALS,
    as_float,
    finite_number,
    fmt_num,
    iso_utc,
    normalize_interval,
    parse_iso_utc,
)

RULE_TYPES: tuple[str, ...] = (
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
)

RULE_PARAM_KEYS: dict[str, tuple[str, ...]] = {
    "price_above": ("threshold",),
    "price_below": ("threshold",),
    "pct_change_above": ("threshold",),
    "pct_change_below": ("threshold",),
    "rsi_above": ("threshold", "period", "interval"),
    "rsi_below": ("threshold", "period", "interval"),
    "sma_cross": ("fast", "slow", "direction", "interval"),
    "volume_spike": ("multiplier", "avg_period"),
    "high_52w": ("lookback_days",),
    "low_52w": ("lookback_days",),
    "spread_above": ("threshold",),
}

#: Rule types that read daily bars for the 52-week range (always daily).
_DAILY_ONLY = ("volume_spike", "high_52w", "low_52w")
#: Rule types that read the quote's day change.
_PCT_TYPES = ("pct_change_above", "pct_change_below")


def int_param(value: Any, name: str, low: int, high: int) -> int:
    number = finite_number(value, name)
    if number != int(number):
        raise ValueError(f"{name} must be a whole number")
    result = int(number)
    if not low <= result <= high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return result


def float_param(value: Any, name: str, low: float, high: float) -> float:
    number = finite_number(value, name)
    if not low <= number <= high:
        raise ValueError(f"{name} must be between {fmt_num(low)} and {fmt_num(high)}")
    return number


def normalize_rule_params(
    rule_type: str, raw: dict[str, Any], existing: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Validate and merge type-specific params; raises ValueError with a clear message.

    ``raw`` holds only the fields the caller supplied (None values are ignored). On update
    pass the stored params as ``existing`` so partial edits are checked against the merged
    result. Unknown fields for the type are rejected rather than silently dropped.
    """
    if rule_type not in RULE_TYPES:
        raise ValueError(f"rule type must be one of {', '.join(RULE_TYPES)}")
    allowed = set(RULE_PARAM_KEYS[rule_type])
    supplied: dict[str, Any] = {}
    for key, value in (raw or {}).items():
        if value is None:
            continue
        if key == "type":
            continue
        if key == "interval" and rule_type in _DAILY_ONLY:
            interval = normalize_interval(value)
            if interval != "1d":
                raise ValueError(f"{rule_type} uses daily bars only; interval {value!r} is not supported")
            continue
        if key not in allowed:
            raise ValueError(
                f"{key} does not apply to {rule_type} "
                f"(accepted: {', '.join(RULE_PARAM_KEYS[rule_type])})"
            )
        supplied[key] = value
    merged: dict[str, Any] = dict(existing or {})
    merged.update(supplied)

    if rule_type in ("price_above", "price_below"):
        if "threshold" not in merged:
            raise ValueError(f"{rule_type} needs a threshold (price)")
        return {"threshold": float_param(merged["threshold"], "threshold", 1e-12, 1e15)}

    if rule_type in ("pct_change_above", "pct_change_below"):
        if "threshold" not in merged:
            raise ValueError(f"{rule_type} needs a threshold (day change percent)")
        return {"threshold": float_param(merged["threshold"], "threshold", -99.99, 1e6)}

    if rule_type in ("rsi_above", "rsi_below"):
        if "threshold" not in merged:
            raise ValueError(f"{rule_type} needs a threshold (RSI 0-100)")
        threshold = float_param(merged["threshold"], "threshold", 0.0, 100.0)
        period = int_param(merged.get("period", 14), "period", 2, 100)
        interval = normalize_interval(merged.get("interval", "1d"))
        return {"threshold": threshold, "period": period, "interval": interval}

    if rule_type == "sma_cross":
        fast = int_param(merged.get("fast", 50), "fast", 2, 500)
        slow = int_param(merged.get("slow", 200), "slow", 3, 500)
        if fast >= slow:
            raise ValueError("fast must be smaller than slow (e.g. fast 50, slow 200)")
        direction = str(merged.get("direction", "golden")).strip().lower()
        if direction not in ("golden", "death"):
            raise ValueError("direction must be 'golden' (fast crosses above slow) or 'death'")
        interval = normalize_interval(merged.get("interval", "1d"))
        return {"fast": fast, "slow": slow, "direction": direction, "interval": interval}

    if rule_type == "volume_spike":
        multiplier = float_param(merged.get("multiplier", 2.0), "multiplier", 0.1, 1000.0)
        avg_period = int_param(merged.get("avg_period", 20), "avg_period", 2, 250)
        return {"multiplier": multiplier, "avg_period": avg_period}

    if rule_type in ("high_52w", "low_52w"):
        lookback_days = int_param(merged.get("lookback_days", 365), "lookback_days", 180, 400)
        return {"lookback_days": lookback_days}

    # spread_above
    if "threshold" not in merged:
        raise ValueError("spread_above needs a threshold (percent of mid price)")
    return {"threshold": float_param(merged["threshold"], "threshold", 1e-9, 100.0)}


def check_rule_for_asset(rule_type: str, params: dict[str, Any], asset_class: str) -> None:
    """Reject rule/asset combinations the data sources cannot honestly support."""
    if asset_class == "fx":
        if rule_type not in ("price_above", "price_below"):
            raise ValueError(
                "FX watches support price_above and price_below only: FX quotes are daily "
                "ECB reference rates with no intraday day change, volume, bid/ask or keyless history"
            )
        return
    interval = params.get("interval")
    if asset_class == "crypto":
        if interval is not None and interval not in CRYPTO_INTERVALS:
            raise ValueError(
                "crypto history supports intervals 1m, 5m, 15m, 30m, 1h, 4h, 6h, 1d, 1w "
                f"(got {interval!r})"
            )
        return
    # equity
    if rule_type == "spread_above":
        raise ValueError(
            "spread_above is available for crypto watches only: the supported equity quote "
            "providers do not publish bid/ask"
        )
    if interval is not None and interval not in EQUITY_INTERVALS:
        raise ValueError(
            "equity history supports intervals 1m, 5m, 15m, 30m, 1h, 4h, 1d, 1w, 1M "
            f"(got {interval!r})"
        )


def condition_text(rule_type: str, params: dict[str, Any]) -> str:
    """Short human description of what a rule checks."""
    threshold = params.get("threshold")
    if rule_type == "price_above":
        return f"price >= {fmt_num(threshold)}"
    if rule_type == "price_below":
        return f"price <= {fmt_num(threshold)}"
    if rule_type == "pct_change_above":
        return f"day change >= {fmt_num(threshold)}%"
    if rule_type == "pct_change_below":
        return f"day change <= {fmt_num(threshold)}%"
    if rule_type in ("rsi_above", "rsi_below"):
        op = ">=" if rule_type == "rsi_above" else "<="
        return (
            f"RSI({params.get('period', 14)}, {params.get('interval', '1d')}) "
            f"{op} {fmt_num(threshold)}"
        )
    if rule_type == "sma_cross":
        direction = params.get("direction", "golden")
        verb = "above" if direction == "golden" else "below"
        return (
            f"SMA({params.get('fast')}) crosses {verb} SMA({params.get('slow')}) on "
            f"{params.get('interval', '1d')} ({direction} cross)"
        )
    if rule_type == "volume_spike":
        return (
            f"volume >= {fmt_num(params.get('multiplier', 2.0))}x "
            f"{params.get('avg_period', 20)}-day average"
        )
    if rule_type in ("high_52w", "low_52w"):
        label = "52-week high" if rule_type == "high_52w" else "52-week low"
        op = ">=" if rule_type == "high_52w" else "<="
        return f"price {op} {label} ({params.get('lookback_days', 365)}d window)"
    if rule_type == "spread_above":
        return f"bid-ask spread >= {fmt_num(threshold)}%"
    return rule_type


# ── evaluation ─────────────────────────────────────────────────────────────────


@dataclass
class Evaluation:
    triggered: bool | None
    value: float | None
    condition: str
    note: str
    event_key: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


def _quote_tag(quote: dict[str, Any]) -> str:
    parts = [str(quote.get("provider") or "unknown"), str(quote.get("delay") or "eod")]
    if quote.get("source") == "cache":
        parts.append("cached")
    if quote.get("stale"):
        parts.append("stale")
    parts.append(f"as of {quote.get('as_of') or 'unknown'}")
    return ", ".join(parts)


def _history_tag(entry: dict[str, Any] | None, bars: list[dict[str, Any]]) -> str:
    entry = entry or {}
    parts = [str(entry.get("provider") or "unknown"), str(entry.get("delay") or "eod")]
    if bars:
        parts.append(f"latest bar {bars[-1].get('t')}")
    return ", ".join(parts)


def _history_bars(history: dict[str, Any] | None, interval: str) -> tuple[list[dict[str, Any]], str]:
    """Return ``(bars, error_reason)`` for one interval."""
    entry = (history or {}).get(interval)
    if entry is None:
        return [], f"no {interval} history was fetched"
    if entry.get("error"):
        return [], f"{interval} history unavailable: {entry['error']}"
    bars = entry.get("bars")
    if not isinstance(bars, list) or not bars:
        return [], f"no {interval} bars returned"
    return bars, ""


def evaluate_rule(
    rule: dict[str, Any],
    quote: dict[str, Any] | None,
    history: dict[str, Any] | None,
    *,
    now_ts: float,
) -> Evaluation:
    """Evaluate one rule against a quote and the history bars fetched for it.

    ``triggered=None`` means the rule could not be evaluated (missing quote field,
    unsupported asset or insufficient history); callers leave the stored state untouched.
    """
    rule_type = rule["rule_type"]
    params = rule.get("params") or {}
    condition = condition_text(rule_type, params)
    if quote is None:
        return Evaluation(None, None, condition, "no quote available")
    price = as_float(quote.get("price"))
    if price is None:
        return Evaluation(None, None, condition, "quote has no usable price")
    qtag = _quote_tag(quote)

    if rule_type in ("price_above", "price_below"):
        threshold = float(params["threshold"])
        triggered = price >= threshold if rule_type == "price_above" else price <= threshold
        return Evaluation(
            triggered,
            price,
            condition,
            f"price {fmt_num(price)} ({qtag})",
            details={"price": price, "threshold": threshold},
        )

    if rule_type in _PCT_TYPES:
        pct = as_float(quote.get("pct_change"))
        if pct is None:
            return Evaluation(
                None,
                None,
                condition,
                "provider quote carries no day change (pct_change)",
            )
        threshold = float(params["threshold"])
        triggered = pct >= threshold if rule_type == "pct_change_above" else pct <= threshold
        source = quote.get("pct_change_source")
        source_text = f", {source}" if source else ""
        return Evaluation(
            triggered,
            round(pct, 4),
            condition,
            f"day change {pct:+.2f}%{source_text} (price {fmt_num(price)}, {qtag})",
            details={"pct_change": pct, "threshold": threshold},
        )

    if rule_type in ("rsi_above", "rsi_below"):
        interval = params.get("interval", "1d")
        period = int(params.get("period", 14))
        bars, error = _history_bars(history, interval)
        if error:
            return Evaluation(None, None, condition, error)
        closes, kept = indicators.closes_of(bars)
        value = indicators.rsi(closes, period)
        if value is None:
            return Evaluation(
                None,
                None,
                condition,
                f"RSI({period}) needs at least {period + 1} closes, got {len(closes)} "
                f"({_history_tag((history or {}).get(interval), kept)})",
            )
        threshold = float(params["threshold"])
        triggered = value >= threshold if rule_type == "rsi_above" else value <= threshold
        shown = round(value, 2)
        return Evaluation(
            triggered,
            shown,
            condition,
            f"RSI({period}, {interval}) {value:.2f} (price {fmt_num(price)}, "
            f"{_history_tag((history or {}).get(interval), kept)})",
            details={"rsi": value, "period": period, "interval": interval, "closes": len(closes)},
        )

    if rule_type == "sma_cross":
        interval = params.get("interval", "1d")
        fast = int(params.get("fast", 50))
        slow = int(params.get("slow", 200))
        wanted = params.get("direction", "golden")
        bars, error = _history_bars(history, interval)
        if error:
            return Evaluation(None, None, condition, error)
        closes, kept = indicators.closes_of(bars)
        cross = indicators.sma_cross(closes, fast, slow)
        htag = _history_tag((history or {}).get(interval), kept)
        if cross is None:
            return Evaluation(
                None,
                None,
                condition,
                f"SMA({fast}/{slow}) needs at least {slow + 1} closes, got {len(closes)} ({htag})",
            )
        triggered = cross["direction"] == wanted
        bar_t = kept[-1].get("t") if kept else None
        values = (
            f"SMA({fast}) {fmt_num(cross['fast'])} vs SMA({slow}) {fmt_num(cross['slow'])} "
            f"(previous {fmt_num(cross['prev_fast'])} vs {fmt_num(cross['prev_slow'])})"
        )
        if triggered:
            verb = "crossed above" if wanted == "golden" else "crossed below"
            note = f"SMA({fast}) {verb} SMA({slow}) on bar {bar_t}: {values} ({htag})"
            event_key = str(bar_t) if bar_t is not None else None
        else:
            note = f"no {wanted} cross on latest bar {bar_t}: {values} ({htag})"
            event_key = None
        return Evaluation(
            triggered,
            round(cross["fast"], 8),
            condition,
            note,
            event_key=event_key,
            details={
                "fast": cross["fast"],
                "slow": cross["slow"],
                "prev_fast": cross["prev_fast"],
                "prev_slow": cross["prev_slow"],
                "bar_t": bar_t,
            },
        )

    if rule_type == "volume_spike":
        avg_period = int(params.get("avg_period", 20))
        multiplier = float(params.get("multiplier", 2.0))
        bars, error = _history_bars(history, "1d")
        htag = _history_tag((history or {}).get("1d"), bars)
        if error:
            return Evaluation(None, None, condition, error)
        spike = indicators.volume_spike_ratio(bars, avg_period)
        if spike is None:
            return Evaluation(
                None,
                None,
                condition,
                f"volume comparison needs {avg_period + 1} daily bars with volume; "
                f"got {len(bars)} ({htag})",
            )
        ratio = spike["ratio"]
        triggered = ratio >= multiplier
        return Evaluation(
            triggered,
            round(ratio, 4),
            condition,
            f"volume {fmt_num(spike['latest_volume'], 2)} vs {avg_period}-day average "
            f"{fmt_num(spike['avg_volume'], 2)} = {ratio:.2f}x on bar {spike['bar_t']} ({htag})",
            details={
                "ratio": ratio,
                "latest_volume": spike["latest_volume"],
                "avg_volume": spike["avg_volume"],
                "multiplier": multiplier,
            },
        )

    if rule_type in ("high_52w", "low_52w"):
        is_high = rule_type == "high_52w"
        field_name = "week52_high" if is_high else "week52_low"
        label = "52-week high" if is_high else "52-week low"
        reference = as_float(quote.get(field_name))
        if reference is not None:
            triggered = price >= reference if is_high else price <= reference
            return Evaluation(
                triggered,
                price,
                condition,
                f"price {fmt_num(price)} vs {label} {fmt_num(reference)} from the provider's "
                f"52-week range ({qtag})",
                details={"price": price, "reference": reference, "reference_source": "quote"},
            )
        lookback = int(params.get("lookback_days", 365))
        bars, error = _history_bars(history, "1d")
        htag = _history_tag((history or {}).get("1d"), bars)
        if error:
            return Evaluation(None, None, condition, error)
        window = indicators.range_52w(bars, now_ts, lookback)
        if window is None:
            return Evaluation(
                None,
                None,
                condition,
                f"52-week range needs daily history covering about {lookback} days; "
                f"not enough bars ({htag})",
            )
        minimum_coverage = lookback - 45
        if window["window_days"] < minimum_coverage:
            return Evaluation(
                None,
                None,
                condition,
                f"52-week range needs about {lookback} days of daily history; only "
                f"{window['window_days']:.0f} days available ({htag})",
            )
        reference = window["high"] if is_high else window["low"]
        triggered = price >= reference if is_high else price <= reference
        return Evaluation(
            triggered,
            price,
            condition,
            f"price {fmt_num(price)} vs {label} {fmt_num(reference)} from "
            f"{window['bars_used']} daily bars covering {window['window_days']:.0f} days ({htag})",
            details={
                "price": price,
                "reference": reference,
                "reference_source": "history",
                "window_days": window["window_days"],
                "bars_used": window["bars_used"],
            },
        )

    if rule_type == "spread_above":
        bid = as_float(quote.get("bid"))
        ask = as_float(quote.get("ask"))
        if bid is None or ask is None:
            return Evaluation(None, None, condition, "quote has no bid/ask")
        if bid <= 0 or ask <= 0 or ask < bid:
            return Evaluation(None, None, condition, "quote bid/ask is invalid")
        mid = (bid + ask) / 2.0
        spread_pct = (ask - bid) / mid * 100.0
        threshold = float(params["threshold"])
        triggered = spread_pct >= threshold
        return Evaluation(
            triggered,
            round(spread_pct, 4),
            condition,
            f"bid {fmt_num(bid)} ask {fmt_num(ask)}, spread {spread_pct:.3f}% ({qtag})",
            details={"bid": bid, "ask": ask, "spread_pct": spread_pct, "threshold": threshold},
        )

    return Evaluation(None, None, condition, f"unknown rule type {rule_type!r}")


# ── dedupe / cooldown / quiet-hours transitions ────────────────────────────────


def effective_cooldown(rule: dict[str, Any], cfg: dict[str, Any]) -> int:
    raw = rule.get("cooldown_minutes")
    if raw is None:
        return int(cfg.get("default_cooldown_minutes", 60))
    return int(raw)


def make_alert(
    rule: dict[str, Any],
    evaluation: Evaluation,
    alert_type: str,
    at_iso: str,
    *,
    deferred: bool = False,
) -> dict[str, Any]:
    symbol = str(rule.get("symbol") or "")
    label = str(rule.get("label") or rule.get("watch_label") or "")
    title = f"{label} ({symbol})" if label and label != symbol else symbol
    if alert_type == "triggered":
        tail = "condition met"
    elif alert_type == "still_triggered":
        tail = "condition still met"
    else:
        tail = "condition no longer met"
    message = f"{title} — {evaluation.note} — {tail}: {evaluation.condition}"
    if deferred:
        message += " (held during quiet hours)"
    return {
        "type": alert_type,
        "rule_id": rule.get("id"),
        "watch_id": rule.get("watch_id"),
        "symbol": symbol,
        "label": label,
        "rule_type": rule.get("rule_type"),
        "condition": evaluation.condition,
        "value": evaluation.value,
        "note": evaluation.note,
        "message": message,
        "at": at_iso,
        "deferred": bool(deferred),
    }


def transition(
    rule: dict[str, Any],
    evaluation: Evaluation,
    *,
    cfg: dict[str, Any],
    now_ts: float,
    quiet: dict[str, Any],
) -> dict[str, Any]:
    """Decide what one evaluation means for a rule's state and whether to alert.

    Returns ``{"alert", "suppressed", "suppressed_detail", "updates"}`` where ``updates``
    are the rule columns to persist. Suppressed reasons: ``cooldown``, ``quiet_hours``,
    ``dedupe_event``, ``pending_resolved``.
    """
    now_iso = iso_utc(now_ts)
    prev_state = bool(rule.get("state"))
    pending = bool(rule.get("pending_alert"))
    respect = bool(rule.get("respect_quiet_hours", True))
    hold = bool(quiet.get("active")) and respect
    cooldown = effective_cooldown(rule, cfg)
    event_rule = rule.get("rule_type") == "sma_cross"

    updates: dict[str, Any] = {
        "last_checked_at": now_iso,
        "last_note": evaluation.note,
        "state": 1 if prev_state else 0,
        "pending_alert": 1 if pending else 0,
        "pending_since": rule.get("pending_since"),
        "last_event_key": rule.get("last_event_key"),
        "last_value": rule.get("last_value"),
        "last_alert_type": rule.get("last_alert_type"),
        "last_alert_at": rule.get("last_alert_at"),
        "last_triggered_at": rule.get("last_triggered_at"),
    }

    if evaluation.triggered is None:
        return {"alert": None, "suppressed": None, "suppressed_detail": None, "updates": updates}

    triggered = bool(evaluation.triggered)
    updates["last_value"] = evaluation.value

    # 1) Deliver a trigger that was held during quiet hours before handling new events.
    if pending and prev_state:
        if triggered:
            if hold:
                return {
                    "alert": None,
                    "suppressed": "quiet_hours",
                    "suppressed_detail": "trigger pending until quiet hours end",
                    "updates": updates,
                }
            alert = make_alert(rule, evaluation, "triggered", now_iso, deferred=True)
            updates.update(
                state=1,
                pending_alert=0,
                pending_since=None,
                last_event_key=evaluation.event_key or updates["last_event_key"],
                last_alert_type="triggered",
                last_alert_at=now_ts,
                last_triggered_at=updates["last_triggered_at"] or now_ts,
            )
            return {"alert": alert, "suppressed": None, "suppressed_detail": None, "updates": updates}
        updates.update(state=0, pending_alert=0, pending_since=None, last_event_key=None)
        return {
            "alert": None,
            "suppressed": "pending_resolved",
            "suppressed_detail": "condition resolved during quiet hours before the held trigger was delivered",
            "updates": updates,
        }

    # 2) Event rules (sma_cross): alert once per crossing bar; no "resolved" notice.
    if event_rule:
        if triggered:
            key = evaluation.event_key
            if key is not None and key == rule.get("last_event_key"):
                updates.update(state=1)
                return {
                    "alert": None,
                    "suppressed": "dedupe_event",
                    "suppressed_detail": f"cross on bar {key} was already alerted",
                    "updates": updates,
                }
            if hold:
                updates.update(
                    state=1,
                    pending_alert=1,
                    pending_since=now_ts,
                    last_event_key=key,
                    last_triggered_at=updates["last_triggered_at"] or now_ts,
                )
                return {
                    "alert": None,
                    "suppressed": "quiet_hours",
                    "suppressed_detail": "cross held until quiet hours end",
                    "updates": updates,
                }
            alert = make_alert(rule, evaluation, "triggered", now_iso)
            updates.update(
                state=1,
                pending_alert=0,
                pending_since=None,
                last_event_key=key,
                last_alert_type="triggered",
                last_alert_at=now_ts,
                last_triggered_at=now_ts,
            )
            return {"alert": alert, "suppressed": None, "suppressed_detail": None, "updates": updates}
        updates.update(state=0, pending_alert=0, pending_since=None, last_event_key=None)
        return {"alert": None, "suppressed": None, "suppressed_detail": None, "updates": updates}

    # 3) Continuous rules: triggered / still_triggered / resolved.
    if triggered and not prev_state:
        if hold:
            updates.update(
                state=1, pending_alert=1, pending_since=now_ts,
                last_triggered_at=updates["last_triggered_at"] or now_ts,
            )
            return {
                "alert": None,
                "suppressed": "quiet_hours",
                "suppressed_detail": "trigger held until quiet hours end",
                "updates": updates,
            }
        alert = make_alert(rule, evaluation, "triggered", now_iso)
        updates.update(
            state=1,
            pending_alert=0,
            pending_since=None,
            last_alert_type="triggered",
            last_alert_at=now_ts,
            last_triggered_at=now_ts,
        )
        return {"alert": alert, "suppressed": None, "suppressed_detail": None, "updates": updates}

    if triggered and prev_state:
        last_alert_at = rule.get("last_alert_at")
        if cooldown <= 0:
            updates.update(state=1)
            return {
                "alert": None,
                "suppressed": "cooldown",
                "suppressed_detail": "still triggered; repeats are disabled (cooldown_minutes=0)",
                "updates": updates,
            }
        if last_alert_at is None or (now_ts - float(last_alert_at)) >= cooldown * 60.0:
            if hold:
                updates.update(state=1)
                return {
                    "alert": None,
                    "suppressed": "quiet_hours",
                    "suppressed_detail": "repeat reminder held until quiet hours end",
                    "updates": updates,
                }
            alert = make_alert(rule, evaluation, "still_triggered", now_iso)
            updates.update(state=1, last_alert_type="still_triggered", last_alert_at=now_ts)
            return {"alert": alert, "suppressed": None, "suppressed_detail": None, "updates": updates}
        next_at = iso_utc(float(last_alert_at) + cooldown * 60.0)
        updates.update(state=1)
        return {
            "alert": None,
            "suppressed": "cooldown",
            "suppressed_detail": f"next reminder after {next_at}",
            "updates": updates,
        }

    if not triggered and prev_state:
        updates.update(state=0, pending_alert=0, pending_since=None, last_event_key=None)
        if hold:
            return {
                "alert": None,
                "suppressed": "quiet_hours",
                "suppressed_detail": "resolution notice suppressed during quiet hours",
                "updates": updates,
            }
        alert = make_alert(rule, evaluation, "resolved", now_iso)
        updates.update(last_alert_type="resolved", last_alert_at=now_ts)
        return {"alert": alert, "suppressed": None, "suppressed_detail": None, "updates": updates}

    updates.update(state=0)
    return {"alert": None, "suppressed": None, "suppressed_detail": None, "updates": updates}


# ── alert text ─────────────────────────────────────────────────────────────────

ALERT_LABELS = {
    "triggered": "TRIGGERED",
    "still_triggered": "STILL TRIGGERED",
    "resolved": "RESOLVED",
}
MAX_TEXT_ALERTS = 50


def render_alert_text(alerts: list[dict[str, Any]]) -> str:
    """Ready-to-send alert text: header plus one line per alert; empty when no alerts."""
    if not alerts:
        return ""
    counts = {
        kind: sum(1 for alert in alerts if alert.get("type") == kind)
        for kind in ("triggered", "still_triggered", "resolved")
    }
    parts = [f"{counts['triggered']} triggered", f"{counts['resolved']} resolved"]
    if counts["still_triggered"]:
        parts.append(f"{counts['still_triggered']} still triggered")
    lines = [f"Market alerts: {len(alerts)} alert(s) ({', '.join(parts)})"]
    for alert in alerts[:MAX_TEXT_ALERTS]:
        tag = ALERT_LABELS.get(str(alert.get("type")), str(alert.get("type")).upper())
        if alert.get("deferred"):
            tag += " — held during quiet hours"
        lines.append(f"- [{tag}] {alert.get('message', '')}")
    if len(alerts) > MAX_TEXT_ALERTS:
        lines.append(f"...and {len(alerts) - MAX_TEXT_ALERTS} more.")
    return "\n".join(lines)
