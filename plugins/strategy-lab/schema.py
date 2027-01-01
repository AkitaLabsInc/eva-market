"""Strategy Lab strategy schema: parse, validate and describe YAML rule strategies.

A strategy document is a small YAML mapping:

```yaml
version: 1                     # optional, must be 1
name: ma_cross                 # optional
description: ...               # optional
indicators:                    # optional mapping of id -> {type, period, source, on}
  fast: {type: sma, period: 20}
  slow: {type: sma, period: 50}
entry: {cross_above: [fast, slow]}   # required rule (see rules.py)
exit: {cross_below: [fast, slow]}    # optional rule (absent = hold until a risk rule/end)
risk:                          # optional overlay, applied while holding the primary asset
  stop_loss_pct: 0.08
  take_profit_pct: 0.25
  trailing_stop_pct: 0.10
risk_off:                      # optional defensive asset ("cash" when its entry is false)
  symbol: AGG
  entry: {always: true}        # optional rule evaluated when not holding the primary asset
  exit: {left: risk_off_mom, op: "<=", value: 0}   # optional
```
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any, Mapping

from .errors import StrategyError
from .models import finite_number
from .rules import (
    MAX_BRANCHES,
    MAX_DEPTH,
    OPS,
    PRICE_FIELDS,
    RULE_KEYWORDS,
    Rule,
    RuleError,
    parse_rule,
    rule_series_names,
)
from .yaml_dsl import YamlDslError, parse_yaml

INDICATOR_TYPES = ("sma", "ema", "rsi", "roc", "atr")
SOURCES = ("open", "high", "low", "close", "volume")
ON_VALUES = ("primary", "risk_off")
TOP_LEVEL_KEYS = ("version", "name", "description", "indicators", "entry", "exit", "risk", "risk_off")
RISK_KEYS = ("stop_loss_pct", "take_profit_pct", "trailing_stop_pct")
INDICATOR_KEYS = ("type", "period", "source", "on")
RISK_OFF_KEYS = ("symbol", "entry", "exit")

MAX_INDICATORS = 24
MAX_YAML_CHARS = 20000
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}$")
SYMBOL_RE = re.compile(r"^[A-Za-z0-9.^=_-]{1,24}$")

_RESERVED_IDS = frozenset(PRICE_FIELDS) | frozenset(RULE_KEYWORDS)

#: Bars an indicator needs before its first value (at that bar's close).
REQUIRED_BARS = {
    "sma": lambda period: period,
    "ema": lambda period: period,
    "rsi": lambda period: period + 1,
    "roc": lambda period: period + 1,
    "atr": lambda period: period,
}


@dataclass(frozen=True, slots=True)
class IndicatorSpec:
    id: str
    type: str
    period: int
    source: str
    on: str  # "primary" | "risk_off"

    @property
    def required_bars(self) -> int:
        return REQUIRED_BARS[self.type](self.period)


@dataclass(frozen=True, slots=True)
class RiskOffSpec:
    symbol: str
    entry: Rule
    exit: Rule | None


@dataclass(frozen=True, slots=True)
class RiskSpec:
    stop_loss_pct: float | None = None
    take_profit_pct: float | None = None
    trailing_stop_pct: float | None = None

    @property
    def enabled(self) -> bool:
        return any(value is not None for value in (self.stop_loss_pct, self.take_profit_pct, self.trailing_stop_pct))


@dataclass(frozen=True, slots=True)
class Strategy:
    name: str | None
    description: str | None
    version: int
    indicators: Mapping[str, IndicatorSpec]
    entry: Rule
    exit: Rule | None
    risk: RiskSpec
    risk_off: RiskOffSpec | None
    raw: dict[str, Any] = field(repr=False)
    yaml: str | None = field(default=None, repr=False)

    @property
    def warmup_bars(self) -> int:
        return max((spec.required_bars for spec in self.indicators.values()), default=0)


def _fail(message: str) -> StrategyError:
    return StrategyError(message, reason="invalid_strategy")


def _mapping(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _fail(f"{where} must be a mapping")
    return value


def _parse_indicators(raw: Any, has_risk_off: bool) -> dict[str, IndicatorSpec]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise _fail("'indicators' must be a mapping of indicator id -> {type, period, source, on}")
    if len(raw) > MAX_INDICATORS:
        raise _fail(f"'indicators' accepts at most {MAX_INDICATORS} indicators")
    specs: dict[str, IndicatorSpec] = {}
    for raw_id, raw_spec in raw.items():
        ind_id = str(raw_id)
        if not ID_RE.match(ind_id):
            raise _fail(
                f"indicator id '{ind_id}' must start with a letter or '_' and contain only letters, digits and '_' (max 32)"
            )
        if ind_id in _RESERVED_IDS:
            raise _fail(f"indicator id '{ind_id}' is reserved (price fields and rule keywords cannot be ids)")
        spec = _mapping(raw_spec, f"indicator '{ind_id}'")
        unknown = set(spec) - set(INDICATOR_KEYS)
        if unknown:
            raise _fail(f"indicator '{ind_id}': unknown keys {', '.join(sorted(unknown))}")
        kind = spec.get("type")
        if not isinstance(kind, str) or kind not in INDICATOR_TYPES:
            raise _fail(f"indicator '{ind_id}': 'type' must be one of {', '.join(INDICATOR_TYPES)}")
        period = spec.get("period")
        if isinstance(period, bool) or not isinstance(period, int):
            raise _fail(f"indicator '{ind_id}': 'period' must be a whole number")
        if period < 1 or period > 5000:
            raise _fail(f"indicator '{ind_id}': 'period' must be between 1 and 5000")
        source = spec.get("source", "close")
        if source is None:
            source = "close"
        if not isinstance(source, str) or source not in SOURCES:
            raise _fail(f"indicator '{ind_id}': 'source' must be one of {', '.join(SOURCES)}")
        if kind == "atr" and "source" in spec:
            raise _fail(f"indicator '{ind_id}': atr uses open/high/low/close directly and does not take 'source'")
        on = spec.get("on", "primary")
        if on is None:
            on = "primary"
        if on not in ON_VALUES:
            raise _fail(f"indicator '{ind_id}': 'on' must be 'primary' or 'risk_off'")
        if on == "risk_off" and not has_risk_off:
            raise _fail(
                f"indicator '{ind_id}' is computed on the risk_off series, but the strategy has no 'risk_off' block"
            )
        specs[ind_id] = IndicatorSpec(id=ind_id, type=kind, period=period, source=source, on=on)
    return specs


def _parse_risk(raw: Any) -> RiskSpec:
    if raw is None:
        return RiskSpec()
    risk = _mapping(raw, "'risk'")
    unknown = set(risk) - set(RISK_KEYS)
    if unknown:
        raise _fail(f"'risk': unknown keys {', '.join(sorted(unknown))}")
    if not risk:
        raise _fail(f"'risk' must set at least one of {', '.join(RISK_KEYS)}")
    values: dict[str, float | None] = {}
    for key in RISK_KEYS:
        if key not in risk or risk[key] is None:
            values[key] = None
            continue
        number = finite_number(risk[key])
        if number is None:
            raise _fail(f"'risk.{key}' must be a finite number")
        if key in ("stop_loss_pct", "trailing_stop_pct"):
            if not 0 < number <= 1:
                raise _fail(f"'risk.{key}' must be a fraction greater than 0 and at most 1 (0.08 = 8%)")
        elif not 0 < number <= 100:
            raise _fail("'risk.take_profit_pct' must be a fraction greater than 0 (0.25 = 25%)")
        values[key] = number
    return RiskSpec(**values)


def parse_strategy(
    *,
    text: str | None = None,
    document: Mapping[str, Any] | None = None,
    name: str | None = None,
) -> Strategy:
    """Parse and validate a strategy YAML document (or an already-parsed mapping)."""
    if text is not None and document is not None:
        raise StrategyError("provide YAML text or a parsed document, not both", reason="invalid_arguments")
    if text is not None:
        if not isinstance(text, str):
            raise _fail("strategy YAML must be text")
        if len(text) > MAX_YAML_CHARS:
            raise _fail(f"strategy YAML is too large (max {MAX_YAML_CHARS} characters)")
        try:
            parsed = parse_yaml(text)
        except YamlDslError as exc:
            raise _fail(f"invalid strategy YAML: {exc}") from exc
    elif document is not None:
        parsed = document
    else:
        raise StrategyError("a strategy name, YAML document or saved name is required", reason="invalid_arguments")
    doc = _mapping(parsed, "the strategy document")
    unknown = set(doc) - set(TOP_LEVEL_KEYS)
    if unknown:
        raise _fail(
            f"unknown top-level keys: {', '.join(sorted(unknown))} (allowed: {', '.join(TOP_LEVEL_KEYS)})"
        )

    version = doc.get("version", 1)
    if isinstance(version, bool) or not isinstance(version, int) or version != 1:
        raise _fail("'version' must be 1")

    doc_name = doc.get("name")
    if doc_name is not None:
        if not isinstance(doc_name, str) or not NAME_RE.match(doc_name):
            raise _fail("'name' must be 1-64 characters of letters, digits, '_' or '-' and start alphanumeric")
    if name is not None and doc_name is not None and doc_name != name:
        raise _fail(f"name in YAML '{doc_name}' does not match the requested name '{name}'")

    description = doc.get("description")
    if description is not None:
        if not isinstance(description, str):
            raise _fail("'description' must be text")
        description = description.strip()[:500] or None

    raw_risk_off = doc.get("risk_off")
    if raw_risk_off is not None:
        lookahead = _mapping(raw_risk_off, "'risk_off'")
        if "symbol" not in lookahead:
            raise _fail("'risk_off' needs a 'symbol'")
        lookahead_unknown = set(lookahead) - set(RISK_OFF_KEYS)
        if lookahead_unknown:
            raise _fail(f"'risk_off': unknown keys {', '.join(sorted(lookahead_unknown))}")
    else:
        lookahead = None

    indicators = _parse_indicators(doc.get("indicators"), has_risk_off=lookahead is not None)
    known = frozenset(PRICE_FIELDS) | frozenset(indicators)

    risk_off: RiskOffSpec | None = None
    if lookahead is not None:
        symbol_raw = lookahead.get("symbol")
        if not isinstance(symbol_raw, str) or not SYMBOL_RE.match(symbol_raw.strip()):
            raise _fail("'risk_off.symbol' must be a ticker or pair such as AGG, SPY or ETH-USD")
        symbol = symbol_raw.strip().upper()
        if lookahead.get("entry") is None:
            entry = Rule(kind="always", flag=True)
        else:
            try:
                entry = parse_rule(lookahead["entry"], known)
            except RuleError as exc:
                raise _fail(f"risk_off.entry: {exc}") from exc
        exit_rule: Rule | None = None
        if lookahead.get("exit") is not None:
            try:
                exit_rule = parse_rule(lookahead["exit"], known)
            except RuleError as exc:
                raise _fail(f"risk_off.exit: {exc}") from exc
        risk_off = RiskOffSpec(symbol=symbol, entry=entry, exit=exit_rule)

    if "entry" not in doc or doc.get("entry") is None:
        raise _fail("the strategy needs an 'entry' rule (use {always: true} for a buy-and-hold baseline)")
    try:
        entry_rule = parse_rule(doc["entry"], known)
    except RuleError as exc:
        raise _fail(f"entry: {exc}") from exc

    exit_rule = None
    if doc.get("exit") is not None:
        try:
            exit_rule = parse_rule(doc["exit"], known)
        except RuleError as exc:
            raise _fail(f"exit: {exc}") from exc

    risk = _parse_risk(doc.get("risk"))

    # Guard against a rule that references an indicator on a series that cannot exist.
    referenced: set[str] = set(rule_series_names(entry_rule))
    if exit_rule is not None:
        referenced |= rule_series_names(exit_rule)
    if risk_off is not None:
        referenced |= rule_series_names(risk_off.entry)
        if risk_off.exit is not None:
            referenced |= rule_series_names(risk_off.exit)
    missing = {ref for ref in referenced if ref not in known and ref not in PRICE_FIELDS}
    if missing:  # pragma: no cover - parse_rule already rejects unknown series
        raise _fail(f"rules reference unknown series: {', '.join(sorted(missing))}")

    raw_copy = copy.deepcopy(doc)
    return Strategy(
        name=name if name is not None else doc_name,
        description=description,
        version=1,
        indicators=indicators,
        entry=entry_rule,
        exit=exit_rule,
        risk=risk,
        risk_off=risk_off,
        raw=raw_copy,
        yaml=text,
    )


def strategy_summary(strategy: Strategy) -> dict[str, Any]:
    """Compact, JSON-friendly description of a parsed strategy."""
    return {
        "name": strategy.name,
        "description": strategy.description,
        "version": strategy.version,
        "indicators": [
            {"id": spec.id, "type": spec.type, "period": spec.period, "source": spec.source, "on": spec.on}
            for spec in strategy.indicators.values()
        ],
        "risk_off_symbol": strategy.risk_off.symbol if strategy.risk_off else None,
        "has_exit_rule": strategy.exit is not None,
        "has_risk_off": strategy.risk_off is not None,
        "risk": {
            "stop_loss_pct": strategy.risk.stop_loss_pct,
            "take_profit_pct": strategy.risk.take_profit_pct,
            "trailing_stop_pct": strategy.risk.trailing_stop_pct,
        },
        "warmup_bars": strategy.warmup_bars,
    }


def schema_document() -> dict[str, Any]:
    """The machine-readable YAML rule schema returned by ``strategy_list``."""
    return {
        "version": 1,
        "top_level_keys": {
            "version": "optional; must be 1",
            "name": "optional strategy name (1-64 chars: letters, digits, '_' or '-')",
            "description": "optional free-text note (max 500 chars)",
            "indicators": "optional mapping id -> {type, period, source, on}; at most 24 indicators",
            "entry": "required rule: when to hold the primary asset (use {always: true} to always be invested)",
            "exit": "optional rule: when to leave the primary asset; absent = hold until a risk rule fires or the data ends",
            "risk": f"optional overlay: any of {', '.join(RISK_KEYS)} as fractions (0.08 = 8%)",
            "risk_off": "optional defensive asset: {symbol, entry?, exit?}; held when not in the primary asset and its entry rule is true; cash when false",
        },
        "indicators": {
            "id_rule": "letters, digits and '_', starting with a letter or '_'; price fields and rule keywords are reserved",
            "types": {
                "sma": "simple moving average of 'source' over 'period' bars",
                "ema": "exponential moving average of 'source' (seeded with the first 'period'-bar SMA)",
                "rsi": "Wilder's RSI of 'source' over 'period' bars (0-100)",
                "roc": "rate of change of 'source' over 'period' bars as a fraction (0.12 = +12%); needs period+1 bars",
                "atr": "Wilder's average true range over 'period' bars (uses open/high/low/close; no 'source')",
            },
            "fields": {
                "type": f"one of {', '.join(INDICATOR_TYPES)} (required)",
                "period": "whole number 1-5000 (required)",
                "source": f"one of {', '.join(SOURCES)} (default close)",
                "on": "primary (default) or risk_off (computed on the risk-off asset's bars; needs a risk_off block)",
            },
        },
        "operands": [
            "a number, e.g. 30 or 0.05",
            "a series name: a price field (open, high, low, close, volume) or a declared indicator id",
            "{const: number} (explicit constant)",
        ],
        "rules": {
            "all": "{all: [rule, ...]} - every child must be true",
            "any": "{any: [rule, ...]} - at least one child must be true",
            "not": "{not: rule} - negation",
            "always": "{always: true|false} - constant condition",
            "cross_above": "{cross_above: [left, right]} - left was <= right on the previous bar and is > right now",
            "cross_below": "{cross_below: [left, right]} - left was >= right on the previous bar and is < right now",
            "compare": "{left: operand, op: '>' , right: operand} - op is one of " + " ".join(OPS),
            "compare_value": "{indicator: id, op: '<', value: 30} - shorthand for left + a numeric right operand",
        },
        "risk": {
            "stop_loss_pct": "exit signal when the close is <= entry fill price x (1 - stop_loss_pct)",
            "take_profit_pct": "exit signal when the close is >= entry fill price x (1 + take_profit_pct)",
            "trailing_stop_pct": "exit signal when the close is <= the highest close since entry x (1 - trailing_stop_pct)",
            "evaluation": "checked on closed bars while holding the primary asset; exits fill at the next bar's open; priority stop_loss > trailing_stop > take_profit > exit rule",
        },
        "example": (
            "version: 1\n"
            "name: ma_cross\n"
            "indicators:\n"
            "  fast: {type: sma, period: 20}\n"
            "  slow: {type: sma, period: 50}\n"
            "entry: {cross_above: [fast, slow]}\n"
            "exit: {cross_below: [fast, slow]}\n"
            "risk:\n"
            "  stop_loss_pct: 0.08\n"
        ),
        "limits": {
            "max_indicators": MAX_INDICATORS,
            "max_rule_depth": MAX_DEPTH,
            "max_rule_branches": MAX_BRANCHES,
            "max_yaml_chars": MAX_YAML_CHARS,
        },
        "yaml_subset": (
            "block mappings and sequences, single-line flow lists/maps ([a, b], {k: v}), quoted and plain "
            "scalars, comments. Anchors/aliases, tags, block scalars (| and >), multi-line flow collections "
            "and tabs for indentation are rejected with a line-numbered error."
        ),
    }
