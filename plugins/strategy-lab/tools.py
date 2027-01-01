"""Model-facing parameter models and tool handlers for Strategy Lab.

The SDK declarations live in ``__init__.py``. Handlers turn profile services into
JSON values or ``ToolError`` and never include credentials or raw request URLs in
messages.
"""

from __future__ import annotations

import logging
from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .errors import StrategyError
from .service import StrategyLabService

logger = logging.getLogger(__name__)


class ListParams(ToolParams):
    include_yaml: bool = Field(
        default=True,
        description="Include each template's full YAML document so it can be copied and edited (default true).",
    )


class BacktestParams(ToolParams):
    symbol: str | None = Field(
        default=None,
        description=(
            "Ticker or crypto pair: BTC-USD, ETH-USD, SOL-USD (bare BTC also works; BTC/USD accepted), "
            "or an equity/ETF ticker such as AAPL or SPY when an equity data key is configured. "
            "Required unless data_path is given."
        ),
    )
    strategy: str | None = Field(
        default=None,
        description=(
            "Built-in template name (buy_hold, ma_cross, ma_trend, rsi_mean_reversion, dual_momentum) or a "
            "saved strategy name from strategy_save. Provide this or yaml, not both."
        ),
    )
    yaml: str | None = Field(
        default=None,
        description=(
            "Inline strategy YAML (indicators + entry/exit rules + optional risk and risk_off blocks; the "
            "schema is returned by strategy_list). Provide this or strategy, not both."
        ),
    )
    data_path: str | None = Field(
        default=None,
        description=(
            "Path to a CSV file to backtest instead of fetching market data: columns date (or time/timestamp), "
            "open, high, low, close and optional volume. Read only after Eva's file policy allows it."
        ),
    )
    risk_off_data_path: str | None = Field(
        default=None,
        description=(
            "CSV for the risk-off asset when data_path is used with a strategy that has a risk_off block; "
            "dates are aligned with the primary CSV on common timestamps."
        ),
    )
    interval: str | None = Field(
        default="1d",
        description=(
            "Bar interval: crypto 1h, 4h, 6h, 1d, 1w; equities 1d, 1w (weekly is aggregated locally from daily "
            "bars); ignored for CSV. Default 1d."
        ),
    )
    asset_class: Literal["auto", "crypto", "equity"] = Field(
        default="auto",
        description=(
            "auto treats hyphenated pairs (BTC-USD) and known crypto bases (BTC, ETH, SOL, ...) as crypto and "
            "other tickers as equities (which need one of the optional finance keys). Force 'crypto' or "
            "'equity' to override."
        ),
    )
    max_bars: int | None = Field(
        default=None, ge=50, le=5000,
        description=(
            "Most recent N bars to load (default from the default_max_bars setting, 1000 = about 2.7 years of "
            "daily bars). Coinbase serves 300 candles per request and Kraken 720 bars; the plugin paginates."
        ),
    )
    risk_off_symbol: str | None = Field(
        default=None,
        description="Override the risk-off symbol for a strategy with a risk_off block (e.g. ETH-USD, SPY, AGG).",
    )
    fees_bps: float | None = Field(
        default=None, ge=0, le=1000,
        description="Fee in basis points of executed notional per side (default from settings, 10 = 0.10%).",
    )
    slippage_bps: float | None = Field(
        default=None, ge=0, le=1000,
        description="Adverse slippage in basis points per side applied to the fill price (default from settings, 5 = 0.05%).",
    )
    initial_cash: float | None = Field(
        default=None, gt=0, le=1e12,
        description="Starting capital (default from settings, 10000).",
    )
    risk_free_rate: float | None = Field(
        default=None, ge=-0.99, le=1.0,
        description="Annual risk-free rate as a decimal used by Sharpe and Sortino (default from settings, 0.04).",
    )
    include_trades: bool = Field(
        default=True,
        description="Include the closed-trade list in the response (default true; metrics always use all trades).",
    )
    include_fills: bool = Field(
        default=True,
        description="Include the fill list in the response (default true; metrics always use all fills).",
    )
    include_equity_curve: bool = Field(
        default=False,
        description="Include the per-bar equity curve (default false; it can be long).",
    )
    max_rows: int = Field(
        default=200, ge=1, le=2000,
        description="Cap on trades and fills returned in this response (default 200; metrics always use every trade and fill).",
    )


class WalkForwardParams(ToolParams):
    symbol: str | None = Field(
        default=None,
        description="Ticker or crypto pair (see strategy_backtest). Required unless data_path is given.",
    )
    strategy: str | None = Field(
        default=None,
        description="Template or saved strategy name to optimise. Provide this or yaml, not both.",
    )
    yaml: str | None = Field(
        default=None,
        description="Inline strategy YAML to optimise. Provide this or strategy, not both.",
    )
    data_path: str | None = Field(
        default=None,
        description="CSV file to use instead of fetched market data (date/time, open, high, low, close, volume).",
    )
    risk_off_data_path: str | None = Field(
        default=None,
        description="CSV for the risk-off asset when data_path is used with a risk_off strategy.",
    )
    interval: str | None = Field(
        default="1d",
        description="Bar interval: crypto 1h, 4h, 6h, 1d, 1w; equities 1d, 1w; ignored for CSV.",
    )
    asset_class: Literal["auto", "crypto", "equity"] = Field(
        default="auto", description="auto, crypto or equity (see strategy_backtest).",
    )
    max_bars: int | None = Field(
        default=None, ge=50, le=5000,
        description="Most recent N bars to load (default from settings, 1000).",
    )
    risk_off_symbol: str | None = Field(
        default=None, description="Override the strategy's risk-off symbol.",
    )
    grid: dict[str, list[float]] = Field(
        description=(
            "Parameter grid: mapping of strategy YAML path -> list of numbers, e.g. "
            "{\"indicators.fast.period\": [10, 20, 30], \"indicators.slow.period\": [50, 100]}. Paths must "
            "point at numeric fields (period, risk percentages, ...); every combination is tested on each "
            "train window (max 64 combinations)."
        ),
    )
    train_bars: int = Field(
        default=252, ge=10, le=5000,
        description="Bars per train window (default 252). Must leave usable bars after indicator warm-up.",
    )
    test_bars: int = Field(
        default=63, ge=2, le=5000,
        description="Bars per out-of-sample test window (default 63).",
    )
    step_bars: int | None = Field(
        default=None, ge=1, le=5000,
        description="Bars to advance between windows (default = test_bars, so test windows do not overlap).",
    )
    objective: Literal["sharpe", "total_return", "cagr", "calmar"] = Field(
        default="sharpe",
        description="Train metric to maximise: sharpe (default), total_return, cagr or calmar. Ties break on total return.",
    )
    fees_bps: float | None = Field(default=None, ge=0, le=1000, description="Fee in bps per side (default from settings).")
    slippage_bps: float | None = Field(default=None, ge=0, le=1000, description="Slippage in bps per side (default from settings).")
    initial_cash: float | None = Field(default=None, gt=0, le=1e12, description="Starting capital (default from settings).")
    risk_free_rate: float | None = Field(default=None, ge=-0.99, le=1.0, description="Annual risk-free rate for Sharpe/Sortino (default from settings).")
    include_windows: bool = Field(
        default=True, description="Include the per-window records (default true).",
    )


class SaveParams(ToolParams):
    name: str = Field(
        min_length=1, max_length=64,
        description="Name to save under: lowercase letters, digits, '_' or '-' (1-64 chars, starting alphanumeric).",
    )
    yaml: str = Field(
        min_length=1,
        description="Strategy YAML document (validated before saving; see strategy_list for the schema).",
    )
    description: str | None = Field(
        default=None, max_length=400,
        description="Optional description (defaults to the description inside the YAML).",
    )
    overwrite: bool = Field(
        default=True,
        description="Replace an existing saved strategy with the same name (default true; false raises already_exists).",
    )


class GetParams(ToolParams):
    name: str = Field(min_length=1, max_length=64, description="Saved strategy name (or a built-in template name).")


class DeleteParams(ToolParams):
    name: str = Field(min_length=1, max_length=64, description="Saved strategy name to delete.")


def _service(services: Services) -> StrategyLabService:
    return StrategyLabService(services)


def _error(services: Services, exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    redaction = getattr(services, "redaction", None)
    if redaction is not None:
        try:
            return redaction.redact(text)
        except Exception:  # noqa: BLE001
            return text
    return text


def _fail(services: Services, exc: BaseException, tool: str) -> ToolError:
    if isinstance(exc, StrategyError):
        return ToolError(_error(services, exc), {"reason": exc.reason})
    if isinstance(exc, ValueError):
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    logger.error("%s failed (%s)", tool, type(exc).__name__)
    return ToolError(f"{tool} failed ({type(exc).__name__}).")


def handle_list(services: Services, args: ListParams) -> object:
    try:
        return _service(services).list_strategies(include_yaml=args.include_yaml)
    except (StrategyError, ValueError) as exc:
        return _fail(services, exc, "strategy_list")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "strategy_list")


def handle_backtest(services: Services, args: BacktestParams) -> object:
    try:
        return _service(services).backtest(
            symbol=args.symbol,
            strategy=args.strategy,
            yaml_text=args.yaml,
            data_path=args.data_path,
            risk_off_data_path=args.risk_off_data_path,
            interval=args.interval or "1d",
            asset_class=args.asset_class or "auto",
            max_bars=args.max_bars,
            risk_off_symbol=args.risk_off_symbol,
            fees_bps=args.fees_bps,
            slippage_bps=args.slippage_bps,
            initial_cash=args.initial_cash,
            risk_free_rate=args.risk_free_rate,
            include_trades=args.include_trades,
            include_fills=args.include_fills,
            include_equity_curve=args.include_equity_curve,
            max_rows=args.max_rows,
        )
    except (StrategyError, ValueError) as exc:
        return _fail(services, exc, "strategy_backtest")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "strategy_backtest")


def handle_walk_forward(services: Services, args: WalkForwardParams) -> object:
    try:
        return _service(services).walk_forward(
            symbol=args.symbol,
            strategy=args.strategy,
            yaml_text=args.yaml,
            data_path=args.data_path,
            risk_off_data_path=args.risk_off_data_path,
            interval=args.interval or "1d",
            asset_class=args.asset_class or "auto",
            max_bars=args.max_bars,
            risk_off_symbol=args.risk_off_symbol,
            grid=args.grid,
            train_bars=args.train_bars,
            test_bars=args.test_bars,
            step_bars=args.step_bars,
            objective=args.objective or "sharpe",
            fees_bps=args.fees_bps,
            slippage_bps=args.slippage_bps,
            initial_cash=args.initial_cash,
            risk_free_rate=args.risk_free_rate,
            include_windows=args.include_windows,
        )
    except (StrategyError, ValueError) as exc:
        return _fail(services, exc, "strategy_walk_forward")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "strategy_walk_forward")


def handle_save(services: Services, args: SaveParams) -> object:
    try:
        return _service(services).save_strategy(
            args.name, args.yaml, description=args.description, overwrite=args.overwrite
        )
    except (StrategyError, ValueError) as exc:
        return _fail(services, exc, "strategy_save")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "strategy_save")


def handle_get(services: Services, args: GetParams) -> object:
    try:
        return _service(services).get_strategy(args.name)
    except (StrategyError, ValueError) as exc:
        return _fail(services, exc, "strategy_get")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "strategy_get")


def handle_delete(services: Services, args: DeleteParams) -> object:
    try:
        return _service(services).delete_strategy(args.name)
    except (StrategyError, ValueError) as exc:
        return _fail(services, exc, "strategy_delete")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _fail(services, exc, "strategy_delete")
