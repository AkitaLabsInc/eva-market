"""Options Lab for Eva — option chains, Black-Scholes analytics and income screens.

Tools (toolset ``options``):
- ``options_chain``     option-chain rows (strike, expiry, type, bid/ask/last, volume,
                        open interest, IV, delta/gamma/theta/vega/rho) with source, as_of,
                        delay label, filters and pagination
- ``options_summary``   underlying price, per-expiry DTE, put/call ratios, totals, max pain,
                        ATM IV and IV rank/percentile from the plugin's own daily snapshots
- ``options_greeks``    Black-Scholes price, greeks, implied-volatility solve, quoted vs
                        fair value and intrinsic/time value (standalone or chain lookup)
- ``options_screener``  covered-call and cash-secured-put candidates ranked by annualised
                        static return with downside protection, delta target, DTE and liquidity filters
- ``options_unusual``   unusual volume vs open-interest rows, ranked

CLI: ``eva options summary | chain | greeks | screener | unusual``.

US equity/index chains come from Cboe's public delayed-quotes JSON (keyless; 15-minute
delayed during US market hours) with optional marketdata.app fallback when
``EVA_FINANCE_MARKETDATA_API_KEY`` is set. Crypto chains use Deribit's public API
(keyless, realtime; BTC, ETH and USDC option currencies; EUR is not offered there).
Black-Scholes is pure-stdlib math. All HTTP goes through ``services.http.request``;
responses and the rolling IV snapshot history live in one SQLite file under
``services.data_dir``. Read-only: no orders, no broker, not investment advice.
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
    ChainParams,
    GreeksParams,
    ScreenerParams,
    SummaryParams,
    UnusualParams,
)

plugin = Plugin()

TOOLSET = "options"


@plugin.tool(
    toolset=TOOLSET,
    emoji="📋",
    summary="Option chain rows with IV, coin greeks and honest source/delay labels",
)
def options_chain(ctx: ToolCall, args: ChainParams) -> object:
    """Return option-chain rows for one underlying, sorted by expiry, strike and type.

    US equity/index symbols (AAPL, SPY, SPX, ^SPX, _SPX) use Cboe's keyless delayed
    quotes (15-minute delayed during US market hours; after the close the last
    disseminated values) and fall back to marketdata.app only when
    EVA_FINANCE_MARKETDATA_API_KEY is configured. Crypto symbols (BTC, ETH, USDC;
    BTC-USD/ETH-USD accepted) use Deribit's keyless public API (realtime). Every
    result carries `source`, `source_name`, `delay` ('delayed', 'realtime' or 'eod'),
    `delay_minutes`, `as_of` (provider timestamp, UTC) and `fetched_at`; if a provider
    fails and a cached snapshot exists it is served with `stale: true` and `stale_note`.

    Filters: `expiry` (YYYY-MM-DD), `option_type` (call/put/both), `min_strike`,
    `max_strike`, `min_dte`, `max_dte`, `min_open_interest`, `min_volume`. Pagination:
    `limit` (default 50, clamped to the `max_rows` setting, default 500) and `offset`;
    the result reports `count` (filtered total), `returned`, `has_more`, `next_offset`,
    `contracts_total` (all live contracts) and `expiries_available`. Expired contracts
    (expiry before the quote date) are excluded.

    Each row has: symbol (OCC symbol or Deribit instrument), root, type ('call'/'put'),
    expiry, dte (calendar days), strike, bid, bid_size, ask, ask_size, mid, last,
    volume, open_interest, iv and iv_percent (iv is an annualised decimal fraction:
    0.24 = 24%), delta, gamma, theta (per day), vega (per 1 vol point), rho (per 1 rate
    point), greeks_source ('provider', 'computed', 'mixed' or 'none'), in_the_money,
    premium_currency (USD for US; BTC/ETH/USDC for Deribit coin-quoted premiums),
    theo (Cboe only), last_trade_time, contract_size (Deribit only).

    Cboe supplies its own greeks; marketdata.app supplies delta/gamma/theta/vega and
    rho is computed locally; Deribit omits greeks, so all five are computed locally
    from mark_iv with standard spot Black-Scholes (indicative — not Deribit's inverse
    contract model). Locally computed US greeks use the `risk_free_rate` and
    `default_dividend_yield` settings; crypto uses Deribit's per-contract interest_rate
    (usually 0). Quotes may be delayed or stale and are not investment advice; no
    orders are placed.
    """
    return _tools.handle_chain(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📊",
    summary="Option summary: put/call ratios, max pain, ATM IV and honest IV rank",
)
def options_summary(ctx: ToolCall, args: SummaryParams) -> object:
    """Summarise one underlying's option chain across expiries (or one expiry).

    Returns underlying price and per-expiry blocks sorted by expiry: expiry, dte,
    contracts, volume, open_interest, call_volume, put_volume, call_open_interest,
    put_open_interest, put_call_volume_ratio, put_call_oi_ratio (null when the call
    denominator is zero), max_pain (strike minimising total in-the-money OI payout at
    expiry), and atm_iv ({strike, iv, iv_percent, source: 'call+put'/'call'/'put',
    method: 'nearest_strike_to_spot'} or null). `totals` aggregates volume, open
    interest and put/call ratios over the included expiries; `atm_iv` is the headline
    from the nearest expiry with a valid ATM IV. Cboe's `iv30` (30-day implied
    volatility index) is exposed as `underlying_iv30` (decimal) when available.

    IV rank and percentile are computed from the plugin's own rolling daily SQLite
    snapshot history (one ATM-IV snapshot per symbol, source and UTC observation date,
    trailing `iv_rank_window_days` days, default 365). It is NOT exchange-provided
    data: `status` is 'insufficient_history' with null value/percentile and a clear
    `samples`/`min_samples`/`needed` note until at least `iv_rank_min_samples` distinct
    days (default 20) exist, 'ok' once enough history is accumulated (IV rank =
    (current − low)/(high − low) × 100; percentile = share of daily snapshots at or
    below current), or 'unavailable' when no ATM IV exists. Every call with an ATM IV
    records/updates that day's snapshot (`snapshot.recorded` says whether storage
    accepted it; policy denial does not fail the summary). Keep calling the summary on
    different days to build history.

    Includes source/source_name/delay/delay_minutes/as_of/fetched_at/stale labels;
    chain quotes may be delayed or end-of-day and are not investment advice.
    """
    return _tools.handle_summary(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧮",
    summary="Black-Scholes price, greeks, IV solve and quoted vs fair value",
)
def options_greeks(ctx: ToolCall, args: GreeksParams) -> object:
    """Price a European option with Black-Scholes and solve its implied volatility.

    Two modes:
    1. Standalone calculation: pass `underlying_price` (spot), `strike`,
       `option_type`, `expiry` or `dte`, and either `volatility` (annualised decimal,
       0.25 = 25%) or `market_price` (quoted premium) or both.
    2. Listed-contract lookup: pass `symbol` with `strike`, `option_type` and
       `expiry`/`dte`; the chain supplies the underlying price, the contract's quote
       (mid, else last) and its provider IV. Supplying `underlying_price` /
       `market_price` / `volatility` overrides those inputs. Multiple matches (e.g.
       SPX vs SPXW roots) prefer the requested root and are noted.

    Returns: symbol, contract_symbol, option_type, style ('european'), pricing_model,
    spot, strike, expiry, days_to_expiry, time_to_expiry_years, risk_free_rate,
    dividend_yield, volatility_used and volatility_source ('user', 'provider_iv' or
    'solved_from_price'), provider_iv, implied_volatility and
    implied_volatility_percent (solved from the quoted/market price; null when no
    price was available or the solve failed), iv_solution {status, iv, method,
    iterations, converged, reason, source}, quoted_price and quoted_source
    ('explicit', 'chain_mid', 'chain_last'), fair_value, quoted_vs_fair {fair_value_basis,
    difference, difference_percent} (fair value uses user volatility, else provider IV,
    else the solved IV — in the last case it equals the quote by construction),
    intrinsic_value, time_value, time_value_basis ('quoted' or 'fair_value'),
    fair_intrinsic_value, fair_time_value, price, delta, gamma, theta, vega, rho and
    greeks_units.

    Greek units: delta/gamma per 1.00 underlying move; theta per calendar day; vega per
    1 percentage point of volatility; rho per 1 percentage point of rate. `expiry`
    uses the 16:00 New York settlement moment (21:00 UTC fallback when tzdata is
    absent); `dte` uses dte/365 years. `risk_free_rate` defaults to the
    `risk_free_rate` setting (0.04); `dividend_yield` defaults to the
    `default_dividend_yield` setting (0.0). Implied-volatility solving is a
    Newton/bisection hybrid within 0.000001%–500% vol; prices below no-arbitrage
    bounds or above that range return a reason instead of a fabricated IV. Model
    output is not investment advice; no orders are placed.
    """
    return _tools.handle_greeks(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🪙",
    summary="Covered-call and cash-secured-put candidates ranked by annualised return",
)
def options_screener(ctx: ToolCall, args: ScreenerParams) -> object:
    """Screen a share-settled US equity/ETF option chain for income candidates.

    `strategy` is 'covered_call' (sells calls near +target_delta) or
    'cash_secured_put' (sells puts near −target_delta). Index chains (SPX/NDX etc.,
    cash-settled with no shares) and Deribit crypto chains (coin-settled) are rejected
    with a clear error. Filters: `expiry` (exact date, overrides the DTE range) or
    `min_dte`/`max_dte` (defaults 14–45), `target_delta` magnitude (default 0.30) ±
    `delta_tolerance` (default 0.15), `min_open_interest` (default 100), `min_volume`
    (default 10), positive bid required, and `limit` (default 10, max 100).

    Sell-side premium is the bid (conservative); mid and ask are included. For US
    equity/ETF options the multiplier is assumed to be 100 shares per contract.
    Metrics per candidate: premium, premium_per_contract, breakeven, static_return
    and static_return_percent, annualized_static_return and
    annualized_static_return_percent, return_if_unchanged,
    annualized_return_if_unchanged, downside_protection and
    downside_protection_percent, otm_percent, collateral_per_contract,
    max_profit_per_contract, delta_target_distance, rank, plus the chain row fields
    (contract_symbol, expiry, dte, strike, bid/ask/mid/last, volume, open_interest,
    iv, iv_percent, delta/gamma/theta/vega, greeks_source, in_the_money).

    Definitions: covered call static return = (bid + strike − spot) / spot (return if
    called at the strike); cash-secured put static return = bid / strike (return on
    cash collateral if it expires worthless); annualised = static return × 365 / DTE
    (simple, null for 0 DTE), before fees, taxes, dividends, early assignment and share
    price changes. Downside protection = bid / spot for covered calls and
    (spot − (strike − bid)) / spot for cash-secured puts (the fall in the underlying
    before the position breaks even). Candidates are ranked by annualised static
    return (then delta closeness). Returns source/delay/as_of labels; not investment
    advice; no orders are placed.
    """
    return _tools.handle_screener(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="⚡",
    summary="Unusual option volume vs open interest, ranked",
)
def options_unusual(ctx: ToolCall, args: UnusualParams) -> object:
    """Rank contracts whose volume is unusual relative to open interest.

    Works for US equity/index chains (Cboe delayed, marketdata.app fallback) and
    Deribit crypto chains. Filters: `expiry` (YYYY-MM-DD), `option_type`
    (call/put/both), `min_volume` (default 50) and `min_volume_oi_ratio` (default
    1.0). `volume_oi_ratio = volume / max(open_interest, 1)`: contracts with zero
    open interest are ranked on volume alone and flagged `open_interest_zero`.
    Rows are sorted by volume_oi_ratio then volume, ranked (`unusual_rank` 1..N) and
    cut at `limit` (default 20, max 100).

    Each row: contract_symbol, root, type, expiry, dte, strike, volume,
    open_interest, volume_oi_ratio, open_interest_zero, iv, iv_percent, bid, ask, mid,
    last, delta, in_the_money, premium_currency, estimated_premium_turnover (mid ×
    volume × 100 for US equity/ETF options; null for crypto coin-quoted contracts) and
    unusual_rank. The result reports candidate_count, returned, has_more, filters and
    honest source/delay/as_of labels. High volume against open interest can be new
    positioning, rolls, hedging or closing trades — not a directional signal, and not
    investment advice. No orders are placed.
    """
    return _tools.handle_unusual(ctx.services, args)


# ── CLI: eva options summary | chain | greeks | screener | unusual ────────────


@plugin.cli_command("options", "Option chains, Black-Scholes analytics and income screens")
def options(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "options summary",
    "Option summary: put/call ratios, max pain, ATM IV and accumulated IV rank",
    arguments=(
        CliArgument("symbol", help="Underlying symbol (AAPL, SPX, ^SPX, BTC, ETH, ...)"),
        CliArgument("--provider", help="auto, cboe, deribit or marketdata"),
        CliArgument("--expiry", help="Optional expiry YYYY-MM-DD"),
    ),
)
def options_summary_cli(ctx: CliContext, args) -> CliResult:
    return _cli.summary(ctx, args)


@plugin.cli_command(
    "options chain",
    "Option chain rows with bid/ask/IV, greeks and source/delay labels",
    arguments=(
        CliArgument("symbol", help="Underlying symbol (AAPL, SPY, SPX, ^SPX, BTC, ETH, ...)"),
        CliArgument("--provider", help="auto, cboe, deribit or marketdata"),
        CliArgument("--expiry", help="Expiry YYYY-MM-DD"),
        CliArgument("--type", choices=("call", "put", "both"), default="both", help="Option type filter"),
        CliArgument("--min-strike", kind=float, help="Minimum strike"),
        CliArgument("--max-strike", kind=float, help="Maximum strike"),
        CliArgument("--min-dte", kind=int, help="Minimum days to expiry"),
        CliArgument("--max-dte", kind=int, help="Maximum days to expiry"),
        CliArgument("--min-oi", kind=float, help="Minimum open interest"),
        CliArgument("--min-volume", kind=float, help="Minimum volume"),
        CliArgument("--limit", kind=int, default=50, help="Rows per page (default 50)"),
        CliArgument("--offset", kind=int, default=0, help="Rows to skip (pagination)"),
    ),
)
def options_chain_cli(ctx: CliContext, args) -> CliResult:
    return _cli.chain(ctx, args)


@plugin.cli_command(
    "options greeks",
    "Black-Scholes price, greeks, implied volatility and quoted vs fair value",
    arguments=(
        CliArgument("symbol", optional=True, help="Optional underlying symbol for chain lookup"),
        CliArgument("--strike", kind=float, help="Strike price (required)"),
        CliArgument("--expiry", help="Expiry YYYY-MM-DD"),
        CliArgument("--dte", kind=int, help="Days to expiry (alternative to --expiry)"),
        CliArgument("--type", choices=("call", "put"), default="call", help="call or put"),
        CliArgument("--spot", kind=float, help="Underlying price for a standalone calculation"),
        CliArgument("--price", kind=float, help="Quoted option premium (enables IV solve)"),
        CliArgument("--vol", kind=float, help="Volatility as a decimal fraction (0.25 = 25%)"),
        CliArgument("--rate", kind=float, help="Risk-free rate override (0.04 = 4%)"),
        CliArgument("--dividend-yield", kind=float, help="Continuous dividend yield (0.015 = 1.5%)"),
        CliArgument("--provider", help="auto, cboe, deribit or marketdata"),
    ),
)
def options_greeks_cli(ctx: CliContext, args) -> CliResult:
    return _cli.greeks(ctx, args)


@plugin.cli_command(
    "options screener",
    "Covered-call and cash-secured-put candidates ranked by annualised static return",
    arguments=(
        CliArgument("symbol", help="US equity/ETF ticker (e.g. AAPL, SPY)"),
        CliArgument("--provider", help="auto, cboe or marketdata"),
        CliArgument("--strategy", choices=("covered_call", "cash_secured_put"), default="covered_call", help="Income strategy"),
        CliArgument("--expiry", help="Exact expiry YYYY-MM-DD (overrides DTE range)"),
        CliArgument("--min-dte", kind=int, default=14, help="Minimum DTE (default 14)"),
        CliArgument("--max-dte", kind=int, default=45, help="Maximum DTE (default 45)"),
        CliArgument("--target-delta", kind=float, default=0.30, help="Absolute delta target (default 0.30)"),
        CliArgument("--delta-tolerance", kind=float, default=0.15, help="Delta tolerance (default 0.15)"),
        CliArgument("--min-oi", kind=float, default=100.0, help="Minimum open interest (default 100)"),
        CliArgument("--min-volume", kind=float, default=10.0, help="Minimum volume (default 10)"),
        CliArgument("--limit", kind=int, default=10, help="Maximum candidates (default 10)"),
    ),
)
def options_screener_cli(ctx: CliContext, args) -> CliResult:
    return _cli.screener(ctx, args)


@plugin.cli_command(
    "options unusual",
    "Option contracts with unusual volume relative to open interest",
    arguments=(
        CliArgument("symbol", help="Underlying symbol (AAPL, SPX, ^SPX, BTC, ETH, ...)"),
        CliArgument("--provider", help="auto, cboe, deribit or marketdata"),
        CliArgument("--expiry", help="Expiry YYYY-MM-DD"),
        CliArgument("--type", choices=("call", "put", "both"), default="both", help="Option type filter"),
        CliArgument("--min-volume", kind=float, default=50.0, help="Minimum volume (default 50)"),
        CliArgument("--min-ratio", kind=float, default=1.0, help="Minimum volume/OI ratio (default 1.0)"),
        CliArgument("--limit", kind=int, default=20, help="Maximum rows (default 20)"),
    ),
)
def options_unusual_cli(ctx: CliContext, args) -> CliResult:
    return _cli.unusual(ctx, args)


__all__ = [
    "ChainParams",
    "GreeksParams",
    "ScreenerParams",
    "SummaryParams",
    "TOOLSET",
    "ToolError",
    "ToolParams",
    "UnusualParams",
    "options",
    "options_chain",
    "options_chain_cli",
    "options_greeks",
    "options_greeks_cli",
    "options_screener",
    "options_screener_cli",
    "options_summary",
    "options_summary_cli",
    "options_unusual",
    "options_unusual_cli",
    "plugin",
]
