"""Backtest engine for Strategy Lab: closed-bar signals, next-open execution.

Execution model (the no-look-ahead contract):

1. Indicators are streaming state machines; bar ``t`` is fed to them only after it
   has closed. They cannot see bar ``t+1``.
2. Rules are evaluated at the close of bar ``t`` using only values through ``t``.
   A rule that fires schedules an order for the **open of bar t+1**.
3. At the open of bar ``t+1`` the pending order fills at that open with slippage
   and fees applied; the equity curve is then marked to market at each bar's close.
4. Warm-up bars (``bars[:eval_start]``) feed the indicators but are never traded
   or scored: every run starts flat at ``eval_start``.

Only long/flat is modelled (all-in, fractional units, no leverage, no shorting).
An optional second series (the strategy's ``risk_off`` asset) can be held instead
of cash while the primary asset's exit conditions are active.
"""

from __future__ import annotations

from typing import Any, Sequence

from .errors import StrategyError
from .indicators import create_indicator
from .models import Bar, SOURCE_FIELDS, utc_iso
from .rules import PRICE_FIELDS, evaluate_rule
from .schema import Strategy

BPS = 10000.0

FLAT = "flat"
PRIMARY = "primary"
RISK_OFF = "risk_off"


def run_engine(
    bars: Sequence[Bar],
    strategy: Strategy,
    *,
    risk_off_bars: Sequence[Bar] | None = None,
    eval_start: int = 0,
    fees_bps: float = 0.0,
    slippage_bps: float = 0.0,
    initial_cash: float = 10_000.0,
) -> dict[str, Any]:
    """Simulate ``strategy`` over ``bars`` from ``eval_start`` onward.

    ``risk_off_bars`` must be aligned index-for-index with ``bars`` (same timestamps)
    and is required when the strategy declares a ``risk_off`` block.
    """
    count = len(bars)
    if count < 2:
        raise StrategyError("At least two bars are required to run a backtest.", reason="no_data")
    if risk_off_bars is not None and len(risk_off_bars) != count:
        raise ValueError("risk_off_bars must be aligned with bars")
    if strategy.risk_off is not None and risk_off_bars is None:
        raise StrategyError(
            "The strategy holds a risk-off asset, but no risk-off price series was supplied.",
            reason="no_data",
        )
    if eval_start < 0 or eval_start > count - 2:
        raise StrategyError(
            "Not enough bars to evaluate: at least two bars are required after indicator warm-up.",
            reason="no_data",
        )
    if initial_cash <= 0:
        raise StrategyError("initial_cash must be positive.", reason="invalid_arguments")

    primary_indicators = {
        spec.id: create_indicator(spec)
        for spec in strategy.indicators.values()
        if spec.on == "primary"
    }
    risk_off_indicators = {
        spec.id: create_indicator(spec)
        for spec in strategy.indicators.values()
        if spec.on == "risk_off"
    }

    values: dict[str, float | None] = {name: None for name in PRICE_FIELDS}
    for spec in strategy.indicators.values():
        values[spec.id] = None
    prev_values: dict[str, float | None] = dict(values)
    # Price fields of the risk-off bar: inside risk_off.entry/exit rules, `open`, `high`,
    # `low`, `close` and `volume` refer to the risk-off asset, not the primary asset.
    risk_off_prices: dict[str, float | None] = {name: None for name in PRICE_FIELDS}
    risk_off_prev_prices: dict[str, float | None] = dict(risk_off_prices)

    def advance(index: int) -> None:
        """Move all indicators forward by one closed bar (never a future bar)."""
        nonlocal prev_values, risk_off_prev_prices
        prev_values = dict(values)
        risk_off_prev_prices = dict(risk_off_prices)
        bar = bars[index]
        for name in SOURCE_FIELDS:
            values[name] = float(bar.field(name))
        for ind_id, indicator in primary_indicators.items():
            values[ind_id] = indicator.update(bar)
        if risk_off_bars is not None:
            other = risk_off_bars[index]
            for name in SOURCE_FIELDS:
                risk_off_prices[name] = float(other.field(name))
            for ind_id, indicator in risk_off_indicators.items():
                values[ind_id] = indicator.update(other)

    def risk_off_view() -> tuple[dict[str, float | None], dict[str, float | None]]:
        """Current/previous values with price fields taken from the risk-off bar."""
        current = dict(values)
        current.update(risk_off_prices)
        previous = dict(prev_values)
        previous.update(risk_off_prev_prices)
        return current, previous

    for index in range(eval_start):
        advance(index)

    fee_rate = max(0.0, float(fees_bps)) / BPS
    slip_rate = max(0.0, float(slippage_bps)) / BPS
    strategy_risk = strategy.risk

    cash = float(initial_cash)
    units = 0.0
    asset: str | None = None
    entry_index = -1
    entry_price = 0.0
    entry_cost = 0.0
    entry_fee = 0.0
    entry_slippage = 0.0
    entry_reason: str | None = None
    peak_close = 0.0
    pending: dict[str, Any] | None = None

    fills: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    equity: list[float] = []
    dates: list[int] = []
    positions: list[str] = []
    notional_traded = 0.0
    unexecuted_signal: dict[str, Any] | None = None

    for index in range(eval_start, count):
        bar = bars[index]
        other_bar = risk_off_bars[index] if risk_off_bars is not None else None
        stamp = int(bar.t)

        # 1) Execute the order scheduled at the previous bar's close, at this open.
        if pending is not None:
            target = pending["target"]
            reason = pending["reason"]
            current = asset or FLAT
            if target != current:
                if asset is not None:
                    held_bar = bar if asset == PRIMARY else other_bar
                    assert held_bar is not None
                    raw_open = float(held_bar.open)
                    fill_price = raw_open * (1.0 - slip_rate)
                    notional = units * fill_price
                    fee = notional * fee_rate
                    slippage_cost = units * (raw_open - fill_price)
                    proceeds = notional - fee
                    cash += proceeds
                    notional_traded += notional
                    pnl = proceeds - entry_cost
                    exit_date = utc_iso(held_bar.t) if asset == RISK_OFF else utc_iso(stamp)
                    entry_date = utc_iso(bars[entry_index].t)
                    trades.append(
                        {
                            "asset": asset,
                            "entry_date": entry_date,
                            "exit_date": exit_date,
                            "entry_index": entry_index,
                            "exit_index": index,
                            "entry_price": entry_price,
                            "exit_price": fill_price,
                            "units": units,
                            "entry_cost": entry_cost,
                            "proceeds": proceeds,
                            "pnl": pnl,
                            "return": pnl / entry_cost if entry_cost > 0 else None,
                            "return_percent": (pnl / entry_cost * 100.0) if entry_cost > 0 else None,
                            "bars_held": index - entry_index,
                            "entry_reason": entry_reason,
                            "exit_reason": reason,
                            "fees": entry_fee + fee,
                            "slippage_cost": entry_slippage + slippage_cost,
                        }
                    )
                    fills.append(
                        {
                            "index": index,
                            "date": utc_iso(stamp),
                            "asset": asset,
                            "side": "sell",
                            "open": raw_open,
                            "price": fill_price,
                            "units": units,
                            "notional": notional,
                            "fee": fee,
                            "slippage_cost": slippage_cost,
                            "cash_after": cash,
                            "reason": reason,
                        }
                    )
                    asset = None
                    units = 0.0
                    entry_index = -1
                    entry_price = 0.0
                    entry_cost = 0.0
                    entry_fee = 0.0
                    entry_slippage = 0.0
                    entry_reason = None
                    peak_close = 0.0

                if target != FLAT:
                    target_bar = bar if target == PRIMARY else other_bar
                    assert target_bar is not None
                    raw_open = float(target_bar.open)
                    if raw_open <= 0:
                        raise StrategyError(
                            f"Non-positive open price at {utc_iso(target_bar.t)}; cannot fill an order.",
                            reason="no_data",
                        )
                    fill_price = raw_open * (1.0 + slip_rate)
                    new_units = cash / (fill_price * (1.0 + fee_rate))
                    notional = new_units * fill_price
                    fee = notional * fee_rate
                    slippage_cost = new_units * (fill_price - raw_open)
                    cash = cash - notional - fee
                    if cash < 1e-9:
                        cash = 0.0
                    notional_traded += notional
                    fills.append(
                        {
                            "index": index,
                            "date": utc_iso(target_bar.t) if target == RISK_OFF else utc_iso(stamp),
                            "asset": target,
                            "side": "buy",
                            "open": raw_open,
                            "price": fill_price,
                            "units": new_units,
                            "notional": notional,
                            "fee": fee,
                            "slippage_cost": slippage_cost,
                            "cash_after": cash,
                            "reason": reason,
                        }
                    )
                    asset = target
                    units = new_units
                    entry_index = index
                    entry_price = fill_price
                    entry_cost = notional + fee
                    entry_fee = fee
                    entry_slippage = slippage_cost
                    entry_reason = reason
                    peak_close = float(target_bar.close)
            pending = None

        # 2) The bar is now closed: advance indicators and evaluate the rules.
        advance(index)
        if strategy.risk_off is not None:
            risk_off_values, risk_off_prev = risk_off_view()
        else:  # pragma: no cover - only read when a risk_off block exists
            risk_off_values, risk_off_prev = values, prev_values

        entry_signal = evaluate_rule(strategy.entry, values, prev_values) is True
        decision_target: str | None = None
        decision_reason: str | None = None

        if asset == PRIMARY:
            exit_signal = False
            exit_reason: str | None = None
            if strategy.exit is not None and evaluate_rule(strategy.exit, values, prev_values) is True:
                exit_signal = True
                exit_reason = "exit"
            if (
                strategy_risk.stop_loss_pct is not None
                and bar.close <= entry_price * (1.0 - strategy_risk.stop_loss_pct)
            ):
                exit_signal = True
                exit_reason = "stop_loss"
            elif (
                strategy_risk.trailing_stop_pct is not None
                and bar.close <= peak_close * (1.0 - strategy_risk.trailing_stop_pct)
            ):
                exit_signal = True
                exit_reason = "trailing_stop"
            elif (
                strategy_risk.take_profit_pct is not None
                and bar.close >= entry_price * (1.0 + strategy_risk.take_profit_pct)
            ):
                exit_signal = True
                exit_reason = "take_profit"
            if bar.close > peak_close:
                peak_close = float(bar.close)
            if exit_signal:
                if strategy.risk_off is not None and evaluate_rule(
                    strategy.risk_off.entry, risk_off_values, risk_off_prev
                ) is True:
                    decision_target, decision_reason = RISK_OFF, "rotate_to_risk_off"
                else:
                    decision_target, decision_reason = FLAT, exit_reason
        elif asset == RISK_OFF:
            if entry_signal:
                decision_target, decision_reason = PRIMARY, "rotate_to_primary"
            elif strategy.risk_off is not None and strategy.risk_off.exit is not None and evaluate_rule(
                strategy.risk_off.exit, risk_off_values, risk_off_prev
            ) is True:
                decision_target, decision_reason = FLAT, "risk_off_exit"
        else:  # flat
            if entry_signal:
                decision_target, decision_reason = PRIMARY, "entry"
            elif strategy.risk_off is not None and evaluate_rule(
                strategy.risk_off.entry, risk_off_values, risk_off_prev
            ) is True:
                decision_target, decision_reason = RISK_OFF, "risk_off_entry"

        if decision_target is not None and decision_target != (asset or FLAT):
            signal = {"target": decision_target, "reason": decision_reason, "signal_date": utc_iso(stamp)}
            if index + 1 < count:
                pending = signal
            else:
                unexecuted_signal = {
                    **signal,
                    "note": "signal on the last closed bar: there is no next bar open to fill it",
                }

        # 3) Mark to market at this bar's close.
        if asset == PRIMARY:
            position_value = units * float(bar.close)
        elif asset == RISK_OFF and other_bar is not None:
            position_value = units * float(other_bar.close)
        else:
            position_value = 0.0
        equity.append(cash + position_value)
        dates.append(stamp)
        positions.append(asset or FLAT)

    open_position: dict[str, Any] | None = None
    if asset is not None and units > 0:
        mark_bar = bars[-1] if asset == PRIMARY else risk_off_bars[-1]  # type: ignore[index]
        mark_price = float(mark_bar.close)
        market_value = units * mark_price
        unrealized = market_value - entry_cost
        open_position = {
            "asset": asset,
            "entry_date": utc_iso(bars[entry_index].t),
            "entry_index": entry_index,
            "entry_price": entry_price,
            "units": units,
            "entry_cost": entry_cost,
            "mark_date": utc_iso(mark_bar.t),
            "mark_price": mark_price,
            "market_value": market_value,
            "unrealized_pnl": unrealized,
            "unrealized_return": unrealized / entry_cost if entry_cost > 0 else None,
            "unrealized_return_percent": (unrealized / entry_cost * 100.0) if entry_cost > 0 else None,
            "entry_reason": entry_reason,
        }

    return {
        "equity": equity,
        "dates": dates,
        "returns": [
            equity[index] / equity[index - 1] - 1.0
            for index in range(1, len(equity))
            if equity[index - 1] > 0
        ],
        "positions": positions,
        "fills": fills,
        "trades": trades,
        "open_position": open_position,
        "unexecuted_signal": unexecuted_signal,
        "notional_traded": notional_traded,
        "bars_evaluated": len(equity),
        "warmup_bars": eval_start,
        "first_fill_index": fills[0]["index"] if fills else None,
    }
