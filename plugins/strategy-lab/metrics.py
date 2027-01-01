"""Performance metrics for Strategy Lab (pure stdlib, explicit edge cases).

Definitions (also returned in each backtest's ``assumptions`` list):

* returns are simple period returns of the equity curve;
* ``periods_per_year`` = number of return observations / years in the evaluated span,
  so annualisation follows the actual bar frequency (≈365 for daily crypto, ≈252
  for daily equities, 52 for weekly bars, 8760 for hourly bars);
* annualised volatility = sample standard deviation of returns × sqrt(periods_per_year);
* Sharpe = mean excess return per period / sample standard deviation of excess
  returns × sqrt(periods_per_year), with per-period risk-free = risk_free_rate /
  periods_per_year (simple, not compounded);
* Sortino uses downside deviation over *all* periods (sqrt(mean(min(0, excess)^2)));
* max drawdown is the largest peak-to-trough equity decline, reported as a positive
  fraction, with peak, trough and (if recovered) recovery dates;
* Calmar = CAGR / max drawdown;
* hit rate and profit factor use closed round-trip trades only; profit factor is
  null when there are no losing trades (undefined, not "infinite");
* exposure = share of evaluated bars ending with a position;
* turnover = total filled notional / mean equity over the evaluation period.

``None`` is returned for any statistic that is undefined for the sample (for
example Sharpe when volatility is zero, or profit factor with no closed trades).
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from .models import YEAR_SECONDS, utc_iso

METRIC_WARNINGS: dict[str, str] = {
    "short_period": "Very short evaluation period: CAGR and annualised statistics are not meaningful.",
    "few_returns": "Fewer than 30 return observations: volatility, Sharpe and Sortino are noisy.",
    "few_trades": "Fewer than 5 closed trades: hit rate and profit factor are not statistically meaningful.",
    "no_trades": "No trades were executed: return, volatility and drawdown are those of an all-cash position.",
}


def sample_std(values: Sequence[float]) -> float | None:
    count = len(values)
    if count < 2:
        return None
    mean = sum(values) / count
    variance = sum((value - mean) ** 2 for value in values) / (count - 1)
    return math.sqrt(max(variance, 0.0))


def _pct(value: float | None) -> float | None:
    return None if value is None else value * 100.0


def compute_metrics(
    *,
    equity: Sequence[float],
    dates: Sequence[int],
    trades: Sequence[Mapping[str, Any]],
    exposure: float,
    primary_exposure: float,
    risk_off_exposure: float,
    notional_traded: float,
    risk_free_rate: float = 0.0,
    years: float | None = None,
    fees_bps: float = 0.0,
    slippage_bps: float = 0.0,
    total_fees: float = 0.0,
    total_slippage: float = 0.0,
    fill_count: int = 0,
) -> tuple[dict[str, Any], list[str]]:
    """Compute the full metric block from an equity curve and its closed trades."""
    count = len(equity)
    if count < 2:
        raise ValueError("at least two equity points are required")
    if len(dates) != count:
        raise ValueError("equity and dates must have the same length")
    if equity[0] <= 0:
        raise ValueError("initial equity must be positive")

    initial = float(equity[0])
    final = float(equity[-1])
    if years is None:
        years = (dates[-1] - dates[0]) / YEAR_SECONDS
    years = float(years) if years is not None else 0.0
    warnings: list[str] = []

    returns = [
        equity[index] / equity[index - 1] - 1.0
        for index in range(1, count)
        if equity[index - 1] > 0
    ]
    return_count = len(returns)

    total_return = final / initial - 1.0
    cagr: float | None = None
    if years > 0 and final > 0:
        cagr = (final / initial) ** (1.0 / years) - 1.0

    periods_per_year: float | None = None
    annual_vol: float | None = None
    sharpe: float | None = None
    sortino: float | None = None
    if return_count >= 2 and years > 0:
        periods_per_year = return_count / years
        std = sample_std(returns)
        if std is not None:
            annual_vol = std * math.sqrt(periods_per_year)
            if std > 0:
                per_period_rf = risk_free_rate / periods_per_year
                excess = [value - per_period_rf for value in returns]
                excess_mean = sum(excess) / return_count
                excess_std = sample_std(excess)
                if excess_std is not None and excess_std > 0:
                    sharpe = excess_mean / excess_std * math.sqrt(periods_per_year)
                downside = sum(min(0.0, value) ** 2 for value in excess) / return_count
                if downside > 0:
                    sortino = excess_mean / math.sqrt(downside) * math.sqrt(periods_per_year)

    # max drawdown + dates
    peak = float(equity[0])
    peak_index = 0
    max_drawdown = 0.0
    drawdown_peak_index: int | None = None
    drawdown_trough_index: int | None = None
    for index in range(1, count):
        value = float(equity[index])
        if value > peak:
            peak = value
            peak_index = index
        drawdown = value / peak - 1.0 if peak > 0 else 0.0
        if drawdown < max_drawdown:
            max_drawdown = drawdown
            drawdown_peak_index = peak_index
            drawdown_trough_index = index
    drawdown_peak_date: str | None = None
    drawdown_trough_date: str | None = None
    drawdown_recovery_date: str | None = None
    if drawdown_trough_index is not None and drawdown_peak_index is not None:
        drawdown_peak_date = utc_iso(dates[drawdown_peak_index])
        drawdown_trough_date = utc_iso(dates[drawdown_trough_index])
        peak_value = float(equity[drawdown_peak_index])
        for index in range(drawdown_trough_index + 1, count):
            if float(equity[index]) >= peak_value:
                drawdown_recovery_date = utc_iso(dates[index])
                break
    max_drawdown_abs = abs(max_drawdown)

    calmar: float | None = None
    if cagr is not None and max_drawdown_abs > 0:
        calmar = cagr / max_drawdown_abs

    closed = list(trades)
    wins = [float(trade.get("pnl", 0.0)) for trade in closed if float(trade.get("pnl", 0.0)) > 0]
    losses = [float(trade.get("pnl", 0.0)) for trade in closed if float(trade.get("pnl", 0.0)) < 0]
    trade_count = len(closed)
    hit_rate: float | None = len(wins) / trade_count if trade_count else None
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor: float | None = None
    profit_factor_note: str | None = None
    if trade_count and gross_loss > 0:
        profit_factor = gross_profit / gross_loss
    elif trade_count and gross_loss == 0 and gross_profit > 0:
        profit_factor_note = "no losing closed trades: profit factor is undefined (infinite)"

    average_equity = sum(float(value) for value in equity) / count
    turnover: float | None = None
    turnover_per_year: float | None = None
    if average_equity > 0:
        turnover = notional_traded / average_equity
        if years > 0:
            turnover_per_year = turnover / years

    if years < 0.05:
        warnings.append(METRIC_WARNINGS["short_period"])
    if return_count < 30:
        warnings.append(METRIC_WARNINGS["few_returns"])
    if trade_count == 0:
        warnings.append(METRIC_WARNINGS["no_trades"])
    elif trade_count < 5:
        warnings.append(METRIC_WARNINGS["few_trades"])

    metrics: dict[str, Any] = {
        "total_return": total_return,
        "total_return_percent": _pct(total_return),
        "cagr": cagr,
        "cagr_percent": _pct(cagr),
        "annualized_volatility": annual_vol,
        "annualized_volatility_percent": _pct(annual_vol),
        "sharpe": sharpe,
        "sortino": sortino,
        "calmar": calmar,
        "max_drawdown": max_drawdown_abs,
        "max_drawdown_percent": _pct(max_drawdown_abs),
        "max_drawdown_peak_date": drawdown_peak_date,
        "max_drawdown_trough_date": drawdown_trough_date,
        "max_drawdown_recovery_date": drawdown_recovery_date,
        "hit_rate": hit_rate,
        "hit_rate_percent": _pct(hit_rate),
        "profit_factor": profit_factor,
        "exposure": exposure,
        "exposure_percent": _pct(exposure),
        "primary_exposure": primary_exposure,
        "primary_exposure_percent": _pct(primary_exposure),
        "risk_off_exposure": risk_off_exposure,
        "risk_off_exposure_percent": _pct(risk_off_exposure),
        "turnover": turnover,
        "turnover_per_year": turnover_per_year,
        "trade_count": trade_count,
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "fill_count": int(fill_count),
        "initial_equity": initial,
        "final_equity": final,
        "total_fees": total_fees,
        "total_slippage": total_slippage,
        "total_costs": total_fees + total_slippage,
        "fees_bps": fees_bps,
        "slippage_bps": slippage_bps,
        "risk_free_rate": risk_free_rate,
        "bars": count,
        "return_observations": return_count,
        "years": years,
        "periods_per_year": periods_per_year,
    }
    if profit_factor_note is not None:
        metrics["profit_factor_note"] = profit_factor_note
    return metrics, warnings


def summarize_engine(
    engine: Mapping[str, Any],
    *,
    fees_bps: float,
    slippage_bps: float,
    initial_cash: float,
    risk_free_rate: float,
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Build ``(metrics, equity_summary, warnings)`` from a ``run_engine`` result."""
    equity = engine["equity"]
    dates = engine["dates"]
    positions = engine["positions"]
    fills = engine["fills"]
    count = len(equity)
    exposure_bars = sum(1 for state in positions if state != "flat")
    primary_bars = sum(1 for state in positions if state == "primary")
    risk_off_bars = sum(1 for state in positions if state == "risk_off")
    total_fees = sum(float(fill.get("fee", 0.0)) for fill in fills)
    total_slippage = sum(float(fill.get("slippage_cost", 0.0)) for fill in fills)

    metrics, warnings = compute_metrics(
        equity=equity,
        dates=dates,
        trades=engine["trades"],
        exposure=exposure_bars / count if count else 0.0,
        primary_exposure=primary_bars / count if count else 0.0,
        risk_off_exposure=risk_off_bars / count if count else 0.0,
        notional_traded=float(engine.get("notional_traded", 0.0)),
        risk_free_rate=risk_free_rate,
        fees_bps=fees_bps,
        slippage_bps=slippage_bps,
        total_fees=total_fees,
        total_slippage=total_slippage,
        fill_count=len(fills),
    )
    equity_summary: dict[str, Any] = {
        "initial_equity": float(equity[0]),
        "final_equity": float(equity[-1]),
        "total_return": metrics["total_return"],
        "total_return_percent": metrics["total_return_percent"],
        "peak_equity": max(equity),
        "trough_equity": min(equity),
        "bars": count,
        "start_date": utc_iso(dates[0]),
        "end_date": utc_iso(dates[-1]),
        "first_fill_date": fills[0]["date"] if fills else None,
        "last_fill_date": fills[-1]["date"] if fills else None,
        "open_position": engine.get("open_position"),
        "unexecuted_signal": engine.get("unexecuted_signal"),
    }
    return metrics, equity_summary, warnings


def compact_metrics(metrics: Mapping[str, Any]) -> dict[str, Any]:
    """A trimmed metric block for walk-forward train windows."""
    keys = (
        "total_return",
        "total_return_percent",
        "cagr",
        "sharpe",
        "sortino",
        "max_drawdown",
        "max_drawdown_percent",
        "calmar",
        "exposure",
        "turnover",
        "trade_count",
        "final_equity",
        "total_fees",
        "total_slippage",
    )
    return {key: metrics.get(key) for key in keys}
