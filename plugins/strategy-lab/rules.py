"""Rule AST for Strategy Lab: parse, validate and evaluate closed-bar conditions.

Every condition is a mapping in one of these forms (see ``strategy_list`` for the
documented schema):

* ``{all: [rule, ...]}`` / ``{any: [rule, ...]}`` / ``{not: rule}``
* ``{always: true}`` or ``{always: false}``
* ``{cross_above: [left, right]}`` / ``{cross_below: [left, right]}``
* ``{left: operand, op: ">", right: operand}`` (``op`` is one of ``> >= < <= == !=``)
* ``{indicator: rsi14, op: "<", value: 30}`` (shorthand for ``left`` + numeric ``value``)

An operand is a number, a series name (one of the price fields ``open``, ``high``,
``low``, ``close``, ``volume`` or a declared indicator id), or ``{const: number}``.

Evaluation is three-valued (True / False / None): when an operand is not yet
available (indicator warm-up) or was zero-denominated, the comparison is *unknown*
rather than false, and a rule only fires on a definite True. That is what keeps a
strategy from trading before its indicators exist.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping

PRICE_FIELDS = ("open", "high", "low", "close", "volume")
OPS = (">", ">=", "<", "<=", "==", "!=")
RULE_KEYWORDS = (
    "all",
    "any",
    "not",
    "always",
    "cross_above",
    "cross_below",
    "left",
    "right",
    "op",
    "value",
    "indicator",
    "const",
)
MAX_DEPTH = 8
MAX_BRANCHES = 16


class RuleError(ValueError):
    """Invalid rule node; the strategy parser maps it to ``invalid_strategy``."""


@dataclass(frozen=True, slots=True)
class Operand:
    kind: str  # "number" | "series"
    number: float | None = None
    name: str | None = None


@dataclass(frozen=True, slots=True)
class Rule:
    kind: str  # all | any | not | always | cmp | cross_above | cross_below
    children: tuple["Rule", ...] = ()
    left: Operand | None = None
    right: Operand | None = None
    op: str | None = None
    flag: bool | None = None


def _operand(raw: Any, known: frozenset[str], where: str) -> Operand:
    if isinstance(raw, bool):
        raise RuleError(f"{where}: a boolean is not an operand")
    if isinstance(raw, (int, float)):
        number = float(raw)
        if not math.isfinite(number):
            raise RuleError(f"{where}: numbers must be finite")
        return Operand(kind="number", number=number)
    if isinstance(raw, str):
        name = raw.strip()
        if name in known:
            return Operand(kind="series", name=name)
        price_list = ", ".join(PRICE_FIELDS)
        raise RuleError(
            f"{where}: unknown series '{raw}' (use a price field ({price_list}) or a declared indicator id)"
        )
    if isinstance(raw, dict):
        if set(raw) == {"const"}:
            value = raw["const"]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise RuleError(f"{where}.const must be a finite number")
            return Operand(kind="number", number=float(value))
        raise RuleError(f"{where}: a mapping operand must be {{const: number}}")
    raise RuleError(f"{where}: operand must be a number, a series name or {{const: number}}")


def parse_rule(node: Any, known: frozenset[str], *, depth: int = 0) -> Rule:
    """Validate one rule mapping and return its AST node."""
    if not isinstance(node, dict) or not node:
        raise RuleError("a rule must be a non-empty mapping")
    if depth >= MAX_DEPTH:
        raise RuleError(f"rules are nested too deeply (max {MAX_DEPTH} levels)")
    keys = set(node)

    if "all" in keys or "any" in keys:
        key = "all" if "all" in keys else "any"
        if keys != {key}:
            raise RuleError(f"'{key}' cannot be combined with other keys")
        children = node[key]
        if not isinstance(children, list) or not children:
            raise RuleError(f"'{key}' must be a non-empty list of rules")
        if len(children) > MAX_BRANCHES:
            raise RuleError(f"'{key}' accepts at most {MAX_BRANCHES} child rules")
        return Rule(
            kind=key,
            children=tuple(parse_rule(child, known, depth=depth + 1) for child in children),
        )

    if "not" in keys:
        if keys != {"not"}:
            raise RuleError("'not' cannot be combined with other keys")
        return Rule(kind="not", children=(parse_rule(node["not"], known, depth=depth + 1),))

    if "always" in keys:
        if keys != {"always"}:
            raise RuleError("'always' cannot be combined with other keys")
        flag = node["always"]
        if not isinstance(flag, bool):
            raise RuleError("'always' must be true or false")
        return Rule(kind="always", flag=flag)

    for cross in ("cross_above", "cross_below"):
        if cross in keys:
            if keys != {cross}:
                raise RuleError(f"'{cross}' cannot be combined with other keys")
            pair = node[cross]
            if not isinstance(pair, list) or len(pair) != 2:
                raise RuleError(f"'{cross}' must be a list of exactly two operands: [left, right]")
            return Rule(
                kind=cross,
                left=_operand(pair[0], known, f"{cross}[0]"),
                right=_operand(pair[1], known, f"{cross}[1]"),
            )

    allowed = {"left", "indicator", "op", "right", "value"}
    unknown = keys - allowed
    if unknown:
        raise RuleError(f"unknown rule keys: {', '.join(sorted(unknown))}")
    if "op" not in keys:
        raise RuleError("a comparison rule needs 'op' (one of > >= < <= == !=)")
    op = node["op"]
    if op not in OPS:
        raise RuleError(f"'op' must be one of {' '.join(OPS)}")
    if "left" in keys and "indicator" in keys:
        raise RuleError("use 'left' or 'indicator', not both")
    if "left" not in keys and "indicator" not in keys:
        raise RuleError("a comparison rule needs 'left' (operand) or 'indicator' (series name)")
    left = _operand(node["left"] if "left" in keys else node["indicator"], known, "left")
    if "right" in keys and "value" in keys:
        raise RuleError("use 'right' or 'value', not both")
    if "right" in keys:
        right = _operand(node["right"], known, "right")
    elif "value" in keys:
        value = node["value"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise RuleError("'value' must be a finite number")
        right = Operand(kind="number", number=float(value))
    else:
        raise RuleError("a comparison rule needs 'right' (operand) or 'value' (number)")
    return Rule(kind="cmp", left=left, right=right, op=op)


def _value(operand: Operand | None, values: Mapping[str, float | None]) -> float | None:
    if operand is None:
        return None
    if operand.kind == "number":
        return operand.number
    raw = values.get(operand.name) if operand.name is not None else None
    if raw is None:
        return None
    return float(raw)


def evaluate_rule(
    rule: Rule,
    values: Mapping[str, float | None],
    prev_values: Mapping[str, float | None],
) -> bool | None:
    """Evaluate a rule at one closed bar; ``None`` means "unknown yet"."""
    kind = rule.kind
    if kind == "always":
        return bool(rule.flag)
    if kind == "cmp":
        left = _value(rule.left, values)
        right = _value(rule.right, values)
        if left is None or right is None:
            return None
        op = rule.op
        if op == ">":
            return left > right
        if op == ">=":
            return left >= right
        if op == "<":
            return left < right
        if op == "<=":
            return left <= right
        if op == "==":
            return left == right
        if op == "!=":
            return left != right
        return None
    if kind in ("cross_above", "cross_below"):
        left = _value(rule.left, values)
        right = _value(rule.right, values)
        prev_left = _value(rule.left, prev_values)
        prev_right = _value(rule.right, prev_values)
        if left is None or right is None or prev_left is None or prev_right is None:
            return None
        if kind == "cross_above":
            return prev_left <= prev_right and left > right
        return prev_left >= prev_right and left < right
    if kind == "not":
        inner = evaluate_rule(rule.children[0], values, prev_values)
        return None if inner is None else (not inner)
    if kind == "all":
        unknown = False
        for child in rule.children:
            outcome = evaluate_rule(child, values, prev_values)
            if outcome is False:
                return False
            if outcome is None:
                unknown = True
        return None if unknown else True
    if kind == "any":
        unknown = False
        for child in rule.children:
            outcome = evaluate_rule(child, values, prev_values)
            if outcome is True:
                return True
            if outcome is None:
                unknown = True
        return None if unknown else False
    return None


def rule_series_names(rule: Rule) -> set[str]:
    """All series names referenced by a rule (for validation and documentation)."""
    names: set[str] = set()
    if rule.left is not None and rule.left.kind == "series" and rule.left.name:
        names.add(rule.left.name)
    if rule.right is not None and rule.right.kind == "series" and rule.right.name:
        names.add(rule.right.name)
    for child in rule.children:
        names |= rule_series_names(child)
    return names
