"""Walk-forward analysis for Strategy Lab.

Rolling train/test windows over one history:

* **Train** — every parameter combination in the grid is simulated on the train
  window (indicators warm up on bars before the window; trading starts flat at the
  first train bar). The combination with the best objective (Sharpe by default,
  tie-broken by total return, then grid order) is selected.
* **Test** — the selected parameters are simulated on the following test window,
  starting flat at its first bar with indicators warmed on history up to the
  train/test boundary. The first test signal fills at the next bar's open.
* **Aggregate** — test windows are compounded in order into one out-of-sample
  equity curve; hit rate, profit factor, exposure and turnover come from all test
  trades/bars. Gaps between windows (when ``step_bars > test_bars``) are untested
  and excluded.

Walk-forward reduces, but does not remove, overfitting. A grid search on a short
train window is still an in-sample selection; one historical path is not
statistical evidence.
"""

from __future__ import annotations

import copy
import math
from typing import Any, Mapping, Sequence

from .engine import run_engine
from .errors import StrategyError
from .metrics import compact_metrics, compute_metrics, summarize_engine
from .models import YEAR_SECONDS, Bar, utc_iso
from .schema import Strategy, parse_strategy

OBJECTIVES = ("sharpe", "total_return", "cagr", "calmar")
NON_GRID_ROOTS = frozenset({"version", "name", "description"})
MAX_TRAIN_TRADES_IN_WINDOW = 50


def normalize_grid(grid: Mapping[str, Sequence[float]] | None, raw: Mapping[str, Any]) -> dict[str, list[float]]:
    """Validate a grid (YAML path -> numeric values) against the strategy document."""
    if not isinstance(grid, Mapping) or not grid:
        raise StrategyError(
            "grid must be a non-empty mapping of strategy YAML path -> list of numbers, "
            "for example {\"indicators.fast.period\": [10, 20], \"indicators.slow.period\": [50, 100]}",
            reason="invalid_arguments",
        )
    cleaned: dict[str, list[float]] = {}
    for path, values in grid.items():
        if not isinstance(path, str) or not path.strip():
            raise StrategyError("grid paths must be non-empty strings", reason="invalid_arguments")
        parts = path.split(".")
        if parts[0] in NON_GRID_ROOTS:
            raise StrategyError(
                f"grid path '{path}' cannot target '{parts[0]}' (only numeric strategy parameters can be optimised)",
                reason="invalid_arguments",
            )
        node: Any = raw
        for part in parts:
            if not isinstance(node, dict) or part not in node:
                raise StrategyError(
                    f"grid path '{path}' does not exist in the strategy YAML",
                    reason="invalid_arguments",
                )
            node = node[part]
        if isinstance(node, bool) or not isinstance(node, (int, float)):
            raise StrategyError(
                f"grid path '{path}' must point to a numeric value in the strategy YAML",
                reason="invalid_arguments",
            )
        if isinstance(values, (str, bytes)) or not isinstance(values, (list, tuple)) or not values:
            raise StrategyError(
                f"grid values for '{path}' must be a non-empty list of numbers",
                reason="invalid_arguments",
            )
        numbers: list[float] = []
        for value in values:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                raise StrategyError(
                    f"grid values for '{path}' must be finite numbers", reason="invalid_arguments"
                )
            number = float(value)
            if isinstance(node, int) and number != int(number):
                raise StrategyError(
                    f"grid value {value!r} for '{path}' must be a whole number (the YAML value is an integer)",
                    reason="invalid_arguments",
                )
            if number not in numbers:
                numbers.append(number)
        cleaned[path] = numbers
    return cleaned


def expand_grid(grid: Mapping[str, Sequence[float]]) -> list[dict[str, float]]:
    """Cartesian product of the grid, in declaration order."""
    combinations: list[dict[str, float]] = [{}]
    for path, values in grid.items():
        combinations = [
            {**combination, path: float(value)}
            for combination in combinations
            for value in values
        ]
    return combinations


def apply_params(raw: Mapping[str, Any], params: Mapping[str, float]) -> dict[str, Any]:
    """Return a deep copy of ``raw`` with ``params`` patched in (int fields stay int)."""
    document = copy.deepcopy(dict(raw))
    for path, value in params.items():
        parts = path.split(".")
        node: Any = document
        for part in parts[:-1]:
            node = node[part]
        key = parts[-1]
        base = node[key]
        if isinstance(base, int) and not isinstance(base, bool):
            node[key] = int(value)
        else:
            node[key] = float(value)
    return document


def run_walk_forward(
    *,
    bars: Sequence[Bar],
    strategy_raw: Mapping[str, Any],
    risk_off_bars: Sequence[Bar] | None = None,
    grid: Mapping[str, Sequence[float]],
    train_bars: int = 252,
    test_bars: int = 63,
    step_bars: int | None = None,
    objective: str = "sharpe",
    fees_bps: float = 0.0,
    slippage_bps: float = 0.0,
    initial_cash: float = 10_000.0,
    risk_free_rate: float = 0.0,
    max_combinations: int = 64,
    max_windows: int = 24,
) -> dict[str, Any]:
    """Run the rolling train/test grid search and return per-window + aggregate results."""
    if objective not in OBJECTIVES:
        raise StrategyError(f"objective must be one of {', '.join(OBJECTIVES)}", reason="invalid_arguments")
    if isinstance(train_bars, bool) or not isinstance(train_bars, int) or train_bars < 2:
        raise StrategyError("train_bars must be a whole number of at least 2", reason="invalid_arguments")
    if isinstance(test_bars, bool) or not isinstance(test_bars, int) or test_bars < 2:
        raise StrategyError("test_bars must be a whole number of at least 2", reason="invalid_arguments")
    step = test_bars if step_bars is None else step_bars
    if isinstance(step, bool) or not isinstance(step, int) or step < 1:
        raise StrategyError("step_bars must be a whole number of at least 1", reason="invalid_arguments")

    count = len(bars)
    if count < train_bars + test_bars:
        raise StrategyError(
            f"Not enough bars for walk-forward: {count} bars available, need at least "
            f"{train_bars + test_bars} (train_bars {train_bars} + test_bars {test_bars}). "
            "Load more bars (max_bars) or use shorter windows.",
            reason="invalid_arguments" if count else "no_data",
        )
    windows_total = (count - train_bars - test_bars) // step + 1
    if windows_total > max_windows:
        raise StrategyError(
            f"Walk-forward would create {windows_total} windows (max {max_windows}); increase step_bars, "
            "shorten train_bars/test_bars or load fewer bars.",
            reason="invalid_arguments",
        )

    grid_clean = normalize_grid(grid, strategy_raw)
    combinations = expand_grid(grid_clean)
    if len(combinations) > max_combinations:
        raise StrategyError(
            f"The parameter grid has {len(combinations)} combinations (max {max_combinations}); narrow it.",
            reason="grid_too_large",
        )

    variants: list[tuple[dict[str, float], Strategy]] = []
    for params in combinations:
        try:
            variant = parse_strategy(document=apply_params(strategy_raw, params))
        except StrategyError as exc:
            raise StrategyError(
                f"Invalid parameter combination {params}: {exc}", reason="invalid_strategy"
            ) from exc
        variants.append((params, variant))

    risk_off_series = risk_off_bars

    def sliced(limit: int) -> Sequence[Bar] | None:
        if risk_off_series is None:
            return None
        return risk_off_series[:limit]

    window_records: list[dict[str, Any]] = []
    aggregate_equity: list[float] = [float(initial_cash)]
    aggregate_dates: list[int] = []
    aggregate_trades: list[dict[str, Any]] = []
    aggregate_notional = 0.0
    aggregate_years = 0.0
    aggregate_fees = 0.0
    aggregate_slippage = 0.0
    aggregate_fills = 0
    exposure_bars = 0
    primary_bars = 0
    risk_off_held_bars = 0
    scored_bars = 0
    valid_windows = 0
    positive_windows = 0
    negative_windows = 0
    flat_windows = 0

    for number in range(windows_total):
        train_start = number * step
        train_end = train_start + train_bars
        test_end = train_end + test_bars
        window_base: dict[str, Any] = {
            "window": number + 1,
            "train_start": utc_iso(bars[train_start].t),
            "train_end": utc_iso(bars[train_end - 1].t),
            "test_start": utc_iso(bars[train_end].t),
            "test_end": utc_iso(bars[test_end - 1].t),
            "train_bars": train_bars,
            "test_bars": test_bars,
        }

        best: dict[str, Any] | None = None
        best_metrics: dict[str, Any] | None = None
        skipped = 0
        for params, variant in variants:
            try:
                train_engine = run_engine(
                    bars[:train_end],
                    variant,
                    risk_off_bars=sliced(train_end),
                    eval_start=train_start,
                    fees_bps=fees_bps,
                    slippage_bps=slippage_bps,
                    initial_cash=initial_cash,
                )
            except StrategyError:
                skipped += 1
                continue
            metrics, _, _ = summarize_engine(
                train_engine,
                fees_bps=fees_bps,
                slippage_bps=slippage_bps,
                initial_cash=initial_cash,
                risk_free_rate=risk_free_rate,
            )
            score = metrics.get(objective)
            if score is None:
                skipped += 1
                continue
            total_return = metrics.get("total_return")
            tie = float(total_return) if total_return is not None else float("-inf")
            rank = (float(score), tie)
            if best is None or rank > best["rank"]:
                best = {"params": dict(params), "variant": variant, "rank": rank, "score": float(score)}
                best_metrics = metrics

        if best is None or best_metrics is None:
            window_records.append(
                {
                    **window_base,
                    "status": "no_valid_parameters",
                    "note": "No parameter combination produced a finite objective value on this train window.",
                    "skipped_combinations": skipped,
                    "best_params": None,
                    "train_score": None,
                    "train_metrics": None,
                    "test_metrics": None,
                }
            )
            continue

        test_engine = run_engine(
            bars[:test_end],
            best["variant"],
            risk_off_bars=sliced(test_end),
            eval_start=train_end,
            fees_bps=fees_bps,
            slippage_bps=slippage_bps,
            initial_cash=initial_cash,
        )
        test_metrics, test_summary, test_warnings = summarize_engine(
            test_engine,
            fees_bps=fees_bps,
            slippage_bps=slippage_bps,
            initial_cash=initial_cash,
            risk_free_rate=risk_free_rate,
        )
        test_equity = test_engine["equity"]
        test_dates = test_engine["dates"]
        if not aggregate_dates:
            aggregate_dates.append(int(test_dates[0]))
        for index in range(1, len(test_equity)):
            previous = test_equity[index - 1]
            if previous > 0:
                aggregate_equity.append(aggregate_equity[-1] * (test_equity[index] / previous))
                aggregate_dates.append(int(test_dates[index]))
        aggregate_trades.extend(test_engine["trades"])
        aggregate_notional += float(test_engine["notional_traded"])
        aggregate_years += (test_dates[-1] - test_dates[0]) / YEAR_SECONDS
        aggregate_fees += sum(float(fill.get("fee", 0.0)) for fill in test_engine["fills"])
        aggregate_slippage += sum(float(fill.get("slippage_cost", 0.0)) for fill in test_engine["fills"])
        aggregate_fills += len(test_engine["fills"])
        positions = test_engine["positions"]
        scored_bars += len(positions)
        exposure_bars += sum(1 for state in positions if state != "flat")
        primary_bars += sum(1 for state in positions if state == "primary")
        risk_off_held_bars += sum(1 for state in positions if state == "risk_off")

        test_return = test_metrics.get("total_return")
        valid_windows += 1
        if test_return is not None and test_return > 0:
            positive_windows += 1
        elif test_return is not None and test_return < 0:
            negative_windows += 1
        else:
            flat_windows += 1

        trades = test_engine["trades"]
        window_records.append(
            {
                **window_base,
                "status": "ok",
                "best_params": best["params"],
                "train_score": best["score"],
                "train_metrics": compact_metrics(best_metrics),
                "test_metrics": test_metrics,
                "test_equity_summary": test_summary,
                "test_trades": trades[:MAX_TRAIN_TRADES_IN_WINDOW],
                "test_trades_truncated": len(trades) > MAX_TRAIN_TRADES_IN_WINDOW,
                "warnings": test_warnings,
                "skipped_combinations": skipped,
            }
        )

    if valid_windows == 0 or len(aggregate_equity) < 2:
        raise StrategyError(
            "Walk-forward produced no valid out-of-sample windows: every parameter combination failed "
            "on every train window (check indicator warm-up against train_bars).",
            reason="no_data",
        )

    aggregate_metrics, aggregate_warnings = compute_metrics(
        equity=aggregate_equity,
        dates=aggregate_dates,
        trades=aggregate_trades,
        exposure=exposure_bars / scored_bars if scored_bars else 0.0,
        primary_exposure=primary_bars / scored_bars if scored_bars else 0.0,
        risk_off_exposure=risk_off_held_bars / scored_bars if scored_bars else 0.0,
        notional_traded=aggregate_notional,
        risk_free_rate=risk_free_rate,
        years=aggregate_years,
        fees_bps=fees_bps,
        slippage_bps=slippage_bps,
        total_fees=aggregate_fees,
        total_slippage=aggregate_slippage,
        fill_count=aggregate_fills,
    )

    warnings: list[str] = list(aggregate_warnings)
    if valid_windows < 3:
        warnings.append(
            f"Only {valid_windows} valid out-of-sample window(s): aggregate statistics are anecdotal."
        )
    if len(combinations) > 1 and any(
        record.get("status") == "ok" and record.get("skipped_combinations") for record in window_records
    ):
        warnings.append(
            "Some parameter combinations were skipped in train windows (no finite objective value)."
        )

    aggregate_summary = {
        "initial_equity": float(aggregate_equity[0]),
        "final_equity": float(aggregate_equity[-1]),
        "total_return": aggregate_metrics["total_return"],
        "total_return_percent": aggregate_metrics["total_return_percent"],
        "windows": valid_windows,
        "evaluated_bars": scored_bars,
        "start_date": utc_iso(aggregate_dates[0]),
        "end_date": utc_iso(aggregate_dates[-1]),
    }

    return {
        "objective": objective,
        "train_bars": train_bars,
        "test_bars": test_bars,
        "step_bars": step,
        "grid": grid_clean,
        "grid_size": len(combinations),
        "windows_total": windows_total,
        "windows_valid": valid_windows,
        "windows": window_records,
        "oos_aggregate": {
            "windows": valid_windows,
            "windows_total": windows_total,
            "positive_windows": positive_windows,
            "negative_windows": negative_windows,
            "flat_windows": flat_windows,
            "window_win_rate": positive_windows / valid_windows if valid_windows else None,
            "evaluated_bars": scored_bars,
            "metrics": aggregate_metrics,
            "equity_summary": aggregate_summary,
        },
        "warnings": warnings,
    }
