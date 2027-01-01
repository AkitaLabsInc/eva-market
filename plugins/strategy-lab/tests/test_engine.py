"""Tests for the backtest engine: next-open execution, costs, stops, risk-off rotation and
the structural no-look-ahead guarantees (engine.py)."""

from __future__ import annotations

import pytest

from conftest import fixture_path, submodule

BASE = 1_700_006_400  # 2023-11-15 00:00:00 UTC


@pytest.fixture(scope="module")
def engine():
    return submodule("engine")


@pytest.fixture(scope="module")
def metrics():
    return submodule("metrics")


@pytest.fixture(scope="module")
def models():
    return submodule("models")


@pytest.fixture(scope="module")
def schema():
    return submodule("schema")


@pytest.fixture(scope="module")
def templates():
    return submodule("templates")


def mk_bars(models, rows):
    """Build bars from (open, close) or (open, high, low, close) tuples."""
    bars = []
    for index, row in enumerate(rows):
        if len(row) == 2:
            open_, close = row
            high, low = max(open_, close), min(open_, close)
        else:
            open_, high, low, close = row
        bars.append(
            models.Bar(
                t=BASE + index * 86400,
                open=float(open_),
                high=float(high),
                low=float(low),
                close=float(close),
                volume=100.0,
            )
        )
    return bars


def strat(schema, document):
    return schema.parse_strategy(document=document)


def test_buy_hold_fills_at_second_bar_open(engine, metrics, models, schema, templates):
    bars = mk_bars(models, [(100, 110, 99, 105), (110, 125, 108, 120), (125, 135, 124, 130)])
    strategy = schema.parse_strategy(text=templates.BUY_HOLD_YAML)
    result = engine.run_engine(bars, strategy, initial_cash=1000.0)
    # Signal on bar 0's close -> fill at bar 1's open (110), never at bar 0's close.
    assert len(result["fills"]) == 1
    fill = result["fills"][0]
    assert fill["index"] == 1 and fill["side"] == "buy" and fill["reason"] == "entry"
    assert fill["open"] == 110.0 and fill["price"] == 110.0
    units = 1000.0 / 110.0
    assert fill["units"] == pytest.approx(units)
    assert fill["fee"] == 0.0 and fill["slippage_cost"] == 0.0
    assert result["equity"][0] == pytest.approx(1000.0)
    assert result["equity"][1] == pytest.approx(units * 120.0)
    assert result["equity"][2] == pytest.approx(units * 130.0)
    assert result["positions"] == ["flat", "primary", "primary"]
    assert result["trades"] == []
    assert result["open_position"]["entry_index"] == 1
    assert result["open_position"]["mark_price"] == 130.0
    assert result["open_position"]["unrealized_pnl"] == pytest.approx(units * 130.0 - 1000.0)
    assert result["notional_traded"] == pytest.approx(1000.0)


def test_signal_on_close_fills_next_open_with_gap(engine, models, schema):
    # close crosses 100 at bar 1's close; the fill must be bar 2's OPEN (120), capturing the
    # overnight gap as a cost, not benefit - proof the signal never fills at bar 1's close.
    bars = mk_bars(
        models,
        [
            (95, 98, 94, 90),    # 0: no signal
            (92, 112, 91, 110),  # 1: close 110 > 100 -> entry signal
            (120, 131, 119, 130),  # 2: fill at open 120
            (128, 129, 94, 95),  # 3: close 95 < 100 -> exit signal
            (90, 92, 85, 88),    # 4: sell at open 90
        ],
    )
    strategy = strat(
        schema,
        {
            "entry": {"left": "close", "op": ">", "value": 100},
            "exit": {"left": "close", "op": "<", "value": 100},
        },
    )
    result = engine.run_engine(bars, strategy, initial_cash=1000.0)
    assert [fill["index"] for fill in result["fills"]] == [2, 4]
    buy, sell = result["fills"]
    assert buy["price"] == 120.0 and sell["price"] == 90.0
    assert result["equity"][0] == pytest.approx(1000.0)
    assert result["equity"][1] == pytest.approx(1000.0)  # still flat at bar 1's close
    assert result["equity"][2] == pytest.approx(1000.0 / 120.0 * 130.0)
    assert result["positions"] == ["flat", "flat", "primary", "primary", "flat"]
    trade = result["trades"][0]
    assert trade["entry_index"] == 2 and trade["exit_index"] == 4
    assert trade["entry_date"] == "2023-11-17" and trade["exit_date"] == "2023-11-19"
    assert trade["pnl"] == pytest.approx((1000.0 / 120.0) * 90.0 - 1000.0)
    assert trade["return_percent"] == pytest.approx(-25.0)
    assert trade["bars_held"] == 2
    assert result["positions"][-1] == "flat"


def test_fees_and_slippage_math(engine, models, schema):
    bars = mk_bars(models, [(100, 101, 99, 100), (200, 201, 199, 200), (300, 301, 299, 300)])
    strategy = strat(
        schema,
        {
            "entry": {"always": True},
            "exit": {"left": "close", "op": ">", "value": 150},
        },
    )
    fees_bps, slippage_bps = 10.0, 20.0
    result = engine.run_engine(
        bars, strategy, fees_bps=fees_bps, slippage_bps=slippage_bps, initial_cash=1000.0
    )
    assert [fill["index"] for fill in result["fills"]] == [1, 2]
    buy, sell = result["fills"]
    fee_rate, slip_rate = fees_bps / 10000.0, slippage_bps / 10000.0

    buy_price = 200.0 * (1 + slip_rate)
    units = 1000.0 / (buy_price * (1 + fee_rate))
    assert buy["price"] == pytest.approx(buy_price)
    assert buy["open"] == 200.0
    assert buy["units"] == pytest.approx(units)
    assert buy["notional"] == pytest.approx(units * buy_price)
    assert buy["fee"] == pytest.approx(units * buy_price * fee_rate)
    assert buy["slippage_cost"] == pytest.approx(units * 0.4)
    assert buy["notional"] + buy["fee"] == pytest.approx(1000.0)
    assert buy["cash_after"] == 0.0

    sell_price = 300.0 * (1 - slip_rate)
    proceeds = units * sell_price * (1 - fee_rate)
    assert sell["price"] == pytest.approx(sell_price)
    assert sell["fee"] == pytest.approx(units * sell_price * fee_rate)
    assert sell["slippage_cost"] == pytest.approx(units * 0.6)
    assert sell["cash_after"] == pytest.approx(proceeds)
    assert result["equity"][2] == pytest.approx(proceeds)

    trade = result["trades"][0]
    assert trade["pnl"] == pytest.approx(proceeds - 1000.0)
    assert trade["fees"] == pytest.approx(buy["fee"] + sell["fee"])
    assert trade["slippage_cost"] == pytest.approx(buy["slippage_cost"] + sell["slippage_cost"])
    assert result["notional_traded"] == pytest.approx(buy["notional"] + sell["notional"])


def test_stop_loss_fills_next_open_beyond_level(engine, models, schema):
    bars = mk_bars(
        models,
        [
            (100, 101, 99, 100),   # 0: signal -> buy at 1's open
            (100, 101, 99, 100),   # 1: entry at 100
            (100, 101, 88, 89),    # 2: close 89 <= 90 -> stop signal
            (85, 87, 84, 86),      # 3: gap down; sell at open 85, far below the stop level
        ],
    )
    strategy = strat(
        schema, {"entry": {"always": True}, "risk": {"stop_loss_pct": 0.10}}
    )
    result = engine.run_engine(bars, strategy, initial_cash=1000.0)
    assert [fill["reason"] for fill in result["fills"]] == ["entry", "stop_loss"]
    sell = result["fills"][1]
    assert sell["index"] == 3 and sell["price"] == 85.0
    trade = result["trades"][0]
    assert trade["exit_reason"] == "stop_loss"
    assert trade["return_percent"] == pytest.approx(-15.0)


def test_take_profit(engine, models, schema):
    bars = mk_bars(
        models,
        [
            (100, 101, 99, 100),
            (100, 101, 99, 100),   # entry at 100
            (100, 122, 99, 121),   # close 121 >= 120 -> take-profit signal
            (125, 127, 124, 126),  # sell at open 125
        ],
    )
    strategy = strat(
        schema, {"entry": {"always": True}, "risk": {"take_profit_pct": 0.20}}
    )
    result = engine.run_engine(bars, strategy, initial_cash=1000.0)
    assert result["fills"][1]["reason"] == "take_profit"
    assert result["fills"][1]["index"] == 3 and result["fills"][1]["price"] == 125.0
    assert result["trades"][0]["exit_reason"] == "take_profit"


def test_trailing_stop_uses_peak_close(engine, models, schema):
    bars = mk_bars(
        models,
        [
            (100, 101, 99, 100),
            (100, 101, 99, 100),   # entry at 100, peak close 100
            (105, 121, 104, 120),  # peak close becomes 120
            (118, 119, 106, 107),  # close 107 <= 120 * 0.9 = 108 -> trailing signal
            (106, 108, 105, 106),  # sell at open 106
        ],
    )
    strategy = strat(
        schema, {"entry": {"always": True}, "risk": {"trailing_stop_pct": 0.10}}
    )
    result = engine.run_engine(bars, strategy, initial_cash=1000.0)
    assert [fill["reason"] for fill in result["fills"]] == ["entry", "trailing_stop"]
    assert result["fills"][1]["index"] == 4 and result["fills"][1]["price"] == 106.0


def test_stop_loss_priority_over_trailing_and_exit(engine, models, schema):
    bars = mk_bars(
        models,
        [
            (100, 101, 99, 100),
            (100, 101, 99, 100),   # entry at 100
            (112, 132, 111, 130),  # peak 130
            (128, 129, 84, 85),    # close 85: stop_loss (<=90) AND trailing (<=117) AND exit
            (84, 86, 83, 85),
        ],
    )
    strategy = strat(
        schema,
        {
            "entry": {"always": True},
            "exit": {"left": "close", "op": "<", "value": 50},
            "risk": {"stop_loss_pct": 0.10, "trailing_stop_pct": 0.10},
        },
    )
    result = engine.run_engine(bars, strategy, initial_cash=1000.0)
    assert result["trades"][0]["exit_reason"] == "stop_loss"


def test_exit_rule_fires_when_in_primary(engine, models, schema):
    bars = mk_bars(
        models,
        [
            (100, 101, 99, 100),
            (100, 101, 99, 100),
            (102, 103, 101, 102),
            (104, 105, 103, 104),
        ],
    )
    strategy = strat(
        schema,
        {
            "entry": {"left": "close", "op": "<", "value": 101},
            "exit": {"left": "close", "op": ">", "value": 102},
        },
    )
    result = engine.run_engine(bars, strategy, initial_cash=1000.0)
    # entry signal at bar 0 close (100 < 101) -> buy bar 1 open 100
    # exit rule is close > 102: bar 1 close 100 no; bar 2 close 102 (not >); bar 3 close 104
    # -> exit signal at bar 3 close, but there is no bar 4: unexecuted.
    assert [fill["index"] for fill in result["fills"]] == [1]
    assert result["unexecuted_signal"] is not None
    assert result["unexecuted_signal"]["target"] == "flat"
    assert result["unexecuted_signal"]["reason"] == "exit"
    assert result["positions"] == ["flat", "primary", "primary", "primary"]


def test_dual_momentum_rotates_to_risk_off_and_back(engine, models, schema):
    primary = mk_bars(models, [(100, 100), (100, 100), (100, 110), (115, 120), (105, 100), (100, 99), (95, 105), (100, 104), (104, 106), (106, 108)])
    risk_off = mk_bars(models, [(100, 100), (100, 100), (100, 100), (100, 101), (101, 103), (103, 104), (104, 104), (104, 102), (102, 100), (100, 99)])
    strategy = strat(
        schema,
        {
            "risk_off": {
                "symbol": "AGG",
                "entry": {"left": "roc_ro", "op": ">", "value": 0},
                "exit": {"left": "roc_ro", "op": "<=", "value": 0},
            },
            "indicators": {
                "roc_p": {"type": "roc", "period": 2},
                "roc_ro": {"type": "roc", "period": 2, "on": "risk_off"},
            },
            "entry": {"left": "roc_p", "op": ">", "value": 0},
            "exit": {"left": "roc_p", "op": "<=", "value": 0},
        },
    )
    result = engine.run_engine(
        primary, strategy, risk_off_bars=risk_off, initial_cash=1000.0
    )
    assert [(fill["index"], fill["asset"], fill["side"], fill["reason"]) for fill in result["fills"]] == [
        (3, "primary", "buy", "entry"),
        (5, "primary", "sell", "rotate_to_risk_off"),
        (5, "risk_off", "buy", "rotate_to_risk_off"),
        (7, "risk_off", "sell", "rotate_to_primary"),
        (7, "primary", "buy", "rotate_to_primary"),
    ]
    assert result["positions"][:8] == [
        "flat", "flat", "flat", "primary", "primary", "risk_off", "risk_off", "primary"
    ]
    assert result["trades"][0]["asset"] == "primary" and result["trades"][0]["exit_reason"] == "rotate_to_risk_off"
    assert result["trades"][1]["asset"] == "risk_off" and result["trades"][1]["exit_reason"] == "rotate_to_primary"
    # Rotation happens at the same open: primary sold at 100, risk-off bought at 103.
    sell, buy = result["fills"][1], result["fills"][2]
    assert sell["price"] == 100.0 and buy["price"] == 103.0
    # Primary was bought at 115 (bar 3's open); its sale proceeds fund the risk-off purchase.
    assert buy["units"] == pytest.approx((1000.0 / 115.0 * 100.0) / 103.0)


def test_exit_goes_flat_when_risk_off_entry_is_false(engine, models, schema):
    primary = mk_bars(models, [(100, 100), (100, 100), (100, 110), (115, 120), (105, 100), (100, 99), (95, 95), (95, 95)])
    risk_off = mk_bars(models, [(100, 100), (100, 100), (100, 100), (100, 99), (99, 97), (97, 96), (96, 96), (96, 96)])
    strategy = strat(
        schema,
        {
            "risk_off": {
                "symbol": "AGG",
                "entry": {"left": "roc_ro", "op": ">", "value": 0},
            },
            "indicators": {
                "roc_p": {"type": "roc", "period": 2},
                "roc_ro": {"type": "roc", "period": 2, "on": "risk_off"},
            },
            "entry": {"left": "roc_p", "op": ">", "value": 0},
            "exit": {"left": "roc_p", "op": "<=", "value": 0},
        },
    )
    result = engine.run_engine(primary, strategy, risk_off_bars=risk_off, initial_cash=1000.0)
    # Exit fires at bar 4 but the risk-off momentum is negative -> flat, not risk-off.
    assert [(fill["index"], fill["asset"], fill["reason"]) for fill in result["fills"]] == [
        (3, "primary", "entry"),
        (5, "primary", "exit"),
    ]
    assert result["positions"][5:] == ["flat", "flat", "flat"]


def test_risk_off_held_before_first_primary_entry(engine, models, schema):
    primary = mk_bars(models, [(100, 100), (100, 99), (99, 98), (98, 97), (97, 96)])
    risk_off = mk_bars(models, [(50, 50), (50, 51), (51, 52), (52, 53), (53, 54)])
    strategy = strat(
        schema,
        {
            "risk_off": {"symbol": "BOND", "entry": {"always": True}},
            "entry": {"left": "close", "op": ">", "value": 200},
        },
    )
    result = engine.run_engine(primary, strategy, risk_off_bars=risk_off, initial_cash=1000.0)
    assert [(fill["index"], fill["asset"], fill["reason"]) for fill in result["fills"]] == [
        (1, "risk_off", "risk_off_entry")
    ]
    assert result["positions"] == ["flat", "risk_off", "risk_off", "risk_off", "risk_off"]
    # Bought at bar 1's open (50) and marked at its close (51).
    assert result["equity"][1] == pytest.approx(1000.0 / 50.0 * 51.0)


def test_risk_off_exit_moves_to_cash(engine, models, schema):
    primary = mk_bars(models, [(100, 99), (99, 98), (98, 97), (97, 96)])
    risk_off = mk_bars(models, [(50, 50), (50, 52), (52, 51), (51, 49)])
    strategy = strat(
        schema,
        {
            "risk_off": {
                "symbol": "BOND",
                "entry": {"always": True},
                "exit": {"left": "close", "op": "<", "right": "open"},
            },
            "entry": {"left": "close", "op": ">", "value": 999},
        },
    )
    result = engine.run_engine(primary, strategy, risk_off_bars=risk_off, initial_cash=1000.0)
    # bar 2 close 51 < open 52 -> risk_off exit signal -> sell at bar 3 open 51.
    assert [(fill["index"], fill["asset"], fill["side"], fill["reason"]) for fill in result["fills"]] == [
        (1, "risk_off", "buy", "risk_off_entry"),
        (3, "risk_off", "sell", "risk_off_exit"),
    ]
    assert result["positions"] == ["flat", "risk_off", "risk_off", "flat"]


def test_no_lookahead_future_bars_do_not_change_the_past(engine, models, schema):
    """The prefix property: truncating the series must not change results up to the cut."""
    bars = []
    price = 100.0
    for index in range(120):
        price *= 1 + (0.01 if index % 37 < 18 else -0.012) + 0.004 * ((index * 5) % 3 - 1)
        bars.append(
            models.Bar(
                t=BASE + index * 86400,
                open=price * 0.99,
                high=price * 1.02,
                low=price * 0.97,
                close=price,
                volume=1000.0,
            )
        )
    strategy = strat(
        schema,
        {
            "indicators": {"fast": {"type": "sma", "period": 5}, "slow": {"type": "sma", "period": 12}},
            "entry": {"cross_above": ["fast", "slow"]},
            "exit": {"cross_below": ["fast", "slow"]},
        },
    )
    full = engine.run_engine(bars, strategy, fees_bps=10, slippage_bps=5, initial_cash=1000.0)
    assert len(full["trades"]) >= 2
    for cut in (40, 70, 100, 119):
        prefix = engine.run_engine(bars[:cut], strategy, fees_bps=10, slippage_bps=5, initial_cash=1000.0)
        assert prefix["equity"] == full["equity"][:cut]
        assert prefix["positions"] == full["positions"][:cut]
        assert prefix["fills"] == [fill for fill in full["fills"] if fill["index"] < cut]


def test_changing_future_bars_does_not_change_past_equity(engine, models, schema):
    bars = []
    price = 100.0
    for index in range(60):
        price *= 1 + (0.012 if index % 20 < 10 else -0.015)
        bars.append(models.Bar(BASE + index * 86400, price, price * 1.01, price * 0.99, price, 1.0))
    strategy = schema.parse_strategy(document={"entry": {"always": True}, "exit": {"left": "close", "op": "<", "value": 0}})
    original = engine.run_engine(bars, strategy, initial_cash=1000.0)
    mutated = list(bars)
    # Blow up the last ten bars: nothing before bar 50 may move.
    for index in range(50, 60):
        bar = mutated[index]
        mutated[index] = models.Bar(bar.t, bar.open * 10, bar.high * 10, bar.low * 10, bar.close * 10, 1.0)
    changed = engine.run_engine(mutated, strategy, initial_cash=1000.0)
    assert changed["equity"][:50] == original["equity"][:50]
    assert changed["positions"][:50] == original["positions"][:50]
    assert [fill for fill in changed["fills"] if fill["index"] < 50] == [
        fill for fill in original["fills"] if fill["index"] < 50
    ]


def test_eval_start_warms_indicators_but_trades_only_after(engine, models, schema):
    bars = []
    price = 100.0
    for index in range(80):
        price *= 1.004 + 0.01 * ((index % 9) - 4) / 4
        bars.append(models.Bar(BASE + index * 86400, price, price * 1.01, price * 0.99, price, 1.0))
    strategy = strat(
        schema,
        {
            "indicators": {"sma10": {"type": "sma", "period": 10}},
            "entry": {"left": "close", "op": ">", "right": "sma10"},
            "exit": {"left": "close", "op": "<", "right": "sma10"},
        },
    )
    full = engine.run_engine(bars, strategy, initial_cash=1000.0)
    warmed = engine.run_engine(bars, strategy, eval_start=40, initial_cash=1000.0)
    assert warmed["warmup_bars"] == 40
    assert warmed["positions"][0] == "flat"
    assert all(fill["index"] >= 40 for fill in warmed["fills"])
    assert len(warmed["equity"]) == len(bars) - 40
    # The warmed run starts flat at bar 40 whereas the full run may already be invested,
    # so equities differ; but the signal logic at bar 40 uses the same warmed indicators.
    cut = 40
    full_flat = engine.run_engine(bars[: cut + 1], strategy, initial_cash=1000.0)
    assert full_flat["positions"][-1] in ("flat", "primary")

    # A rule with no indicators: first signal at the eval_start close -> fill eval_start + 1.
    plain = schema.parse_strategy(document={"entry": {"always": True}})
    warmed_plain = engine.run_engine(bars, plain, eval_start=25, initial_cash=1000.0)
    assert warmed_plain["first_fill_index"] == 26
    assert warmed_plain["positions"][0] == "flat"
    assert len(warmed_plain["fills"]) == 1
    # Without warm-up the sma10 strategy cannot signal before bar 9 (10 bars needed).
    assert full["first_fill_index"] is not None and full["first_fill_index"] >= 10
    # With warm-up the same strategy can signal at its first evaluated bar and fill at 41.
    assert warmed["first_fill_index"] is not None and warmed["first_fill_index"] <= 41


def test_sma_trend_state_rule(engine, models, schema):
    bars = mk_bars(
        models,
        [(100, 100), (100, 100), (100, 100), (110, 120), (120, 130), (100, 90), (90, 85), (90, 95)],
    )
    strategy = strat(
        schema,
        {
            "indicators": {"fast": {"type": "sma", "period": 2}, "slow": {"type": "sma", "period": 3}},
            "entry": {"left": "fast", "op": ">", "right": "slow"},
            "exit": {"left": "fast", "op": "<", "right": "slow"},
        },
    )
    result = engine.run_engine(bars, strategy, initial_cash=1000.0)
    assert result["fills"], "expected at least one entry"
    assert all(fill["index"] >= 1 for fill in result["fills"])
    # Never enter at the first bar's open.
    assert result["equity"][0] == 1000.0


def test_engine_rejects_bad_inputs(engine, models, schema):
    bars = mk_bars(models, [(100, 100), (101, 101), (102, 102)])
    strategy = schema.parse_strategy(document={"entry": {"always": True}})
    with pytest.raises(schema.StrategyError) as excinfo:
        engine.run_engine(bars[:1], strategy)
    assert excinfo.value.reason == "no_data"

    risk_off_strategy = schema.parse_strategy(
        document={"risk_off": {"symbol": "AGG"}, "entry": {"always": True}}
    )
    with pytest.raises(schema.StrategyError) as excinfo:
        engine.run_engine(bars, risk_off_strategy)
    assert "risk-off" in str(excinfo.value)

    with pytest.raises(schema.StrategyError) as excinfo:
        engine.run_engine(bars, strategy, eval_start=2)
    assert "at least two bars" in str(excinfo.value)

    with pytest.raises(schema.StrategyError) as excinfo:
        engine.run_engine(bars, strategy, initial_cash=0)
    assert excinfo.value.reason == "invalid_arguments"

    with pytest.raises(ValueError):
        engine.run_engine(bars, risk_off_strategy, risk_off_bars=bars[:2])


def test_metrics_summarize_on_synthetic_csv(engine, metrics, templates, schema):
    """Sanity: the synthetic CSV yields trades for ma_cross and coherent summary blocks."""
    data = submodule("data")
    fake_services = type("S", (), {"policy": None})()
    loaded = data.load_csv(fixture_path("synthetic_daily.csv"), fake_services)
    strategy = schema.parse_strategy(text=templates.MA_CROSS_YAML, name="ma_cross")
    result = engine.run_engine(
        loaded.bars, strategy, fees_bps=10.0, slippage_bps=5.0, initial_cash=10_000.0
    )
    assert len(result["trades"]) >= 2
    block, summary, warnings = metrics.summarize_engine(
        result, fees_bps=10.0, slippage_bps=5.0, initial_cash=10_000.0, risk_free_rate=0.04
    )
    assert block["trade_count"] == len(result["trades"])
    assert block["initial_equity"] == 10_000.0
    assert block["final_equity"] == pytest.approx(summary["final_equity"])
    assert 0.0 <= block["exposure"] <= 1.0
    assert block["max_drawdown"] >= 0.0
    assert block["total_fees"] > 0 and block["total_slippage"] > 0
    assert block["years"] == pytest.approx((result["dates"][-1] - result["dates"][0]) / (365.25 * 86400))
    assert any("few" in warning.lower() or "no trades" in warning.lower() for warning in warnings) or not warnings
