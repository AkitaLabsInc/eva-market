"""Built-in Strategy Lab templates (buy_hold, moving-average, RSI, dual momentum).

Templates are plain YAML documents in the public rule schema, so a user can copy
one, change a number and save it under their own name (``strategy_save``) or pass
it inline to ``strategy_backtest``.
"""

from __future__ import annotations

from typing import Any

BUY_HOLD_YAML = """\
version: 1
name: buy_hold
description: Buy-and-hold baseline: always invested in the primary asset once the first bar closes.
entry: {always: true}
"""

MA_CROSS_YAML = """\
version: 1
name: ma_cross
description: Moving-average cross trend following: buy when the fast SMA crosses above the slow SMA, sell when it crosses back below.
indicators:
  fast: {type: sma, period: 20}
  slow: {type: sma, period: 50}
entry: {cross_above: [fast, slow]}
exit: {cross_below: [fast, slow]}
"""

MA_TREND_YAML = """\
version: 1
name: ma_trend
description: Moving-average trend filter: hold while the 50-bar SMA is above the 200-bar SMA, step aside while it is below.
indicators:
  fast: {type: sma, period: 50}
  slow: {type: sma, period: 200}
entry: {left: fast, op: ">", right: slow}
exit: {left: fast, op: "<", right: slow}
"""

RSI_MEAN_REVERSION_YAML = """\
version: 1
name: rsi_mean_reversion
description: RSI(14) mean reversion: buy a close with RSI below 30, exit when RSI recovers above 55, with a 10% stop-loss overlay.
indicators:
  rsi14: {type: rsi, period: 14}
entry: {indicator: rsi14, op: "<", value: 30}
exit: {indicator: rsi14, op: ">", value: 55}
risk:
  stop_loss_pct: 0.10
"""

DUAL_MOMENTUM_YAML = """\
version: 1
name: dual_momentum
description: Dual momentum with a risk-off asset: hold the primary asset when its 126-bar return is positive and at least the risk-off asset's return; otherwise hold the risk-off asset when its own return is positive, else stay in cash.
risk_off:
  symbol: AGG
  entry: {left: roc_risk_off, op: ">", value: 0}
  exit: {left: roc_risk_off, op: "<=", value: 0}
indicators:
  roc_primary: {type: roc, period: 126}
  roc_risk_off: {type: roc, period: 126, on: risk_off}
entry:
  all:
    - {left: roc_primary, op: ">", value: 0}
    - {left: roc_primary, op: ">=", right: roc_risk_off}
exit:
  any:
    - {left: roc_primary, op: "<=", value: 0}
    - {left: roc_primary, op: "<", right: roc_risk_off}
"""

TEMPLATES: tuple[dict[str, str], ...] = (
    {
        "name": "buy_hold",
        "title": "Buy and hold (baseline)",
        "summary": (
            "Always invested in the primary asset. Because signals use closed bars only, the first order "
            "fills at the second bar's open; use it as the baseline every other template has to beat."
        ),
        "yaml": BUY_HOLD_YAML,
    },
    {
        "name": "ma_cross",
        "title": "Moving-average cross (trend)",
        "summary": (
            "20/50-bar SMA crossover: enter on a cross above, exit on a cross below. A classic trend-following "
            "template with no risk overlay."
        ),
        "yaml": MA_CROSS_YAML,
    },
    {
        "name": "ma_trend",
        "title": "Moving-average trend filter",
        "summary": (
            "Hold while the 50-bar SMA is above the 200-bar SMA, step aside (cash or risk-off) while it is below. "
            "Needs at least ~201 bars of history to produce its first signal."
        ),
        "yaml": MA_TREND_YAML,
    },
    {
        "name": "rsi_mean_reversion",
        "title": "RSI mean reversion",
        "summary": (
            "Buy when RSI(14) closes below 30, exit when it closes above 55, with a 10% close-based stop-loss. "
            "Long-only mean reversion suffers in sustained downtrends; the stop is there to cap that."
        ),
        "yaml": RSI_MEAN_REVERSION_YAML,
    },
    {
        "name": "dual_momentum",
        "title": "Dual momentum with a risk-off asset",
        "summary": (
            "Absolute + relative momentum over 126 bars against a second symbol (default AGG, override with "
            "risk_off_symbol / --risk-off). Holds the primary asset when its return is positive and >= the "
            "risk-off return; otherwise holds the risk-off asset when its return is positive; otherwise cash. "
            "AGG is an equity ETF, so keyless crypto users should override the risk-off symbol (e.g. ETH-USD)."
        ),
        "yaml": DUAL_MOMENTUM_YAML,
    },
)

TEMPLATE_NAMES: tuple[str, ...] = tuple(item["name"] for item in TEMPLATES)


def get_template(name: str) -> dict[str, str] | None:
    """Return the template with this exact name (case-insensitive), else ``None``."""
    wanted = str(name or "").strip().lower()
    for item in TEMPLATES:
        if item["name"] == wanted:
            return dict(item)
    return None


def template_list(include_yaml: bool = True) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for item in TEMPLATES:
        entry: dict[str, Any] = {
            "name": item["name"],
            "title": item["title"],
            "summary": item["summary"],
        }
        if include_yaml:
            entry["yaml"] = item["yaml"]
        items.append(entry)
    return items
