# Strategy Lab for Eva

Strategy Lab is a YAML rule strategy backtester for Eva's finance suite. Define an indicator set and entry/exit rules in a small YAML document (or pick a built-in template), run it over one symbol's OHLCV history or a user CSV, and get fills, closed trades, an equity summary and a full metric block — then stress the parameters with a rolling walk-forward grid search.

Signals use **closed bars only**: indicators are streaming state machines and a rule that fires at bar *t*'s close fills at bar *t+1*'s open. Backtests are hypothetical, place no orders and are not investment advice.

---

## Install and enable

```bash
eva plugins install <catalog-name> --enable          # from the Eva Market catalog
eva plugins validate /path/to/strategy-lab --require-sdk
eva plugins doctor /path/to/strategy-lab
```

In the first-party monorepo, validate from the plugin directory:

```bash
eva plugins validate /srv/eva-market/plugins/strategy-lab --require-sdk
eva plugins manifest /srv/eva-market/plugins/strategy-lab --check
eva plugins doctor /srv/eva-market/plugins/strategy-lab
```

No Python dependencies beyond the standard library and the SDK (`hermes_sdk`). No subprocesses, no background work, no telemetry.

---

## Tools (toolset `strategy`)

| Tool | Purpose |
| --- | --- |
| `strategy_list` | Built-in templates, the full YAML rule schema, saved strategies and the execution model |
| `strategy_backtest` | Run a strategy (template, saved name, or inline YAML) over one symbol's history or a CSV; returns fills, trades, equity summary, metrics |
| `strategy_walk_forward` | Rolling train/test windows: grid-optimise on train, evaluate the chosen parameters out of sample on test |
| `strategy_save` | Validate and store a user YAML strategy under a name (SQLite) |
| `strategy_get` | Read a saved strategy (or a built-in template) |
| `strategy_delete` | Delete a saved strategy |

### `strategy_list`

Arguments: `include_yaml` (bool, default `true`).

Returns `templates` (name, title, summary and full YAML for `buy_hold`, `ma_cross`, `ma_trend`, `rsi_mean_reversion`, `dual_momentum`), `saved` (name, description, timestamps), `saved_count`, `schema` (top-level keys, indicator types, operands, rule forms, risk overlay, risk-off block, an example and limits), `execution_model`, `indicator_types`, `objectives` and `warnings`.

### `strategy_backtest`

| Argument | Type | Default | Meaning |
| --- | --- | --- | --- |
| `symbol` | string | — | Ticker or pair: `BTC-USD`, `ETH-USD`, bare `BTC`, `BTC/USD`; equities/ETFs (`AAPL`, `SPY`, `AGG`) need an equity data key. Required unless `data_path` is given. |
| `strategy` | string | — | Template name (`buy_hold`, `ma_cross`, `ma_trend`, `rsi_mean_reversion`, `dual_momentum`) or a saved name. Provide this or `yaml`. |
| `yaml` | string | — | Inline strategy YAML (schema below). Provide this or `strategy`. |
| `data_path` | string | — | CSV file (`date`/`time`/`timestamp`, `open`, `high`, `low`, `close`, optional `volume`). Read only after `services.policy.check_read` allows it. |
| `risk_off_data_path` | string | — | CSV for the risk-off asset when `data_path` is used with a `risk_off` strategy. |
| `interval` | string | `1d` | Crypto: `1h`, `4h`, `6h`, `1d`, `1w`. Equities: `1d`, `1w` (weekly aggregated locally from daily bars). Ignored for CSV. |
| `asset_class` | `auto`/`crypto`/`equity` | `auto` | `auto` treats hyphenated pairs and known crypto bases (BTC, ETH, SOL, ...) as crypto and other tickers as equities. |
| `max_bars` | int 50–5000 | setting `default_max_bars` (1000) | Most recent N bars to load. |
| `risk_off_symbol` | string | YAML value | Override the risk-off symbol for a strategy with a `risk_off` block. |
| `fees_bps` | float 0–1000 | setting `fees_bps` (10) | Fee on executed notional per side. |
| `slippage_bps` | float 0–1000 | setting `slippage_bps` (5) | Adverse price move per side: buy at `open × (1 + slip)`, sell at `open × (1 − slip)`. |
| `initial_cash` | float > 0 | setting `initial_cash` (10000) | Starting capital. |
| `risk_free_rate` | float | setting `risk_free_rate` (0.04) | Annual rate used by Sharpe/Sortino. |
| `include_trades`, `include_fills` | bool | `true` | Include the trade/fill lists (metrics always use all of them). |
| `include_equity_curve` | bool | `false` | Include the per-bar equity curve. |
| `max_rows` | int 1–2000 | 200 | Cap on trades and fills returned. |

Returns:

* `symbol`, `generated_at`, `strategy` (`name`, `source` = template/saved/inline, `description`, `yaml`, `summary`), `data` (`symbol`, `source`, `label`, `delay`, `interval`, `bars`, `first_bar`, `last_bar`, `fetched_at`, `cache` = `hit`/`miss`/`stale`/`none`, `stale`, `warnings`), `risk_off_data` (when used), `costs`, `equity_summary`, `metrics`, `trades`, `trade_count`, `trades_truncated`, `fills`, `fill_count`, `fills_truncated`, `notes`, `warnings`, `assumptions`.
* `equity_summary`: `initial_equity`, `final_equity`, `total_return`, `total_return_percent`, `peak_equity`, `trough_equity`, `bars`, `start_date`, `end_date`, `first_fill_date`, `last_fill_date`, `open_position` (asset, entry date/price, units, mark price, unrealized pnl/return), `unexecuted_signal` (a signal on the last closed bar that has no next open to fill).
* `metrics`: `total_return`, `total_return_percent`, `cagr`, `cagr_percent`, `annualized_volatility`, `annualized_volatility_percent`, `sharpe`, `sortino`, `calmar`, `max_drawdown`, `max_drawdown_percent`, `max_drawdown_peak_date`, `max_drawdown_trough_date`, `max_drawdown_recovery_date`, `hit_rate`, `hit_rate_percent`, `profit_factor` (+ `profit_factor_note` when undefined), `exposure`, `exposure_percent`, `primary_exposure`, `primary_exposure_percent`, `risk_off_exposure`, `risk_off_exposure_percent`, `turnover`, `turnover_per_year`, `trade_count`, `winning_trades`, `losing_trades`, `fill_count`, `initial_equity`, `final_equity`, `total_fees`, `total_slippage`, `total_costs`, `fees_bps`, `slippage_bps`, `risk_free_rate`, `bars`, `return_observations`, `years`, `periods_per_year`.
* Each trade (closed round trip): `asset`, `entry_date`, `exit_date`, `entry_index`, `exit_index`, `entry_price`, `exit_price`, `units`, `entry_cost`, `proceeds`, `pnl`, `return`, `return_percent`, `bars_held`, `entry_reason`, `exit_reason`, `fees`, `slippage_cost`.
* Each fill: `index`, `date`, `asset`, `side` (`buy`/`sell`), `open`, `price` (fill), `units`, `notional`, `fee`, `slippage_cost`, `cash_after`, `reason` (`entry`, `exit`, `stop_loss`, `take_profit`, `trailing_stop`, `risk_off_entry`, `risk_off_exit`, `rotate_to_risk_off`, `rotate_to_primary`).

`None` means the statistic is undefined for the sample (e.g. Sharpe with zero volatility, profit factor with no losing trades).

### `strategy_walk_forward`

Same data/cost arguments as `strategy_backtest` plus:

| Argument | Type | Default | Meaning |
| --- | --- | --- | --- |
| `grid` | mapping path → [numbers] | required | Strategy YAML paths to optimise, e.g. `{"indicators.fast.period": [10, 20], "indicators.slow.period": [50, 100]}`. Max 64 combinations. |
| `train_bars` | int ≥ 10 | 252 | Bars per train window. |
| `test_bars` | int ≥ 2 | 63 | Bars per out-of-sample test window. |
| `step_bars` | int ≥ 1 | `test_bars` | Bars to advance between windows. |
| `objective` | `sharpe`/`total_return`/`cagr`/`calmar` | `sharpe` | Train metric maximised; ties break on higher total return, then grid order. |
| `include_windows` | bool | `true` | Include the per-window records. |

Returns `walk_forward`: `objective`, `train_bars`, `test_bars`, `step_bars`, `grid`, `grid_size`, `windows_total`, `windows_valid`, `windows` and `oos_aggregate`.

* Per window: `window`, `status` (`ok` or `no_valid_parameters`), `train_start`/`train_end`/`test_start`/`test_end`, `best_params`, `train_score`, `train_metrics` (compact), `test_metrics` (full metric block), `test_equity_summary`, `test_trades` (up to 50), `test_trades_truncated`, `warnings`, `skipped_combinations`.
* `oos_aggregate`: `windows`, `windows_total`, `positive_windows`, `negative_windows`, `flat_windows`, `window_win_rate`, `evaluated_bars`, `metrics` (test returns compounded in order into one out-of-sample equity curve) and `equity_summary`.

### `strategy_save`, `strategy_get`, `strategy_delete`

* `strategy_save(name, yaml, description=None, overwrite=True)` — validates the YAML first (a `name:` inside the YAML, if present, must equal `name`; template names are reserved), stores it verbatim in SQLite, returns `saved`, `name`, `created`, `description`, timestamps, `summary` and `yaml`. `overwrite=false` raises `already_exists` instead of replacing.
* `strategy_get(name)` — returns `found`, `name`, `source` (`saved` or `template`), `saved`, `description`, timestamps, `yaml`, `summary`. Unknown → `not_found`.
* `strategy_delete(name)` — deletes a saved strategy; templates cannot be deleted; unknown → `not_found`.

Tool errors come back as `{"error": message, "reason": ...}` with reasons such as `invalid_arguments`, `invalid_strategy`, `unknown_strategy`, `not_found`, `already_exists`, `no_data`, `data_unavailable`, `read_denied`, `storage_unavailable`, `grid_too_large`.

---

## CLI

```text
eva strategy list [--json]
eva strategy backtest [SYMBOL] (--strategy NAME | --yaml TEXT | --yaml-file PATH) [--csv PATH] [--risk-off-csv PATH]
                       [--interval 1d] [--asset-class auto|crypto|equity] [--max-bars N] [--risk-off SYMBOL]
                       [--fees-bps N] [--slippage-bps N] [--initial-cash N] [--risk-free-rate N]
                       [--equity-curve] [--json]
eva strategy walk-forward [SYMBOL] (--strategy NAME | --yaml TEXT | --yaml-file PATH) --grid "path=a,b;path=c"
                       [--csv PATH] [--risk-off-csv PATH] [--train-bars 252] [--test-bars 63] [--step-bars N]
                       [--objective sharpe|total_return|cagr|calmar] [--no-windows] [--json]
eva strategy save NAME (--file PATH | --yaml TEXT) [--description TEXT] [--no-overwrite] [--json]
eva strategy show NAME [--json]
eva strategy delete NAME [--json]
```

`--grid` accepts `path=value1,value2;path=value3` or a JSON object (`'{"indicators.fast.period": [10, 20]}'`); `--grid-file` reads the same syntax from a file (policy-checked). Text output prints a compact summary (equity line, drawdown with dates, trade table, warnings); `--json` prints the full tool result.

Example:

```bash
eva strategy backtest BTC-USD --strategy ma_cross --max-bars 420
eva strategy backtest SYN --yaml-file ./my_strategy.yaml --csv ./prices.csv
eva strategy walk-forward BTC-USD --strategy ma_cross \
    --grid "indicators.fast.period=10,20;indicators.slow.period=50,100" \
    --train-bars 180 --test-bars 60 --objective sharpe
eva strategy save dip_buy --file ./dip_buy.yaml --description "RSI dip buyer"
eva strategy show dip_buy
eva strategy delete dip_buy
```

---

## Strategy YAML schema

```yaml
version: 1                     # optional; must be 1
name: ma_cross                 # optional (1-64 chars: letters, digits, '_' or '-')
description: ...               # optional note (max 500 chars)
risk_off:                      # optional defensive asset
  symbol: AGG                  # required when the block is present
  entry: {always: true}        # optional rule (default always true)
  exit: {left: ro_roc, op: "<=", value: 0}   # optional rule
indicators:                    # optional; at most 24
  fast: {type: sma, period: 20}
  slow: {type: sma, period: 50}
  rsi14: {type: rsi, period: 14}
entry: {cross_above: [fast, slow]}           # required rule
exit: {cross_below: [fast, slow]}            # optional rule
risk:                          # optional overlay while holding the primary asset
  stop_loss_pct: 0.08
  take_profit_pct: 0.25
  trailing_stop_pct: 0.10
```

**Indicators** (`id` → `{type, period, source, on}`):

| Type | Value | Needs |
| --- | --- | --- |
| `sma` | simple moving average of `source` | `period` bars |
| `ema` | exponential moving average, seeded with the first `period`-bar SMA | `period` bars |
| `rsi` | Wilder's RSI (0–100) | `period + 1` bars |
| `roc` | rate of change as a fraction (`0.12` = +12%) | `period + 1` bars |
| `atr` | Wilder's average true range (no `source`) | `period` bars |

`period` is a whole number 1–5000. `source` is `open`, `high`, `low`, `close` (default) or `volume`. `on` is `primary` (default) or `risk_off` (computed on the risk-off asset; requires a `risk_off` block). Indicator ids are letters/digits/`_`, and cannot be price fields or rule keywords.

**Operands**: a number (`30`, `0.05`), a series name (price field `open`/`high`/`low`/`close`/`volume` or an indicator id), or `{const: number}`. Inside `entry`/`exit`, price fields refer to the primary asset's bar; inside `risk_off.entry`/`risk_off.exit`, price fields refer to the risk-off asset's bar.

**Rules** (a mapping in exactly one form):

```yaml
{all: [rule, ...]}                    # every child true
{any: [rule, ...]}                    # at least one child true
{not: rule}                           # negation
{always: true|false}                  # constant
{cross_above: [left, right]}          # left was <= right last bar and is > right now
{cross_below: [left, right]}          # left was >= right last bar and is < right now
{left: operand, op: ">", right: operand}     # op: > >= < <= == !=
{indicator: rsi14, op: "<", value: 30}       # shorthand: series + numeric value
```

Evaluation is **three-valued**: if any operand is unavailable (indicator still warming up) a comparison is *unknown*, not false. `all` is false if any child is false and unknown if none is false but one is unknown; `any` is true if any child is true and unknown otherwise; `not` of unknown is unknown. A rule only fires on a definite `true`, so a strategy never trades before its indicators exist.

**Risk overlay** (primary asset only, fractions: `0.08` = 8%):

* `stop_loss_pct` — exit signal when the close ≤ entry fill price × (1 − stop_loss_pct).
* `take_profit_pct` — exit signal when the close ≥ entry fill price × (1 + take_profit_pct).
* `trailing_stop_pct` — exit signal when the close ≤ highest close since entry × (1 − trailing_stop_pct).

All are checked on closed bars and fill at the next open. Priority when several fire on the same bar: `stop_loss` > `trailing_stop` > `take_profit` > the `exit` rule.

**Risk-off block**: a second series aligned on common timestamps. While holding the primary asset, if the exit rule or a risk stop fires and `risk_off.entry` is true, the engine rotates into the risk-off asset at the same next open; if `risk_off.entry` is false it goes to cash. While in the risk-off asset, the primary `entry` rule rotates back to the primary asset; otherwise `risk_off.exit` (if any) moves to cash. When flat, the primary `entry` rule wins, else `risk_off.entry` is checked (so a default `{always: true}` risk-off entry means "hold the defensive asset whenever not in the primary").

**YAML subset**: block mappings and sequences, single-line flow lists/maps (`[a, b]`, `{k: v}`), quoted and plain scalars, comments. Anchors/aliases, tags, block scalars (`|`, `>`), multi-line flow collections and tabs for indentation are rejected with a line-numbered error.

---

## Execution model and honest assumptions

Every backtest carries the full `assumptions` list in its result; the short version:

1. **Closed bars only.** Indicators are streaming state machines fed one bar at a time; bar *t* is evaluated after it closes and a signal fills at the **open of bar t+1**. Changing future bars cannot change any earlier fill or equity point (the test suite asserts this prefix property).
2. **Warm-up is not traded.** A rule is unknown until its indicators are ready. `buy_hold` therefore buys at the *second* bar's open, not the first bar's close. If a series is shorter than the warm-up, the result says so and produces no trades.
3. **Costs.** `fees_bps` is charged on executed notional at every fill per side; `slippage_bps` moves the fill price against you (buy at `open × (1+slip)`, sell at `open × (1−slip)`). Rotations pay both sides.
4. **Sizing.** All-in (100% of cash) long or flat, fractional units. No leverage, no short selling, no margin, no taxes, no dividends (price return only).
5. **Stops are close-based.** Stop-loss, trailing-stop and take-profit are evaluated on closes, not intrabar highs/lows, and exit at the next open — a gap can fill far below a stop level.
6. **Metric definitions.** Returns are simple period returns of the equity curve. `periods_per_year = return observations / years`, so annualisation follows the actual bar frequency (≈365 daily crypto, ≈252 daily equities, 52 weekly, 8760 hourly). Volatility = sample stdev × √periods_per_year. Sharpe = mean excess return / stdev of excess returns × √periods_per_year, with per-period risk-free = `risk_free_rate / periods_per_year` (simple, not compounded). Sortino uses downside deviation over all periods: `sqrt(mean(min(0, excess)^2))`. Max drawdown is the largest peak-to-trough decline (positive fraction) with peak, trough and recovery dates. Calmar = CAGR / max drawdown. Hit rate and profit factor use closed round trips only (an open position at the end is reported separately and not counted). Exposure = share of bars ending with a position. Turnover = total filled notional / mean equity.
7. **Dataset bias.** One symbol's history is used as supplied: the symbol was chosen today (survivorship and selection bias), corporate actions are not corrected, and provider data may be delayed, unadjusted or partial. Free tiers: Coinbase returns at most 300 candles per request (the plugin paginates), Kraken 720 bars per request, Alpha Vantage compact 100 daily bars.
8. **Hypothetical.** Backtests are one historical path, ignore market impact, liquidity, borrow and taxes; past performance does not predict future results. No orders are placed and nothing here is investment advice.

---

## Data sources and disclosure

| Source | Symbols | Key | Notes |
| --- | --- | --- | --- |
| Coinbase Exchange public candles (`api.exchange.coinbase.com`) | crypto | none | 300 candles/request, paginated; `1h`, `6h`, `1d`; `delay: realtime` |
| Kraken public OHLC (`api.kraken.com`) | crypto | none | fallback, or first for `4h`/`1w`; 720 bars/request; `XBT`/`XDG` pair aliases |
| Twelve Data (`api.twelvedata.com`) | equities/ETFs | `EVA_FINANCE_TWELVE_DATA_API_KEY` | first equity provider; daily; up to 5000 bars; `delay: eod` |
| FMP (`financialmodelingprep.com`) | equities/ETFs | `EVA_FINANCE_FMP_API_KEY` | second equity provider; `historical-price-eod/full` |
| Alpha Vantage (`www.alphavantage.co`) | equities/ETFs | `EVA_FINANCE_ALPHA_VANTAGE_API_KEY` | last fallback; compact = 100 daily bars |
| CSV (`data_path`) | anything | none | policy-checked read; `delay: n/a`; values used exactly as given |

* The last, not-yet-closed candle from a provider is dropped with a warning so nothing fills on a partial bar.
* Equity data is only fetched when a key is configured; with no key the tool explains which of the three `optional_env` names to set (or to use a CSV). Keys are read via `services.secrets`, travel only in provider query strings, are never logged or echoed, and are scrubbed from error messages.
* Every HTTP call goes through `services.http.request` (HTTPS GET only). Responses and saved strategies live in one SQLite file, `strategy-lab.sqlite3`, under `services.data_dir`; CSV files and `--yaml-file` paths are read only after `services.policy.check_read` allows them. Nothing else is written, no subprocesses run, there is no telemetry and no self-updating.

---

## Settings (`config_schema`)

| Setting | Type | Default | Meaning |
| --- | --- | --- | --- |
| `fees_bps` | float | 10.0 | Fee in basis points per side |
| `slippage_bps` | float | 5.0 | Adverse slippage in basis points per side |
| `risk_free_rate` | float | 0.04 | Annual risk-free rate for Sharpe/Sortino |
| `initial_cash` | float | 10000.0 | Starting capital |
| `history_cache_ttl_seconds` | int | 21600 | Fresh cache TTL for OHLCV responses (0 disables cache + stale fallback) |
| `stale_cache_ttl_seconds` | int | 604800 | How long an expired cache may be served as `stale` after provider failure |
| `default_max_bars` | int | 1000 | Bars loaded when `max_bars` is omitted |
| `request_interval_ms` | int | 300 | Pause between paginated provider requests (Kraken allows ~1 req/s) |
| `max_walk_forward_windows` | int | 24 | Cap on rolling windows per walk-forward run |
| `max_grid_combinations` | int | 64 | Cap on grid combinations per walk-forward run |

Set one with `eva config set --force plugins.entries.strategy-lab.settings.fees_bps 15`.

---

## Storage

`strategy-lab.sqlite3` under the plugin data directory (`services.data_dir`) holds:

* `cache` — OHLCV responses keyed by asset class, symbol, interval and `max_bars` (with TTL and stale fallback).
* `strategies` — saved YAML strategies (`name`, `yaml`, `description`, `created_at`, `updated_at`).

Cache reads/writes are silently skipped when host policy denies them. Saved-strategy writes fail loudly with `storage_unavailable`; `strategy_list` still works and reports the warning.

---

## Development and tests

The suite is 100% offline: every network call is served by an in-memory `FakeHttp` wired into `hermes_sdk.testing.FakeServices`, with trimmed real Coinbase/Kraken fixtures and a synthetic CSV. Run it from the Eva checkout with the runtime interpreter:

```bash
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/*/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/strategy-lab/tests -q
```

Fixtures in `tests/fixtures/`:

* `coinbase_btc_daily.json` — 420 real daily BTC-USD candles from Coinbase Exchange (2025-11-07 → 2026-12-31, newest first; captured live and trimmed).
* `kraken_xbtusd_daily.json` — 150 real daily XBTUSD bars from Kraken (2026-08-04 → 2026-12-31).
* `synthetic_daily.csv` — 260 deterministic daily bars (three up-legs, three corrections) that make the templates trade.
* `synthetic_risk_off.csv` — a matching 260-bar defensive series.
* `synthetic_twelvedata_aapl.json`, `synthetic_fmp_aapl.json`, `synthetic_alphavantage_aapl.json` — synthetic payloads in each equity provider's real shape, for offline parser tests.

Platform: pure standard-library Python (NetBSD 11.1 primary; FreeBSD, Linux and Adamantium compatible — no OS-specific code, no compiled extensions).

---

## Limitations and deliberate scope choices

* **One asset long/flat.** No shorting, leverage, multi-asset portfolios (beyond the optional single risk-off asset), position sizing rules, or rebalancing between more than one risky asset.
* **Close-based everything.** Signals and stops act on closed bars and fill at the next open; no intrabar fills, no limit/stop orders, no partial fills.
* **Single time series per symbol.** Crypto history is limited by the provider's page size (the plugin paginates Coinbase up to `max_bars`); free equity tiers have credit limits and Alpha Vantage compact is 100 bars.
* **Walk-forward is one path.** Rolling grid search reduces but does not remove overfitting; short train windows and large grids are still optimistic, and gaps between windows are untested and excluded from aggregate metrics.
* **No corporate-action adjustment, no dividends, no survivorship correction.** Equity data is used as delivered.
* **YAML subset.** Strategy files must stay inside the documented subset (no anchors, block scalars or multi-line flow collections).
* **No order execution, no broker integration, no recommendations.** Strategy Lab is a calculator.

---

## Disclaimer

Strategy Lab produces hypothetical simulations from historical data. It does not know the future, does not account for your circumstances, and does not place orders. Nothing in its output is investment, tax or legal advice. Past performance does not predict future results. You are responsible for verifying any data, strategy or conclusion before acting on it.
