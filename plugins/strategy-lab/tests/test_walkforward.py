"""Tests for walk-forward analysis: grid validation, selection, OOS aggregation (walkforward.py)."""

from __future__ import annotations

import datetime as dt
import math

import pytest

from conftest import CLOCK, fixture_path, submodule

STATE_YAML = """\
version: 1
name: state_trend
indicators:
  fast: {type: sma, period: 5}
  slow: {type: sma, period: 15}
entry: {left: fast, op: ">", right: slow}
exit: {left: fast, op: "<", right: slow}
"""


@pytest.fixture(scope="module")
def walkforward():
    return submodule("walkforward")


@pytest.fixture(scope="module")
def schema():
    return submodule("schema")


@pytest.fixture(scope="module")
def engine():
    return submodule("engine")


@pytest.fixture(scope="module")
def metrics():
    return submodule("metrics")


def zigzag_csv(tmp_path, rows=160, name="zigzag.csv"):
    """A deterministic +-3%/day zig-zag series: fast SMAs beat slow ones on train windows."""
    path = tmp_path / name
    lines = ["date,open,high,low,close,volume"]
    price = 100.0
    start = dt.date(2023, 11, 15)
    for index in range(rows):
        price *= 1.03 if (index // 6) % 2 == 0 else 0.97
        day = (start + dt.timedelta(days=index)).isoformat()
        lines.append(f"{day},{price!r},{price * 1.01!r},{price * 0.99!r},{price!r},1000")
    path.write_text("\n".join(lines) + "\n")
    return str(path)


# ── grid helpers ──────────────────────────────────────────────────────────────


def test_normalize_and_expand_grid(walkforward, schema):
    raw = schema.parse_strategy(text=STATE_YAML).raw
    grid = walkforward.normalize_grid(
        {"indicators.fast.period": [2, 10], "indicators.slow.period": [15, 20]}, raw
    )
    assert grid == {"indicators.fast.period": [2.0, 10.0], "indicators.slow.period": [15.0, 20.0]}
    combos = walkforward.expand_grid(grid)
    assert len(combos) == 4
    assert combos[0] == {"indicators.fast.period": 2.0, "indicators.slow.period": 15.0}
    assert combos[-1] == {"indicators.fast.period": 10.0, "indicators.slow.period": 20.0}
    # Duplicate values collapse, preserving order.
    assert walkforward.normalize_grid({"indicators.fast.period": [2, 2, 5]}, raw) == {
        "indicators.fast.period": [2.0, 5.0]
    }


@pytest.mark.parametrize(
    "grid, fragment",
    [
        (None, "non-empty mapping"),
        ({}, "non-empty mapping"),
        ({"indicators.nope.period": [1]}, "does not exist"),
        ({"indicators.fast.type": ["sma"]}, "numeric value"),
        ({"risk.blocked": [1]}, "does not exist"),
        ({"version": [1]}, "cannot target"),
        ({"name": ["x"]}, "cannot target"),
        ({"indicators.fast.period": []}, "non-empty list"),
        ({"indicators.fast.period": "5"}, "non-empty list"),
        ({"indicators.fast.period": [True]}, "finite numbers"),
        ({"indicators.fast.period": [2.5]}, "whole number"),
        ({"indicators.fast.period": [float("nan")]}, "finite numbers"),
    ],
)
def test_normalize_grid_rejects_bad_grids(walkforward, schema, grid, fragment):
    raw = schema.parse_strategy(text=STATE_YAML).raw
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        walkforward.normalize_grid(grid, raw)
    assert excinfo.value.reason == "invalid_arguments"
    assert fragment.lower() in str(excinfo.value).lower()


def test_apply_params_preserves_int_fields(walkforward, schema):
    raw = schema.parse_strategy(text=STATE_YAML).raw
    patched = walkforward.apply_params(raw, {"indicators.fast.period": 7.0})
    assert patched["indicators"]["fast"]["period"] == 7
    assert isinstance(patched["indicators"]["fast"]["period"], int)
    assert raw["indicators"]["fast"]["period"] == 5  # original untouched
    assert patched is not raw and patched["indicators"] is not raw["indicators"]


# ── service-level walk-forward on a deterministic zig-zag series ─────────────


def test_walk_forward_selects_best_and_aggregates_oos(build_service, tmp_path):
    csv = zigzag_csv(tmp_path)
    service, http, _ = build_service()
    result = service.walk_forward(
        yaml_text=STATE_YAML,
        symbol="ZIG",
        data_path=csv,
        grid={"indicators.fast.period": [2, 10]},
        train_bars=60,
        test_bars=30,
        step_bars=30,
        objective="total_return",
        fees_bps=0.0,
        slippage_bps=0.0,
        initial_cash=10_000.0,
    )
    block = result["walk_forward"]
    assert block["objective"] == "total_return"
    assert block["train_bars"] == 60 and block["test_bars"] == 30 and block["step_bars"] == 30
    assert block["grid"] == {"indicators.fast.period": [2.0, 10.0]}
    assert block["grid_size"] == 2
    assert block["windows_total"] == 3 and block["windows_valid"] == 3
    assert result["data"]["bars"] == 160
    assert result["data"]["source"] == "csv"

    windows = block["windows"]
    assert [record["window"] for record in windows] == [1, 2, 3]
    start = dt.date(2023, 11, 15)

    def day(index):
        return (start + dt.timedelta(days=index)).isoformat()

    for number, record in enumerate(windows):
        train_start = number * 30
        train_end = train_start + 60
        test_end = train_end + 30
        assert record["status"] == "ok"
        assert record["train_start"] == day(train_start)
        assert record["train_end"] == day(train_end - 1)
        assert record["test_start"] == day(train_end)
        assert record["test_end"] == day(test_end - 1)
        assert record["best_params"] == {"indicators.fast.period": 10.0}
        assert record["train_score"] == pytest.approx(record["train_metrics"]["total_return"])
        assert record["train_metrics"]["trade_count"] >= 1
        test_metrics = record["test_metrics"]
        assert test_metrics["trade_count"] >= 1
        assert "sharpe" in test_metrics and "max_drawdown" in test_metrics
        assert record["test_equity_summary"]["initial_equity"] == 10_000.0
        # Test trades only exist inside the test window; the first cannot fill at the
        # train/test boundary bar itself (the test window starts flat).
        for trade in record["test_trades"]:
            assert trade["entry_index"] >= train_end + 1
            assert trade["exit_index"] < test_end
        assert record["test_trades_truncated"] is False

    aggregate = block["oos_aggregate"]
    assert aggregate["windows"] == 3 and aggregate["windows_total"] == 3
    assert aggregate["positive_windows"] == 3
    assert aggregate["negative_windows"] == 0 and aggregate["flat_windows"] == 0
    assert aggregate["window_win_rate"] == 1.0
    assert aggregate["evaluated_bars"] == 90
    agg_metrics = aggregate["metrics"]
    assert agg_metrics["trade_count"] == 8
    compounded = math.prod(1 + record["test_metrics"]["total_return"] for record in windows) - 1
    assert agg_metrics["total_return"] == pytest.approx(compounded)
    assert agg_metrics["total_return"] == pytest.approx(0.4936, abs=0.01)
    assert aggregate["equity_summary"]["initial_equity"] == 10_000.0
    assert aggregate["equity_summary"]["final_equity"] == pytest.approx(10_000.0 * (1 + compounded))
    assert aggregate["equity_summary"]["end_date"] == day(149)
    assert agg_metrics["years"] == pytest.approx(sum(29 for _ in windows) / 365.25)
    assert agg_metrics["exposure"] > 0
    assert result["assumptions"] and any("out-of-sample" in item or "train" in item for item in result["assumptions"])
    assert any("walk-forward" in item.lower() or "overfitting" in item.lower() for item in result["assumptions"])
    assert http.requests == []


def test_walk_forward_objective_chooses_the_maximum(build_service, engine, metrics, schema, tmp_path):
    """Independently recompute each combo on each train window and confirm the choice."""
    csv = zigzag_csv(tmp_path)
    service, _, _ = build_service()
    result = service.walk_forward(
        yaml_text=STATE_YAML,
        symbol="ZIG",
        data_path=csv,
        grid={"indicators.fast.period": [2, 10], "indicators.slow.period": [15, 30]},
        train_bars=60,
        test_bars=30,
        step_bars=30,
        objective="sharpe",
        fees_bps=10.0,
        slippage_bps=5.0,
    )
    block = result["walk_forward"]
    assert block["grid_size"] == 4
    assert block["windows_valid"] == block["windows_total"] == 3
    raw = schema.parse_strategy(text=STATE_YAML).raw
    bars = service._load_bars(
        symbol=None, data_path=csv, asset_class="auto", interval="1d", max_bars=None, now=CLOCK
    ).bars
    for number, record in enumerate(block["windows"]):
        train_start = number * 30
        train_end = train_start + 60
        best_key = None
        best_score = None
        for fast in (2, 10):
            for slow in (15, 30):
                variant = schema.parse_strategy(
                    document=submodule("walkforward").apply_params(
                        raw, {"indicators.fast.period": fast, "indicators.slow.period": slow}
                    )
                )
                run = engine.run_engine(
                    bars[:train_end], variant, eval_start=train_start,
                    fees_bps=10.0, slippage_bps=5.0, initial_cash=10_000.0,
                )
                block_metrics, _, _ = metrics.summarize_engine(
                    run, fees_bps=10.0, slippage_bps=5.0, initial_cash=10_000.0, risk_free_rate=0.04
                )
                score = block_metrics.get("sharpe")
                if score is None:
                    continue
                if best_score is None or score > best_score:
                    best_score = score
                    best_key = {"indicators.fast.period": float(fast), "indicators.slow.period": float(slow)}
        assert record["best_params"] == best_key
        assert record["train_score"] == pytest.approx(best_score)


def test_walk_forward_gap_between_windows_is_excluded(build_service, tmp_path):
    csv = zigzag_csv(tmp_path)
    service, _, _ = build_service()
    result = service.walk_forward(
        yaml_text=STATE_YAML,
        symbol="ZIG",
        data_path=csv,
        grid={"indicators.fast.period": [10]},
        train_bars=60,
        test_bars=20,
        step_bars=40,   # 20 tested bars then 20 untested bars
        objective="total_return",
        fees_bps=0.0,
        slippage_bps=0.0,
    )
    block = result["walk_forward"]
    assert block["step_bars"] == 40
    assert block["windows_total"] == 3  # (160-60-20)//40 + 1
    assert block["windows_valid"] == 3
    # 3 windows x 20 test bars, not 60+; gaps are excluded from evaluated_bars and years.
    assert block["oos_aggregate"]["evaluated_bars"] == 60
    assert block["oos_aggregate"]["metrics"]["bars"] == 58  # 1 + 3 windows x 19 returns
    assert block["oos_aggregate"]["metrics"]["years"] == pytest.approx(3 * 19 / 365.25)
    for number, record in enumerate(block["windows"]):
        train_end = number * 40 + 60
        test_end = train_end + 20
        for trade in record["test_trades"]:
            assert trade["entry_index"] >= train_end + 1
            assert trade["exit_index"] < test_end


def test_walk_forward_overlapping_step(build_service, tmp_path):
    csv = zigzag_csv(tmp_path)
    service, _, _ = build_service()
    result = service.walk_forward(
        yaml_text=STATE_YAML,
        symbol="ZIG",
        data_path=csv,
        grid={"indicators.fast.period": [10]},
        train_bars=60,
        test_bars=30,
        step_bars=10,
        objective="total_return",
    )
    block = result["walk_forward"]
    assert block["windows_total"] == (160 - 60 - 30) // 10 + 1
    assert block["windows_valid"] == block["windows_total"]
    assert block["windows"][1]["train_start"] < block["windows"][0]["test_end"]


def test_walk_forward_include_windows_false(build_service, tmp_path):
    csv = zigzag_csv(tmp_path)
    service, _, _ = build_service()
    result = service.walk_forward(
        yaml_text=STATE_YAML,
        symbol="ZIG",
        data_path=csv,
        grid={"indicators.fast.period": [10]},
        train_bars=60,
        test_bars=30,
        step_bars=30,
        objective="total_return",
        include_windows=False,
    )
    block = result["walk_forward"]
    assert block["windows"] == []
    assert block["windows_valid"] == 3
    assert block["oos_aggregate"]["windows"] == 3


def test_walk_forward_with_risk_off_csv(build_service):
    service, http, _ = build_service()
    yaml_text = """\
version: 1
risk_off: {symbol: BOND}
indicators:
  fast: {type: sma, period: 5}
  slow: {type: sma, period: 15}
entry: {left: fast, op: ">", right: slow}
exit: {left: fast, op: "<", right: slow}
"""
    result = service.walk_forward(
        yaml_text=yaml_text,
        symbol="SYN",
        data_path=fixture_path("synthetic_daily.csv"),
        risk_off_data_path=fixture_path("synthetic_risk_off.csv"),
        grid={"indicators.fast.period": [3, 8]},
        train_bars=80,
        test_bars=40,
        step_bars=40,
        objective="sharpe",
    )
    block = result["walk_forward"]
    assert result["risk_off_data"]["symbol"] == "BOND"
    assert result["risk_off_data"]["aligned_bars"] == 260
    assert block["windows_valid"] == block["windows_total"] == 4
    off_legs = [
        trade
        for record in block["windows"]
        for trade in record["test_trades"]
        if trade["asset"] == "risk_off"
    ]
    assert off_legs, "expected the defensive asset to be held in some test window"
    assert block["oos_aggregate"]["metrics"]["risk_off_exposure"] > 0


# ── limits and errors ─────────────────────────────────────────────────────────


def test_walk_forward_needs_enough_bars(build_service, tmp_path):
    csv = zigzag_csv(tmp_path, rows=100)
    service, _, _ = build_service()
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.walk_forward(
            yaml_text=STATE_YAML, symbol="ZIG", data_path=csv,
            grid={"indicators.fast.period": [10]}, train_bars=80, test_bars=30,
        )
    assert "Not enough bars" in str(excinfo.value)
    assert "80" in str(excinfo.value) and "30" in str(excinfo.value)


def test_walk_forward_window_cap(build_service, tmp_path):
    csv = zigzag_csv(tmp_path, rows=200)
    service, _, _ = build_service(settings={"max_walk_forward_windows": 3})
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.walk_forward(
            yaml_text=STATE_YAML, symbol="ZIG", data_path=csv,
            grid={"indicators.fast.period": [10]}, train_bars=40, test_bars=20, step_bars=10,
        )
    assert "windows (max 3)" in str(excinfo.value)


def test_walk_forward_grid_cap(build_service, tmp_path):
    csv = zigzag_csv(tmp_path)
    service, _, _ = build_service(settings={"max_grid_combinations": 4})
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.walk_forward(
            yaml_text=STATE_YAML, symbol="ZIG", data_path=csv,
            grid={"indicators.fast.period": [2, 3, 4], "indicators.slow.period": [15, 20]},
            train_bars=60, test_bars=30, step_bars=30,
        )
    assert excinfo.value.reason == "grid_too_large"
    assert "6 combinations" in str(excinfo.value)


def test_walk_forward_requires_a_grid(build_service, tmp_path):
    csv = zigzag_csv(tmp_path)
    service, _, _ = build_service()
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.walk_forward(yaml_text=STATE_YAML, symbol="ZIG", data_path=csv, grid=None)
    assert excinfo.value.reason == "invalid_arguments"


def test_walk_forward_invalid_window_sizes(build_service, tmp_path):
    csv = zigzag_csv(tmp_path)
    service, _, _ = build_service()
    errors = submodule("errors")
    with pytest.raises(errors.StrategyError) as excinfo:
        service.walk_forward(
            yaml_text=STATE_YAML, symbol="ZIG", data_path=csv,
            grid={"indicators.fast.period": [10]}, train_bars=1, test_bars=30,
        )
    assert "train_bars" in str(excinfo.value)
    with pytest.raises(errors.StrategyError) as excinfo:
        service.walk_forward(
            yaml_text=STATE_YAML, symbol="ZIG", data_path=csv,
            grid={"indicators.fast.period": [10]}, train_bars=60, test_bars=1,
        )
    assert "test_bars" in str(excinfo.value)
    with pytest.raises(errors.StrategyError) as excinfo:
        service.walk_forward(
            yaml_text=STATE_YAML, symbol="ZIG", data_path=csv,
            grid={"indicators.fast.period": [10]}, train_bars=60, test_bars=30, objective="profit",
        )
    assert "objective" in str(excinfo.value)


def test_walk_forward_no_valid_windows_raises(build_service, tmp_path):
    csv = zigzag_csv(tmp_path)
    service, _, _ = build_service()
    long_warmup = """\
indicators:
  fast: {type: sma, period: 120}
  slow: {type: sma, period: 300}
entry: {left: fast, op: ">", right: slow}
"""
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.walk_forward(
            yaml_text=long_warmup, symbol="ZIG", data_path=csv,
            grid={"indicators.fast.period": [120]}, train_bars=60, test_bars=30, step_bars=30,
        )
    assert excinfo.value.reason == "no_data"
    assert "no valid out-of-sample windows" in str(excinfo.value)


def test_walk_forward_invalid_combination_is_reported(build_service, tmp_path):
    csv = zigzag_csv(tmp_path)
    service, _, _ = build_service()
    # A grid value that makes the strategy invalid (period 0) is refused before running.
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.walk_forward(
            yaml_text=STATE_YAML, symbol="ZIG", data_path=csv,
            grid={"indicators.fast.period": [0]}, train_bars=60, test_bars=30,
        )
    assert excinfo.value.reason == "invalid_strategy"
    assert "Invalid parameter combination" in str(excinfo.value)
