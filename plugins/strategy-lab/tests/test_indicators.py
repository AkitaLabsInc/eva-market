"""Tests for the streaming indicators (indicators.py)."""

from __future__ import annotations

import pytest

from conftest import submodule


@pytest.fixture(scope="module")
def indicators():
    return submodule("indicators")


@pytest.fixture(scope="module")
def models():
    return submodule("models")


@pytest.fixture(scope="module")
def schema():
    return submodule("schema")


def make_bars(models, closes, *, spread=0.0):
    bars = []
    for index, close in enumerate(closes):
        bars.append(
            models.Bar(
                t=1_700_000_000 + index * 86400,
                open=close,
                high=close + spread,
                low=close - spread,
                close=close,
                volume=100.0,
            )
        )
    return bars


def feed(indicator, bars):
    return [indicator.update(bar) for bar in bars]


def test_schema_indicator_spec_required_bars(schema):
    assert schema.IndicatorSpec("x", "sma", 5, "close", "primary").required_bars == 5
    assert schema.IndicatorSpec("x", "ema", 5, "close", "primary").required_bars == 5
    assert schema.IndicatorSpec("x", "rsi", 5, "close", "primary").required_bars == 6
    assert schema.IndicatorSpec("x", "roc", 5, "close", "primary").required_bars == 6
    assert schema.IndicatorSpec("x", "atr", 5, "close", "primary").required_bars == 5


def test_sma(indicators, models, schema):
    spec = schema.IndicatorSpec("sma3", "sma", 3, "close", "primary")
    ind = indicators.create_indicator(spec)
    assert ind.required_bars == 3
    out = feed(ind, make_bars(models, [1, 2, 3, 4, 5]))
    assert out[:2] == [None, None]
    assert out[2:] == [pytest.approx(2.0), pytest.approx(3.0), pytest.approx(4.0)]


def test_sma_uses_source_field(indicators, models, schema):
    spec = schema.IndicatorSpec("sma_high", "sma", 2, "high", "primary")
    bars = [
        models.Bar(1, 10, 12, 9, 11, 1),
        models.Bar(2, 11, 16, 10, 15, 1),
        models.Bar(3, 15, 20, 14, 19, 1),
    ]
    out = feed(indicators.create_indicator(spec), bars)
    assert out == [None, pytest.approx(14.0), pytest.approx(18.0)]


def test_ema_seeds_with_sma_and_recurses(indicators, models, schema):
    spec = schema.IndicatorSpec("ema3", "ema", 3, "close", "primary")
    out = feed(indicators.create_indicator(spec), make_bars(models, [1, 2, 3, 4, 5, 6]))
    # seed = mean(1,2,3) = 2; k = 0.5 -> 3.0, 4.0, 5.0
    assert out[:2] == [None, None]
    assert out[2:] == [pytest.approx(2.0), pytest.approx(3.0), pytest.approx(4.0), pytest.approx(5.0)]


def test_rsi_wilder_values(indicators, models, schema):
    spec = schema.IndicatorSpec("rsi2", "rsi", 2, "close", "primary")
    out = feed(indicators.create_indicator(spec), make_bars(models, [10, 11, 10, 11, 12]))
    assert out[0] is None and out[1] is None
    assert out[2] == pytest.approx(50.0)
    assert out[3] == pytest.approx(75.0)
    assert out[4] == pytest.approx(87.5)


def test_rsi_edge_cases(indicators, models, schema):
    spec = schema.IndicatorSpec("rsi2", "rsi", 2, "close", "primary")
    rising = feed(indicators.create_indicator(spec), make_bars(models, [1, 2, 3, 4]))
    assert rising[-1] == pytest.approx(100.0)
    falling = feed(indicators.create_indicator(spec), make_bars(models, [4, 3, 2, 1]))
    assert falling[-1] == pytest.approx(0.0)
    flat = feed(indicators.create_indicator(spec), make_bars(models, [5, 5, 5, 5]))
    assert flat[-1] == pytest.approx(50.0)


def test_roc(indicators, models, schema):
    spec = schema.IndicatorSpec("roc2", "roc", 2, "close", "primary")
    ind = indicators.create_indicator(spec)
    assert ind.required_bars == 3
    out = feed(ind, make_bars(models, [100, 110, 121, 100]))
    assert out[:2] == [None, None]
    assert out[2] == pytest.approx(0.21)
    assert out[3] == pytest.approx(100 / 110 - 1.0)


def test_roc_zero_base_is_unknown(indicators, models, schema):
    spec = schema.IndicatorSpec("roc1", "roc", 1, "close", "primary")
    out = feed(indicators.create_indicator(spec), make_bars(models, [0, 10, 20]))
    assert out[1] is None
    assert out[2] == pytest.approx(1.0)


def test_atr_wilder(indicators, models, schema):
    spec = schema.IndicatorSpec("atr2", "atr", 2, "close", "primary")
    bars = [
        models.Bar(1, 9, 10, 8, 9, 1),
        models.Bar(2, 9, 12, 9, 10, 1),
        models.Bar(3, 10, 11, 10, 10.5, 1),
    ]
    out = feed(indicators.create_indicator(spec), bars)
    # TR1 = 2; TR2 = max(3, |12-9|=3, |9-9|=0) = 3 -> ATR = 2.5
    # TR3 = max(1, |11-10|=1, |10-10|=0) = 1 -> ATR = (2.5*1 + 1)/2 = 1.75
    assert out[0] is None
    assert out[1] == pytest.approx(2.5)
    assert out[2] == pytest.approx(1.75)


def test_indicators_are_causal_prefix_only(indicators, models, schema):
    """Feeding a prefix must give exactly the same values as the full series' prefix."""
    closes = [100 + 5 * ((index * 7) % 11) - 2 * ((index * 3) % 5) for index in range(60)]
    bars = make_bars(models, closes, spread=1.0)
    specs = [
        schema.IndicatorSpec("sma", "sma", 5, "close", "primary"),
        schema.IndicatorSpec("ema", "ema", 5, "close", "primary"),
        schema.IndicatorSpec("rsi", "rsi", 6, "close", "primary"),
        schema.IndicatorSpec("roc", "roc", 4, "close", "primary"),
        schema.IndicatorSpec("atr", "atr", 4, "close", "primary"),
    ]
    for spec in specs:
        full = feed(indicators.create_indicator(spec), bars)
        for cut in (1, 5, 17, 40):
            prefix = feed(indicators.create_indicator(spec), bars[:cut])
            assert prefix == full[:cut], f"{spec.type} prefix mismatch at {cut}"


def test_unknown_indicator_type_raises(indicators, schema):
    spec = schema.IndicatorSpec("x", "sma", 3, "close", "primary")
    bogus = type(spec)("x", "bogus", 3, "close", "primary")
    with pytest.raises(ValueError):
        indicators.create_indicator(bogus)
