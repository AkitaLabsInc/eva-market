"""Tests for rule parsing and three-valued evaluation (rules.py)."""

from __future__ import annotations

import pytest

from conftest import submodule


@pytest.fixture(scope="module")
def rules():
    return submodule("rules")


KNOWN = frozenset({"sma_fast", "sma_slow", "rsi14", "open", "high", "low", "close", "volume"})


def parse(rules, node):
    return rules.parse_rule(node, KNOWN)


def test_parse_comparison_and_shorthand(rules):
    node = parse(rules, {"left": "sma_fast", "op": ">", "right": "sma_slow"})
    assert node.kind == "cmp" and node.op == ">"
    assert node.left.kind == "series" and node.left.name == "sma_fast"
    assert node.right.kind == "series" and node.right.name == "sma_slow"

    shorthand = parse(rules, {"indicator": "rsi14", "op": "<", "value": 30})
    assert shorthand.left.name == "rsi14"
    assert shorthand.right.kind == "number" and shorthand.right.number == 30.0

    const = parse(rules, {"left": 5, "op": "==", "right": {"const": 5}})
    assert const.left.kind == "number" and const.right.kind == "number"


def test_parse_combinators(rules):
    node = parse(
        rules,
        {
            "all": [
                {"cross_above": ["sma_fast", "sma_slow"]},
                {"not": {"left": "rsi14", "op": ">", "value": 80}},
            ]
        },
    )
    assert node.kind == "all" and len(node.children) == 2
    assert node.children[0].kind == "cross_above"
    assert node.children[1].kind == "not" and node.children[1].children[0].kind == "cmp"


@pytest.mark.parametrize(
    "node, fragment",
    [
        ({}, "non-empty mapping"),
        ([], "non-empty mapping"),
        ({"all": []}, "non-empty list"),
        ({"all": "x"}, "non-empty list"),
        ({"any": [{"always": True}], "not": {"always": True}}, "cannot be combined"),
        ({"not": {"always": True}, "always": True}, "cannot be combined"),
        ({"cross_above": ["sma_fast"]}, "exactly two operands"),
        ({"cross_below": ["sma_fast", "nope"]}, "unknown series"),
        ({"left": "sma_fast", "op": "~", "value": 1}, "'op' must be one of"),
        ({"left": "sma_fast", "value": 1}, "needs 'op'"),
        ({"op": ">", "value": 1}, "needs 'left'"),
        ({"left": "sma_fast", "indicator": "rsi14", "op": ">", "value": 1}, "not both"),
        ({"left": "sma_fast", "op": ">", "value": 1, "right": 2}, "not both"),
        ({"left": "sma_fast", "op": ">"}, "needs 'right'"),
        ({"left": True, "op": ">", "value": 1}, "boolean is not an operand"),
        ({"left": "sma_fast", "op": ">", "value": True}, "finite number"),
        ({"left": "sma_fast", "op": ">", "value": float("nan")}, "finite number"),
        ({"left": {"const": "x"}, "op": ">", "value": 1}, "const must be a finite number"),
        ({"left": {"other": 1}, "op": ">", "value": 1}, "const: number"),
        ({"left": "sma_fast", "op": ">", "value": 1, "extra": 2}, "unknown rule keys"),
        ({"always": 1}, "'always' must be true or false"),
    ],
)
def test_invalid_rules_raise(rules, node, fragment):
    with pytest.raises(rules.RuleError) as excinfo:
        parse(rules, node)
    assert fragment.lower() in str(excinfo.value).lower()


def test_rule_keywords_are_reserved_identifiers(rules):
    for keyword in rules.RULE_KEYWORDS:
        assert keyword in rules.RULE_KEYWORDS
    assert set(rules.PRICE_FIELDS) == {"open", "high", "low", "close", "volume"}


def test_comparisons(rules):
    values = {"close": 10.0, "sma_fast": 11.0, "rsi14": 25.0}
    prev = {"close": 9.0, "sma_fast": 10.0, "rsi14": 30.0}
    cases = [
        ({"left": "sma_fast", "op": ">", "right": "close"}, True),
        ({"left": "sma_fast", "op": ">=", "right": "close"}, True),
        ({"left": "close", "op": "<", "right": "sma_fast"}, True),
        ({"left": "close", "op": "<=", "right": "close"}, True),
        ({"left": "close", "op": "==", "right": 10}, True),
        ({"left": "close", "op": "!=", "right": 10}, False),
        ({"indicator": "rsi14", "op": "<", "value": 30}, True),
        ({"indicator": "rsi14", "op": ">", "value": 30}, False),
    ]
    for node, expected in cases:
        assert rules.evaluate_rule(parse(rules, node), values, prev) is expected


def test_cross_semantics(rules):
    above = parse(rules, {"cross_above": ["sma_fast", "sma_slow"]})
    below = parse(rules, {"cross_below": ["sma_fast", "sma_slow"]})
    # crossed from below/equal
    assert rules.evaluate_rule(above, {"sma_fast": 11, "sma_slow": 10}, {"sma_fast": 10, "sma_slow": 10}) is True
    assert rules.evaluate_rule(above, {"sma_fast": 11, "sma_slow": 10}, {"sma_fast": 9, "sma_slow": 10}) is True
    # already above: no repeat signal
    assert rules.evaluate_rule(above, {"sma_fast": 12, "sma_slow": 10}, {"sma_fast": 11, "sma_slow": 10}) is False
    # touching but not crossing
    assert rules.evaluate_rule(above, {"sma_fast": 10, "sma_slow": 10}, {"sma_fast": 9, "sma_slow": 10}) is False
    assert rules.evaluate_rule(below, {"sma_fast": 9, "sma_slow": 10}, {"sma_fast": 10, "sma_slow": 10}) is True
    assert rules.evaluate_rule(below, {"sma_fast": 11, "sma_slow": 10}, {"sma_fast": 9, "sma_slow": 10}) is False


def test_warmup_unknown_propagation(rules):
    values = {"sma_fast": None, "sma_slow": 10.0}
    prev = {"sma_fast": None, "sma_slow": 9.0}
    cmp_node = {"left": "sma_fast", "op": ">", "right": "sma_slow"}
    cmp_rule = parse(rules, cmp_node)
    assert rules.evaluate_rule(cmp_rule, values, prev) is None
    cross = parse(rules, {"cross_above": ["sma_fast", "sma_slow"]})
    assert rules.evaluate_rule(cross, values, prev) is None

    all_rule = parse(rules, {"all": [cmp_node]})
    assert rules.evaluate_rule(all_rule, values, prev) is None
    any_rule = parse(rules, {"any": [cmp_node]})
    assert rules.evaluate_rule(any_rule, values, prev) is None
    not_rule = parse(rules, {"not": cmp_node})
    assert rules.evaluate_rule(not_rule, values, prev) is None

    always_true = parse(rules, {"always": True})
    # False dominates unknown in all; True dominates unknown in any.
    assert rules.evaluate_rule(parse(rules, {"all": [cmp_node, {"always": False}]}), values, prev) is False
    assert rules.evaluate_rule(parse(rules, {"any": [cmp_node, {"always": True}]}), values, prev) is True
    # not(False) is True even when another operand is unknown.
    assert rules.evaluate_rule(parse(rules, {"not": {"always": False}}), values, prev) is True
    assert always_true.kind == "always"


def test_const_operand(rules):
    node = parse(rules, {"left": "close", "op": ">", "right": {"const": 5}})
    assert rules.evaluate_rule(node, {"close": 6}, {}) is True
    assert rules.evaluate_rule(node, {"close": 4}, {}) is False


def test_rule_series_names(rules):
    node = parse(
        rules,
        {
            "all": [
                {"left": "close", "op": ">", "right": "sma_fast"},
                {"cross_below": ["sma_fast", "sma_slow"]},
                {"indicator": "rsi14", "op": "<", "value": 30},
                {"not": {"left": "volume", "op": ">", "value": 1000}},
            ]
        },
    )
    assert rules.rule_series_names(node) == {"close", "sma_fast", "sma_slow", "rsi14", "volume"}
