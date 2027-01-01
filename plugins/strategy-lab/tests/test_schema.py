"""Tests for the strategy schema parser and validator (schema.py + rules.py)."""

from __future__ import annotations

import pytest

from conftest import submodule

VALID_YAML = """\
version: 1
name: test_strategy
description: A test strategy
indicators:
  fast: {type: sma, period: 10}
  slow: {type: sma, period: 30}
  rsi14: {type: rsi, period: 14}
entry:
  all:
    - {cross_above: [fast, slow]}
    - {indicator: rsi14, op: "<", value: 70}
exit: {cross_below: [fast, slow]}
risk:
  stop_loss_pct: 0.08
  take_profit_pct: 0.25
"""


@pytest.fixture(scope="module")
def schema():
    return submodule("schema")


@pytest.fixture(scope="module")
def rules():
    return submodule("rules")


@pytest.fixture(scope="module")
def templates():
    return submodule("templates")


def test_templates_all_validate(schema, templates):
    names = [item["name"] for item in templates.TEMPLATES]
    assert names == ["buy_hold", "ma_cross", "ma_trend", "rsi_mean_reversion", "dual_momentum"]
    for item in templates.TEMPLATES:
        parsed = schema.parse_strategy(text=item["yaml"], name=item["name"])
        assert parsed.name == item["name"]
        summary = schema.strategy_summary(parsed)
        assert summary["name"] == item["name"]
        assert summary["warmup_bars"] == parsed.warmup_bars


def test_template_shapes(schema, templates):
    buy_hold = schema.parse_strategy(text=templates.BUY_HOLD_YAML)
    assert buy_hold.warmup_bars == 0
    assert buy_hold.indicators == {}
    assert buy_hold.exit is None
    assert buy_hold.entry.kind == "always" and buy_hold.entry.flag is True

    ma_cross = schema.parse_strategy(text=templates.MA_CROSS_YAML)
    assert ma_cross.indicators["fast"].period == 20
    assert ma_cross.indicators["slow"].period == 50
    assert ma_cross.entry.kind == "cross_above"
    assert ma_cross.exit is not None and ma_cross.exit.kind == "cross_below"
    assert ma_cross.warmup_bars == 50

    ma_trend = schema.parse_strategy(text=templates.MA_TREND_YAML)
    assert ma_trend.warmup_bars == 200

    rsi = schema.parse_strategy(text=templates.RSI_MEAN_REVERSION_YAML)
    assert rsi.indicators["rsi14"].type == "rsi"
    assert rsi.risk.stop_loss_pct == 0.10
    assert rsi.risk.take_profit_pct is None
    assert rsi.warmup_bars == 15

    dual = schema.parse_strategy(text=templates.DUAL_MOMENTUM_YAML)
    assert dual.risk_off is not None and dual.risk_off.symbol == "AGG"
    assert dual.indicators["roc_risk_off"].on == "risk_off"
    assert dual.risk_off.entry.kind == "cmp"
    assert dual.risk_off.exit is not None
    assert dual.warmup_bars == 127


def test_valid_strategy_parses(schema):
    parsed = schema.parse_strategy(text=VALID_YAML)
    assert parsed.name == "test_strategy"
    assert parsed.description == "A test strategy"
    assert list(parsed.indicators) == ["fast", "slow", "rsi14"]
    assert parsed.indicators["fast"].source == "close"
    assert parsed.risk.stop_loss_pct == 0.08
    assert parsed.risk.take_profit_pct == 0.25
    assert parsed.risk.enabled is True
    assert parsed.entry.kind == "all"
    assert [child.kind for child in parsed.entry.children] == ["cross_above", "cmp"]
    assert parsed.yaml == VALID_YAML
    assert parsed.raw["entry"]["all"][0] == {"cross_above": ["fast", "slow"]}


def test_parse_from_document(schema):
    parsed = schema.parse_strategy(document={"entry": {"always": True}})
    assert parsed.name is None
    assert parsed.entry.kind == "always"
    assert parsed.risk.enabled is False
    assert parsed.risk_off is None


def test_name_argument_must_match_yaml_name(schema):
    with pytest.raises(schema.StrategyError) as excinfo:
        schema.parse_strategy(text=VALID_YAML, name="other_name")
    assert "does not match" in str(excinfo.value)


@pytest.mark.parametrize(
    "yaml_text, fragment",
    [
        ("version: 2\nentry: {always: true}\n", "'version' must be 1"),
        ("indicators: {}\n", "needs an 'entry'"),
        ("entry: {always: true}\nbogus: 1\n", "unknown top-level keys"),
        ("entry: {always: true}\nindicators: {x: {type: bollinger, period: 5}}\n", "'type' must be one of"),
        ("entry: {always: true}\nindicators: {x: {type: sma}}\n", "'period' must be a whole number"),
        ("entry: {always: true}\nindicators: {x: {type: sma, period: 0}}\n", "between 1 and 5000"),
        ("entry: {always: true}\nindicators: {x: {type: sma, period: 5001}}\n", "between 1 and 5000"),
        ("entry: {always: true}\nindicators: {x: {type: sma, period: 5, source: vwap}}\n", "'source' must be one of"),
        ("entry: {always: true}\nindicators: {x: {type: atr, period: 5, source: close}}\n", "does not take 'source'"),
        ("entry: {always: true}\nindicators: {x: {type: sma, period: 5, on: risk_off}}\n", "no 'risk_off' block"),
        ("entry: {always: true}\nindicators: {close: {type: sma, period: 5}}\n", "reserved"),
        ("entry: {always: true}\nindicators: {'9x': {type: sma, period: 5}}\n", "indicator id"),
        ("entry: {always: true}\nindicators: {x: {type: sma, period: 5, extra: 1}}\n", "unknown keys"),
        ("entry: {always: true}\nrisk: {stop_loss_pct: 0}\n", "greater than 0"),
        ("entry: {always: true}\nrisk: {stop_loss_pct: 1.5}\n", "at most 1"),
        ("entry: {always: true}\nrisk: {take_profit_pct: -0.1}\n", "greater than 0"),
        ("entry: {always: true}\nrisk: {unknown: 0.1}\n", "unknown keys"),
        ("entry: {always: true}\nrisk: {}\n", "at least one"),
        ("entry: {always: true}\nrisk_off: {entry: {always: true}}\n", "needs a 'symbol'"),
        ("entry: {always: true}\nrisk_off: {symbol: 'not a ticker!'}\n", "ticker or pair"),
        ("entry: {op: '>', value: 1}\n", "needs 'left'"),
        ("entry: {left: sma9, op: '>', value: 1}\n", "unknown series 'sma9'"),
        ("entry: {left: close, op: '>'} \n", "needs 'right'"),
        ("entry: {left: close, op: '=>', value: 1}\n", "'op' must be one of"),
        ("entry: {all: []}\n", "non-empty list"),
        ("entry: {always: true, not: {always: true}}\n", "cannot be combined"),
        ("entry: {cross_above: [close]}\n", "exactly two operands"),
        ("entry: {always: 'yes'}\n", "'always' must be true or false"),
        ("entry: {left: close, op: '>', value: true}\n", "'value' must be a finite number"),
        ("entry: {left: close, op: '>', right: close, value: 1}\n", "not both"),
        ("entry: {always: true}\nname: 'bad name!'\n", "letters, digits"),
        ("entry: [1, 2]\n", "non-empty mapping"),
    ],
)
def test_invalid_strategies_are_rejected(schema, yaml_text, fragment):
    with pytest.raises(schema.StrategyError) as excinfo:
        schema.parse_strategy(text=yaml_text)
    assert excinfo.value.reason == "invalid_strategy"
    assert fragment.lower() in str(excinfo.value).lower()


def test_yaml_syntax_error_is_wrapped(schema):
    with pytest.raises(schema.StrategyError) as excinfo:
        schema.parse_strategy(text="entry:\n\t- {always: true}\n")
    assert excinfo.value.reason == "invalid_strategy"
    assert "invalid strategy YAML" in str(excinfo.value)


def test_oversized_yaml_rejected(schema):
    with pytest.raises(schema.StrategyError) as excinfo:
        schema.parse_strategy(text="entry: {always: true}\n#" + "x" * 25000)
    assert "too large" in str(excinfo.value)


def test_rule_depth_limit(schema):
    node = {"always": True}
    for _ in range(12):
        node = {"not": node}
    with pytest.raises(schema.StrategyError) as excinfo:
        schema.parse_strategy(document={"entry": node})
    assert "nested too deeply" in str(excinfo.value)


def test_operand_const_and_price_fields(schema):
    parsed = schema.parse_strategy(
        document={
            "indicators": {"ema9": {"type": "ema", "period": 9}},
            "entry": {"left": "close", "op": ">", "right": {"const": 10}},
            "exit": {"left": "ema9", "op": "<", "right": "open"},
        }
    )
    entry = parsed.entry
    assert entry.left.kind == "series" and entry.left.name == "close"
    assert entry.right.kind == "number" and entry.right.number == 10.0
    assert parsed.exit.left.name == "ema9"


def test_risk_off_rules_use_risk_off_indicators(schema):
    parsed = schema.parse_strategy(
        document={
            "risk_off": {
                "symbol": "eth-usd",
                "entry": {"left": "ro_mom", "op": ">", "value": 0},
                "exit": {"left": "ro_mom", "op": "<=", "value": 0},
            },
            "indicators": {"ro_mom": {"type": "roc", "period": 20, "on": "risk_off"}},
            "entry": {"always": True},
        }
    )
    assert parsed.risk_off.symbol == "ETH-USD"
    assert parsed.risk_off.entry.left.name == "ro_mom"
    assert parsed.risk_off.exit.op == "<="


def test_risk_off_default_entry_is_always(schema):
    parsed = schema.parse_strategy(
        document={"risk_off": {"symbol": "AGG"}, "entry": {"always": True}}
    )
    assert parsed.risk_off.entry.kind == "always" and parsed.risk_off.entry.flag is True
    assert parsed.risk_off.exit is None


def test_from_risk_off_rules_consistency(schema):
    # risk_off without indicators is legal (the default always-true entry rule).
    parsed = schema.parse_strategy(document={"risk_off": {"symbol": "AGG"}, "entry": {"always": True}})
    assert parsed.risk_off is not None


def test_schema_document_mentions_all_rule_forms(schema):
    doc = schema.schema_document()
    assert doc["version"] == 1
    assert set(doc["rules"]) >= {"all", "any", "not", "always", "cross_above", "cross_below", "compare", "compare_value"}
    assert set(doc["indicators"]["types"]) == {"sma", "ema", "rsi", "roc", "atr"}
    assert doc["example"].startswith("version: 1")
    # The documented example must itself parse.
    schema.parse_strategy(text=doc["example"])


def test_rule_series_names_collects_operands(schema, rules):
    parsed = schema.parse_strategy(text=VALID_YAML)
    names = rules.rule_series_names(parsed.entry)
    assert names == {"fast", "slow", "rsi14"}
