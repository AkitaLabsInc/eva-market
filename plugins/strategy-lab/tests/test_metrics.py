"""Tests for the metrics module (metrics.py): definitions, dates, edge cases."""

from __future__ import annotations

import math
import statistics

import pytest

from conftest import submodule

DAY = 86400
START = 1_767_225_600  # 2026-01-01 00:00 UTC


@pytest.fixture(scope="module")
def metrics():
    return submodule("metrics")


def daily_dates(count, start=START):
    return [start + index * DAY for index in range(count)]


def base_kwargs(**overrides):
    values = {
        "equity": [1000.0, 1100.0, 990.0, 1089.0, 1200.0],
        "dates": daily_dates(5),
        "trades": [
            {"pnl": 100.0},
            {"pnl": -50.0},
            {"pnl": 25.0},
            {"pnl": 0.0},
        ],
        "exposure": 0.6,
        "primary_exposure": 0.4,
        "risk_off_exposure": 0.2,
        "notional_traded": 3000.0,
        "risk_free_rate": 0.04,
        "fees_bps": 10.0,
        "slippage_bps": 5.0,
        "total_fees": 3.0,
        "total_slippage": 1.5,
        "fill_count": 8,
    }
    values.update(overrides)
    return values


def test_total_return_cagr_and_volatility(metrics):
    result, warnings = metrics.compute_metrics(**base_kwargs())
    assert result["total_return"] == pytest.approx(0.20)
    assert result["total_return_percent"] == pytest.approx(20.0)
    years = 4 * DAY / (365.25 * DAY)
    assert result["years"] == pytest.approx(years)
    assert result["cagr"] == pytest.approx(1.2 ** (1 / years) - 1)
    returns = [1100 / 1000 - 1, 990 / 1100 - 1, 1089 / 990 - 1, 1200 / 1089 - 1]
    ppy = 4 / years
    assert result["periods_per_year"] == pytest.approx(ppy)
    assert result["annualized_volatility"] == pytest.approx(statistics.stdev(returns) * math.sqrt(ppy))
    assert result["return_observations"] == 4
    assert result["bars"] == 5
    assert warnings  # short period and few returns


def test_sharpe_and_sortino(metrics):
    result, _ = metrics.compute_metrics(**base_kwargs())
    years = 4 * DAY / (365.25 * DAY)
    ppy = 4 / years
    returns = [1100 / 1000 - 1, 990 / 1100 - 1, 1089 / 990 - 1, 1200 / 1089 - 1]
    rf_period = 0.04 / ppy
    excess = [value - rf_period for value in returns]
    expected_sharpe = (sum(excess) / 4) / statistics.stdev(excess) * math.sqrt(ppy)
    downside = math.sqrt(sum(min(0.0, value) ** 2 for value in excess) / 4)
    expected_sortino = (sum(excess) / 4) / downside * math.sqrt(ppy)
    assert result["sharpe"] == pytest.approx(expected_sharpe)
    assert result["sortino"] == pytest.approx(expected_sortino)
    # Zero risk-free rate changes both ratios.
    zero_rf, _ = metrics.compute_metrics(**base_kwargs(risk_free_rate=0.0))
    assert zero_rf["sharpe"] != pytest.approx(result["sharpe"])
    assert zero_rf["risk_free_rate"] == 0.0


def test_max_drawdown_dates_recovery_and_calmar(metrics):
    result, _ = metrics.compute_metrics(**base_kwargs())
    assert result["max_drawdown"] == pytest.approx(0.10)
    assert result["max_drawdown_percent"] == pytest.approx(10.0)
    assert result["max_drawdown_peak_date"] == "2026-01-02"
    assert result["max_drawdown_trough_date"] == "2026-01-03"
    assert result["max_drawdown_recovery_date"] == "2026-01-05"
    assert result["calmar"] == pytest.approx(result["cagr"] / 0.10)


def test_trade_statistics(metrics):
    result, _ = metrics.compute_metrics(**base_kwargs())
    assert result["trade_count"] == 4
    assert result["winning_trades"] == 2
    assert result["losing_trades"] == 1
    assert result["hit_rate"] == pytest.approx(0.5)
    assert result["hit_rate_percent"] == pytest.approx(50.0)
    assert result["profit_factor"] == pytest.approx(125.0 / 50.0)
    assert result["fill_count"] == 8
    assert result["total_fees"] == 3.0
    assert result["total_slippage"] == 1.5
    assert result["total_costs"] == pytest.approx(4.5)


def test_exposure_and_turnover(metrics):
    result, _ = metrics.compute_metrics(**base_kwargs())
    assert result["exposure"] == 0.6 and result["exposure_percent"] == 60.0
    assert result["primary_exposure"] == 0.4
    assert result["risk_off_exposure"] == 0.2
    average_equity = (1000 + 1100 + 990 + 1089 + 1200) / 5
    assert result["turnover"] == pytest.approx(3000.0 / average_equity)
    assert result["turnover_per_year"] == pytest.approx(result["turnover"] / result["years"])


def test_profit_factor_undefined_without_losses(metrics):
    result, _ = metrics.compute_metrics(
        **base_kwargs(trades=[{"pnl": 10.0}, {"pnl": 20.0}])
    )
    assert result["profit_factor"] is None
    assert "infinite" in result["profit_factor_note"]
    assert result["hit_rate"] == 1.0

    no_wins, _ = metrics.compute_metrics(**base_kwargs(trades=[{"pnl": -10.0}, {"pnl": -5.0}]))
    assert no_wins["profit_factor"] == 0.0
    assert no_wins["hit_rate"] == 0.0


def test_zero_volatility_gives_none_sharpe(metrics):
    result, warnings = metrics.compute_metrics(
        **base_kwargs(equity=[1000.0, 1000.0, 1000.0, 1000.0], dates=daily_dates(4), trades=[])
    )
    assert result["annualized_volatility"] == 0.0
    assert result["sharpe"] is None and result["sortino"] is None
    assert result["total_return"] == 0.0
    assert result["trade_count"] == 0
    assert result["hit_rate"] is None and result["profit_factor"] is None
    assert result["max_drawdown"] == 0.0
    assert result["max_drawdown_peak_date"] is None
    assert result["calmar"] is None
    assert any("no trades" in warning.lower() for warning in warnings)


def test_no_recovery_reports_none(metrics):
    result, _ = metrics.compute_metrics(
        **base_kwargs(equity=[1000.0, 1200.0, 900.0, 950.0, 980.0], dates=daily_dates(5), trades=[])
    )
    assert result["max_drawdown"] == pytest.approx(0.25)
    assert result["max_drawdown_peak_date"] == "2026-01-02"
    assert result["max_drawdown_trough_date"] == "2026-01-03"
    assert result["max_drawdown_recovery_date"] is None


def test_deeper_later_drawdown_is_reported(metrics):
    equity = [1000.0, 1100.0, 1000.0, 1300.0, 910.0, 1400.0]
    result, _ = metrics.compute_metrics(**base_kwargs(equity=equity, dates=daily_dates(6), trades=[]))
    # first drawdown 1100 -> 1000 = 9.09%; second 1300 -> 910 = 30%
    assert result["max_drawdown"] == pytest.approx(0.30)
    assert result["max_drawdown_peak_date"] == "2026-01-04"
    assert result["max_drawdown_trough_date"] == "2026-01-05"
    assert result["max_drawdown_recovery_date"] == "2026-01-06"


def test_years_override_is_used(metrics):
    result, _ = metrics.compute_metrics(
        **base_kwargs(equity=[1000.0, 1100.0, 1210.0], dates=daily_dates(3), trades=[], years=2.0)
    )
    assert result["years"] == 2.0
    assert result["cagr"] == pytest.approx(1.21 ** 0.5 - 1)
    assert result["periods_per_year"] == pytest.approx(1.0)


def test_invalid_inputs_raise(metrics):
    with pytest.raises(ValueError):
        metrics.compute_metrics(**base_kwargs(equity=[1000.0], dates=[START], trades=[]))
    with pytest.raises(ValueError):
        metrics.compute_metrics(**base_kwargs(dates=daily_dates(4)))
    with pytest.raises(ValueError):
        metrics.compute_metrics(**base_kwargs(equity=[0.0, 1000.0]))


def test_warnings_for_few_trades_and_short_period(metrics):
    result, warnings = metrics.compute_metrics(
        **base_kwargs(
            equity=[1000.0, 1050.0, 1100.0, 1150.0],
            dates=daily_dates(4),
            trades=[{"pnl": 5.0}],
        )
    )
    text = " ".join(warnings).lower()
    assert "short evaluation period" in text
    assert "fewer than 30" in text
    assert "fewer than 5 closed trades" in text
    assert result["trade_count"] == 1


def test_compact_metrics(metrics):
    result, _ = metrics.compute_metrics(**base_kwargs())
    compact = metrics.compact_metrics(result)
    assert set(compact) >= {
        "total_return", "cagr", "sharpe", "sortino", "max_drawdown", "calmar",
        "exposure", "turnover", "trade_count", "final_equity", "total_fees",
    }
    assert compact["trade_count"] == 4
    assert "profit_factor" not in compact
