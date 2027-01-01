"""Strategy Lab for Eva — a YAML rule strategy backtester for the finance suite.

Tools (toolset ``strategy``):
- ``strategy_list``           built-in templates (buy_hold, ma_cross, ma_trend,
                              rsi_mean_reversion, dual_momentum) plus the full YAML
                              rule schema and execution model
- ``strategy_backtest``       run a strategy by template/saved name or inline YAML over
                              one symbol's OHLCV history (keyless crypto, BYO-key
                              equities, or a user CSV) and return trades, fills,
                              equity summary and metrics
- ``strategy_walk_forward``   rolling train/test windows: grid-optimise on train,
                              evaluate the chosen parameters out of sample on test
- ``strategy_save``           validate and store a user YAML strategy in SQLite
- ``strategy_get``            read a saved strategy (or a built-in template)
- ``strategy_delete``         delete a saved strategy

CLI: ``eva strategy list | backtest | walk-forward | save | show | delete``.

Signals use closed bars only: indicators are streaming and rules evaluated at bar
t's close schedule an order for bar t+1's open. Long/flat, all-in, fractional
units, fees and slippage per side. Crypto history is keyless (Coinbase Exchange
candles, Kraken fallback); equities need one of the optional finance keys
(``EVA_FINANCE_TWELVE_DATA_API_KEY``, ``EVA_FINANCE_FMP_API_KEY``,
``EVA_FINANCE_ALPHA_VANTAGE_API_KEY``). All HTTP goes through
``services.http.request``; cached responses and saved strategies live in one
SQLite file under ``services.data_dir``. Backtests are hypothetical, place no
orders and are not investment advice.
"""

from __future__ import annotations

from hermes_sdk import (
    CliArgument,
    CliContext,
    CliResult,
    Plugin,
    ToolCall,
    ToolError,
    ToolParams,
)

from . import cli as _cli
from . import tools as _tools
from .tools import (
    BacktestParams,
    DeleteParams,
    GetParams,
    ListParams,
    SaveParams,
    WalkForwardParams,
)

plugin = Plugin()

TOOLSET = "strategy"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧪",
    summary="Strategy templates, the YAML rule schema and saved strategies",
)
def strategy_list(ctx: ToolCall, args: ListParams) -> object:
    """List Strategy Lab's built-in templates and the YAML rule schema.

    Returns:

    * `templates` — the built-in, ready-to-run strategies and their full YAML:
      `buy_hold` (always-invested baseline; because signals use closed bars the first
      fill is the second bar's open), `ma_cross` (20/50-bar SMA crossover),
      `ma_trend` (50/200-bar SMA trend filter), `rsi_mean_reversion` (RSI(14) below
      30 entry, above 55 exit, 10% stop-loss) and `dual_momentum` (126-bar absolute
      + relative momentum against a risk-off asset, default AGG, override with
      `risk_off_symbol`). `include_yaml=false` omits the YAML bodies.
    * `saved` — strategies stored with `strategy_save` (name, description, timestamps).
    * `schema` — the full YAML rule schema: top-level keys (`version`, `name`,
      `description`, `indicators`, `entry`, `exit`, `risk`, `risk_off`), indicator
      types (`sma`, `ema`, `rsi`, `roc`, `atr`; fields `type`, `period`, `source`,
      `on`), operands (number, price field, indicator id, `{const: n}`) and rule
      forms (`all`, `any`, `not`, `always`, `cross_above`, `cross_below`,
      comparison `{left, op, right}` / `{indicator, op, value}`), the `risk` overlay
      (`stop_loss_pct`, `take_profit_pct`, `trailing_stop_pct`) and the `risk_off`
      block (`symbol`, optional `entry`/`exit` rules).
    * `execution_model` — how signals fill (closed bar t -> next bar's open), sizing
      (all-in long/flat, fractional units), fees/slippage, stop handling and warm-up.

    A strategy is a YAML mapping; `indicators` define named series (for example
    `rsi14: {type: rsi, period: 14}`), `entry`/`exit` are rules built from those
    names and price fields (`open`, `high`, `low`, `close`, `volume`), `risk` adds
    close-based stops and `risk_off` holds a second asset (for example a bond ETF)
    instead of cash while the primary exit conditions are active. Unknown indicator
    values during warm-up make a condition unknown (no signal), so a strategy never
    trades before its indicators exist. Invalid documents are rejected with a
    line-numbered message before anything is stored or run.
    """
    return _tools.handle_list(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📈",
    summary="Backtest a YAML rule strategy with closed-bar signals and next-open fills",
)
def strategy_backtest(ctx: ToolCall, args: BacktestParams) -> object:
    """Backtest a strategy over one symbol's OHLCV history (or a CSV file).

    Choose the strategy with either `strategy` (a built-in template name:
    `buy_hold`, `ma_cross`, `ma_trend`, `rsi_mean_reversion`, `dual_momentum`; or a
    saved name from `strategy_save`) or `yaml` (an inline strategy document — see
    `strategy_list` for the schema). Exactly one of the two is required.

    Data: pass `symbol` for fetched history or `data_path` for a CSV file
    (`date`/`time`/`timestamp`, `open`, `high`, `low`, `close`, optional `volume`;
    read only after Eva's file policy allows it). Crypto pairs such as `BTC-USD`
    (or a bare base like `BTC`; `BTC/USD` accepted) use Coinbase Exchange public
    daily/hourly candles (keyless, 300 candles per request, paginated) with Kraken
    public OHLC (720 bars per request) as fallback. Equities/ETFs (AAPL, SPY, AGG)
    work only when the profile has one of `EVA_FINANCE_TWELVE_DATA_API_KEY`,
    `EVA_FINANCE_FMP_API_KEY` or `EVA_FINANCE_ALPHA_VANTAGE_API_KEY`; without a key
    the tool returns a clear error. `interval` is `1h`, `4h`, `6h`, `1d`, `1w` for
    crypto and `1d`, `1w` for equities (weekly is aggregated locally from daily
    bars). `max_bars` limits how many recent bars are loaded (default 1000). The
    last, not-yet-closed candle is dropped with a warning so no order fills on a
    partial bar. Results carry `data.source`, `label`, `delay` (`realtime` for
    exchange candles, `eod` for equity providers, `n/a` for CSV), `bars`,
    `first_bar`, `last_bar`, `cache` (`hit`/`miss`/`stale`/`none`) and `stale`.

    Execution (strict no-look-ahead): indicators are streaming and see one closed
    bar at a time; rules are evaluated at bar t's close and any order fills at bar
    t+1's open. A signal on the last bar cannot fill and is reported as
    `equity_summary.unexecuted_signal`. Long/flat, all-in with fractional units;
    `fees_bps` is charged on executed notional per side and `slippage_bps` moves the
    fill price against you (buy at open x (1+slip), sell at open x (1-slip)).
    `risk.stop_loss_pct`, `take_profit_pct` and `trailing_stop_pct` are evaluated on
    closes (not intrabar) and exit at the next open, applying to the primary asset
    only. With a `risk_off` block the strategy can hold the risk-off symbol (default
    from the YAML, overridden by `risk_off_symbol`) while the primary exit
    conditions are active; both series are aligned on common timestamps.

    Returns `strategy` (name, source, description, yaml, summary), `data`,
    `risk_off_data` (when used), `costs` (fees_bps, slippage_bps, initial_cash and
    totals), `equity_summary` (initial/final equity, total return, peak, dates, first
    and last fill, open position, unexecuted signal), `metrics` — `total_return`,
    `cagr`, `annualized_volatility`, `sharpe`, `sortino`, `max_drawdown` with
    `max_drawdown_peak_date` / `max_drawdown_trough_date` /
    `max_drawdown_recovery_date`, `calmar`, `hit_rate`, `profit_factor`, `exposure`
    (plus primary/risk-off), `turnover` and `turnover_per_year`, `trade_count`,
    `fill_count`, `initial_equity`, `final_equity`, `total_fees`, `total_slippage`,
    `total_costs`, `years`, `periods_per_year` — `trades` (closed round trips: asset,
    entry/exit dates and prices, units, pnl, return, bars held, reasons, fees,
    slippage), `fills` (every order: side, asset, open, fill price, units, notional,
    fee, slippage cost, reason), `notes`, `warnings` and the full `assumptions` list.
    `include_trades`, `include_fills` and `include_equity_curve` control payload
    size; `max_rows` caps the returned trades and fills (metrics always use all).

    All statistics are computed on the equity curve's simple period returns and
    annualised with periods_per_year = return observations / years, so the factor
    follows the bar frequency (≈365 daily crypto, ≈252 daily equities). `None` means
    undefined for the sample (for example Sharpe with zero volatility, profit factor
    with no losing trades). Backtests are hypothetical: one historical path, no
    survivorship or corporate-action correction, no taxes/dividends/market impact.
    No orders are placed; nothing here is investment advice.
    """
    return _tools.handle_backtest(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔁",
    summary="Walk-forward grid search: optimise on train windows, measure out-of-sample test windows",
)
def strategy_walk_forward(ctx: ToolCall, args: WalkForwardParams) -> object:
    """Rolling walk-forward optimisation and out-of-sample evaluation of a strategy.

    Splits the loaded history into consecutive windows of `train_bars` (default 252)
    and `test_bars` (default 63), advancing by `step_bars` (default: `test_bars`, so
    test windows do not overlap). Data sources, intervals, symbols, CSV rules, fees,
    slippage and the optional `risk_off_symbol` are the same as `strategy_backtest`.

    `grid` maps a strategy YAML path to the values to try — for example
    `{"indicators.fast.period": [10, 20, 30], "indicators.slow.period": [50, 100]}`.
    Paths must point to numeric fields in the chosen strategy (use
    `strategy_get` / `strategy_list` to see the YAML); the Cartesian product (max 64
    combinations) is evaluated on each train window. On every train window the
    combination with the best `objective` (`sharpe` default, or `total_return`,
    `cagr`, `calmar`; ties break on higher total return) is selected. The selected
    parameters are then run on the following test window with indicators warmed on
    history up to the train/test boundary, starting flat at the first test bar —
    no test bar influences the choice. Each window starts flat and trades only
    inside its own span.

    Returns `walk_forward`: `objective`, `train_bars`, `test_bars`, `step_bars`,
    `grid`, `grid_size`, `windows_total`, `windows_valid`, `windows` (per window:
    train/test dates, `best_params`, `train_score`, `train_metrics` (a compact
    subset), full `test_metrics`, up to 50 `test_trades` and `warnings`; a window
    with no finite objective is marked `no_valid_parameters`) and `oos_aggregate`:
    `windows`, `positive_windows`, `negative_windows`, `flat_windows`,
    `window_win_rate`, `evaluated_bars`, aggregate `metrics` (test returns
    compounded in order into one out-of-sample equity curve) and `equity_summary`.
    `include_windows=false` omits the per-window records but keeps the aggregate.

    Walk-forward reduces, but does not remove, overfitting: each selection is still
    an in-sample grid search on a short window, gaps between windows are untested
    and excluded, and a single historical path is not statistical evidence. Backtests
    are hypothetical; no orders are placed and nothing here is investment advice.
    """
    return _tools.handle_walk_forward(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="💾",
    summary="Validate and save a YAML strategy in the plugin SQLite store",
)
def strategy_save(ctx: ToolCall, args: SaveParams) -> object:
    """Validate a YAML strategy document and save it under `name`.

    `name` is lowercased and must match `[a-z0-9][a-z0-9_-]{0,63}` and must not be a
    built-in template name. The YAML is parsed and validated (same schema as
    `strategy_backtest`; a `name:` inside the YAML, if present, must equal `name`)
    before anything is written. Documents are stored verbatim in the
    `strategies` table of `strategy-lab.sqlite3` under `services.data_dir`.
    `description` overrides the YAML description (max 400 chars). With
    `overwrite=false` an existing saved strategy with the same name raises
    `already_exists` instead of being replaced.

    Returns `saved`, `name`, `created` (true when new), `description`,
    `created_at`, `updated_at`, `summary` (indicators, warm-up bars, risk-off symbol,
    risk settings), the stored `yaml` and a hint for running it.
    """
    return _tools.handle_save(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📄",
    summary="Read a saved YAML strategy (or a built-in template)",
)
def strategy_get(ctx: ToolCall, args: GetParams) -> object:
    """Return one strategy by name: a saved strategy first, otherwise a built-in template.

    Returns `found`, `name`, `source` (`saved` or `template`), `saved` (bool),
    `description`, `created_at` / `updated_at` (null for templates), the stored
    `yaml` and `summary` (parsed indicators, risk-off symbol, risk settings,
    warm-up bars). A saved strategy that no longer validates raises
    `invalid_strategy`; an unknown name raises `not_found`.
    """
    return _tools.handle_get(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗑️",
    summary="Delete a saved strategy from the plugin SQLite store",
)
def strategy_delete(ctx: ToolCall, args: DeleteParams) -> object:
    """Delete a saved strategy by `name` (built-in templates cannot be deleted).

    Returns `deleted` (true) and the normalised `name`. Raises `not_found` when no
    saved strategy has that name and `invalid_arguments` for a template name.
    """
    return _tools.handle_delete(ctx.services, args)


# ── CLI: eva strategy list | backtest | walk-forward | save | show | delete ────


@plugin.cli_command("strategy", "Strategy Lab: YAML rule strategies, backtests and walk-forward analysis")
def strategy(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "strategy list",
    "List built-in templates, saved strategies and the YAML rule schema",
    arguments=(CliArgument("--json", flag=True, help="Print the full result including the schema as JSON"),),
)
def strategy_list_cli(ctx: CliContext, args) -> CliResult:
    return _cli.list_command(ctx, args)


@plugin.cli_command(
    "strategy backtest",
    "Backtest a strategy over one symbol's history (or a CSV file)",
    arguments=(
        CliArgument("symbol", optional=True, help="Ticker or crypto pair (BTC-USD, AAPL); omit with --csv"),
        CliArgument("--strategy", help="Template or saved strategy name (buy_hold, ma_cross, ma_trend, rsi_mean_reversion, dual_momentum)"),
        CliArgument("--yaml", help="Inline strategy YAML text"),
        CliArgument("--yaml-file", help="Path to a strategy YAML file"),
        CliArgument("--csv", help="CSV file with date/time, open, high, low, close, volume columns"),
        CliArgument("--risk-off-csv", help="CSV for the risk-off asset when --csv is used with a risk_off strategy"),
        CliArgument("--interval", default="1d", help="Bar interval: 1h, 4h, 6h, 1d, 1w (crypto) or 1d, 1w (equities)"),
        CliArgument("--asset-class", choices=("auto", "crypto", "equity"), default="auto", help="auto, crypto or equity"),
        CliArgument("--max-bars", kind=int, help="Most recent N bars to load (default 1000)"),
        CliArgument("--risk-off", help="Override the strategy's risk-off symbol"),
        CliArgument("--fees-bps", kind=float, help="Fee in bps per side (default from settings: 10)"),
        CliArgument("--slippage-bps", kind=float, help="Slippage in bps per side (default from settings: 5)"),
        CliArgument("--initial-cash", kind=float, help="Starting capital (default from settings: 10000)"),
        CliArgument("--risk-free-rate", kind=float, help="Annual risk-free rate (default from settings: 0.04)"),
        CliArgument("--equity-curve", flag=True, help="Include the per-bar equity curve (JSON output)"),
        CliArgument("--json", flag=True, help="Print the full result as JSON"),
    ),
)
def strategy_backtest_cli(ctx: CliContext, args) -> CliResult:
    return _cli.backtest(ctx, args)


@plugin.cli_command(
    "strategy walk-forward",
    "Rolling train/test grid search with out-of-sample evaluation",
    arguments=(
        CliArgument("symbol", optional=True, help="Ticker or crypto pair (BTC-USD, AAPL); omit with --csv"),
        CliArgument("--strategy", help="Template or saved strategy name to optimise"),
        CliArgument("--yaml", help="Inline strategy YAML text"),
        CliArgument("--yaml-file", help="Path to a strategy YAML file"),
        CliArgument("--csv", help="CSV file with date/time, open, high, low, close, volume columns"),
        CliArgument("--risk-off-csv", help="CSV for the risk-off asset when --csv is used with a risk_off strategy"),
        CliArgument("--interval", default="1d", help="Bar interval: 1h, 4h, 6h, 1d, 1w (crypto) or 1d, 1w (equities)"),
        CliArgument("--asset-class", choices=("auto", "crypto", "equity"), default="auto", help="auto, crypto or equity"),
        CliArgument("--max-bars", kind=int, help="Most recent N bars to load (default 1000)"),
        CliArgument("--risk-off", help="Override the strategy's risk-off symbol"),
        CliArgument(
            "--grid",
            help="Parameter grid: 'indicators.fast.period=10,20;indicators.slow.period=50,100' or a JSON object",
        ),
        CliArgument("--grid-file", help="Read the --grid specification from a file (JSON or path=values;...) "),
        CliArgument("--train-bars", kind=int, default=252, help="Bars per train window (default 252)"),
        CliArgument("--test-bars", kind=int, default=63, help="Bars per test window (default 63)"),
        CliArgument("--step-bars", kind=int, help="Bars to advance between windows (default = test-bars)"),
        CliArgument("--objective", choices=("sharpe", "total_return", "cagr", "calmar"), default="sharpe", help="Train metric to maximise"),
        CliArgument("--fees-bps", kind=float, help="Fee in bps per side (default from settings: 10)"),
        CliArgument("--slippage-bps", kind=float, help="Slippage in bps per side (default from settings: 5)"),
        CliArgument("--initial-cash", kind=float, help="Starting capital (default from settings: 10000)"),
        CliArgument("--risk-free-rate", kind=float, help="Annual risk-free rate (default from settings: 0.04)"),
        CliArgument("--no-windows", flag=True, help="Omit the per-window records from the JSON output"),
        CliArgument("--json", flag=True, help="Print the full result as JSON"),
    ),
)
def strategy_walk_forward_cli(ctx: CliContext, args) -> CliResult:
    return _cli.walk_forward(ctx, args)


@plugin.cli_command(
    "strategy save",
    "Validate and save a YAML strategy under a name",
    arguments=(
        CliArgument("name", help="Name to save under (lowercase letters, digits, '_' or '-')"),
        CliArgument("--file", help="Path to a strategy YAML file"),
        CliArgument("--yaml", help="Inline strategy YAML text"),
        CliArgument("--description", help="Optional description (defaults to the YAML description)"),
        CliArgument("--no-overwrite", flag=True, help="Fail instead of replacing an existing saved strategy"),
        CliArgument("--json", flag=True, help="Print the full result as JSON"),
    ),
)
def strategy_save_cli(ctx: CliContext, args) -> CliResult:
    return _cli.save(ctx, args)


@plugin.cli_command(
    "strategy show",
    "Print a saved strategy (or a built-in template)",
    arguments=(
        CliArgument("name", help="Saved strategy name or template name"),
        CliArgument("--json", flag=True, help="Print the full result as JSON"),
    ),
)
def strategy_show_cli(ctx: CliContext, args) -> CliResult:
    return _cli.show(ctx, args)


@plugin.cli_command(
    "strategy delete",
    "Delete a saved strategy",
    arguments=(
        CliArgument("name", help="Saved strategy name"),
        CliArgument("--json", flag=True, help="Print the full result as JSON"),
    ),
)
def strategy_delete_cli(ctx: CliContext, args) -> CliResult:
    return _cli.delete(ctx, args)


__all__ = [
    "BacktestParams",
    "DeleteParams",
    "GetParams",
    "ListParams",
    "SaveParams",
    "TOOLSET",
    "ToolError",
    "ToolParams",
    "WalkForwardParams",
    "plugin",
    "strategy",
    "strategy_backtest",
    "strategy_backtest_cli",
    "strategy_delete",
    "strategy_delete_cli",
    "strategy_list",
    "strategy_list_cli",
    "strategy_save",
    "strategy_save_cli",
    "strategy_show_cli",
    "strategy_get",
    "strategy_walk_forward",
    "strategy_walk_forward_cli",
]
