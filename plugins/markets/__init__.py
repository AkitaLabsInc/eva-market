"""Markets for Eva — one unified market-data layer for quotes, OHLCV history, symbol search
and FX conversion.

Tools (toolset ``markets``):
- ``market_quote``      US equities/ETFs, crypto and FX quotes with provider/delay labels
- ``market_history``    daily/weekly/monthly equity bars and keyless crypto intraday bars
- ``market_search``     symbol search (Coinbase products for crypto; keyed equity search)
- ``market_convert``    keyless daily FX conversion (Frankfurter/ECB/Bank of Canada)
- ``market_providers``  provider inventory with key env names, configured flags and limits

CLI: ``eva markets providers | quote SYMBOL[,SYMBOL...] | convert AMOUNT [FROM] TO``.

Keyless crypto uses Coinbase Exchange's public API with Kraken as fallback. Keyless FX uses
Frankfurter (api.frankfurter.dev, fallback api.frankfurter.app), the ECB daily reference XML
and the Bank of Canada Valet API. Equity data is BYO free key through Eva's declared
``optional_env`` secrets: Finnhub -> Twelve Data -> FMP -> Alpha Vantage for quotes, Twelve
Data -> FMP -> Alpha Vantage for history, Twelve Data -> Finnhub -> FMP for search.

All HTTP goes through ``services.http.request`` when the SDK provides it; the stdlib urllib
fallback applies a public-address guard. Responses are cached in SQLite under
``services.data_dir``; API keys are declared in plugin.yaml and never logged or echoed.
"""

from __future__ import annotations

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import ConvertParams, HistoryParams, QuoteParams, SearchParams

plugin = Plugin()

TOOLSET = "markets"


@plugin.tool(
    toolset=TOOLSET,
    emoji="📈",
    summary="Quote stocks, ETFs, crypto or FX pairs",
)
def market_quote(ctx: ToolCall, args: QuoteParams) -> object:
    """Quote one or more symbols across US equities/ETFs, crypto and FX.

    `symbols` is a ticker ('AAPL'), a comma-separated string ('AAPL,MSFT'), or a list.
    Crypto pairs use a dash ('BTC-USD'; a bare 'BTC' becomes BTC-USD), FX pairs use a slash
    ('EUR/USD'; 'EURUSD' and 'EURUSD=X' are accepted). With asset_class='auto' (default),
    crypto and FX pairs are detected automatically and everything else uses the profile's
    default_asset_class setting (equity by default). Pass asset_class='etf' or 'index' to
    force those equity-provider paths.

    Returns a list of quote objects with: symbol, price, currency, change, pct_change
    (percent points), previous_close, day_high, day_low, optional volume/bid/ask when the
    provider supplies them, provider, as_of (provider timestamp, UTC ISO), fetched_at (UTC
    ISO), delay ('realtime', 'delayed' or 'eod'), and stale (true when the quote's own
    timestamp is older than its freshness window or when an expired cache entry was served
    after provider failure). Fields a provider does not publish are null: keyless crypto
    tickers carry bid/ask/price/volume but no change/previous close, and FX quotes are
    daily reference rates with no intraday change/high/low.

    Crypto and FX need no API key (Coinbase Exchange with Kraken fallback; Frankfurter with
    ECB and Bank of Canada fallbacks). Equity/ETF/index quotes use the configured
    EVA_FINANCE_* keys: Finnhub (realtime) -> Twelve Data (realtime) -> FMP (eod) ->
    Alpha Vantage (eod). A symbol that no provider could price is returned as
    {"symbol": ..., "error": ...} alongside the successful quotes (a single-symbol failure
    is reported as a tool error instead). Free-tier data may be delayed, end-of-day or
    unadjusted and is not investment advice."""
    return _tools.handle_quote(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📈",
    summary="OHLCV history for stocks, ETFs and crypto",
)
def market_history(ctx: ToolCall, args: HistoryParams) -> object:
    """Return OHLCV bars for one symbol, sorted ascending by timestamp.

    Crypto history is keyless via Coinbase Exchange candles (fallback Kraken OHLC): intervals
    1m, 5m, 15m, 30m, 1h, 4h, 6h, 1d, 1w. Equity/ETF history covers daily, weekly and monthly
    bars ('1d', '1w', '1M') through Twelve Data -> FMP -> Alpha Vantage (FMP/Alpha Vantage
    daily bars are aggregated locally for weekly/monthly); intraday equity intervals are
    available only through Twelve Data. FX history is not supported — use market_convert.
    Aliases such as '1day', 'daily', '1week', '1month' are accepted.

    Each bar is {t, o, h, l, c, v}: t is the UTC ISO interval start (daily bars at 00:00:00Z),
    prices/volume are numbers or null when the provider omits them. The result is
    {symbol, asset_class, interval, bars, provider, delay, notes}: delay is 'realtime' for
    crypto and intraday equity bars, 'eod' for daily/weekly/monthly equity bars; notes explain
    resampling, bar limits and free-tier caveats. Give lookback_days, limit, or both (default
    limit 100 bars)."""
    return _tools.handle_history(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Search for tickers, crypto products or companies",
)
def market_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search for symbols by ticker fragment or name.

    Crypto search is keyless: Coinbase Exchange products (online markets, symbol e.g.
    'BTC-USD'). Equity/ETF/index search uses the first configured provider in the order
    Twelve Data (/symbol_search) -> Finnhub (/search) -> FMP (/search-symbol); FMP results do
    not distinguish ETFs/indices and are labelled 'equity'. With asset_class='auto' both
    crypto and (when a key is configured) equity results are returned together; pass
    'crypto', 'equity', 'etf' or 'index' to narrow. FX search is not available.

    Returns a list of {symbol, name, exchange, asset_class, currency?} (currency is omitted
    when the provider does not report it; exchange may be empty for Finnhub). Results are
    cached for 24 hours."""
    return _tools.handle_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="💱",
    summary="Convert currency amounts at daily reference rates",
)
def market_convert(ctx: ToolCall, args: ConvertParams) -> object:
    """Convert an amount between currencies using keyless daily reference rates.

    Providers, in order: Frankfurter (api.frankfurter.dev, fallback api.frankfurter.app;
    supports historical dates), ECB daily reference XML (latest business day only) and Bank
    of Canada Valet (daily USD/CAD only). from_currency defaults to the profile's fiat_base
    setting (USD). date is an optional YYYY-MM-DD reference date not in the future; the
    result's date is the reference date actually published by the provider (weekends and
    holidays settle on the prior business day). Same-currency conversions return rate 1 with
    provider 'identity'.

    Returns {amount, rate, converted, date, provider, delay} where delay is always 'eod'
    (daily reference rates, not live FX). All rates are cached for 6 hours; free data is
    not investment advice."""
    return _tools.handle_convert(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧾",
    summary="List market data providers and configured keys",
)
def market_providers(ctx: ToolCall) -> object:
    """List every market data provider with its capabilities, required API-key env name,
    whether that key is configured in this profile, free-tier limits and delay label.

    Returns a list of {id, kind, key_env, configured, free_limits_text, delay}. kind is a
    subset of quote/history/search/fx/crypto; key_env is null for keyless providers
    (Coinbase, Kraken, Frankfurter, ECB, Bank of Canada) and otherwise the EVA_FINANCE_*
    env name; delay is the freshest label that provider's data can carry ('realtime' or
    'eod'). Use this to see which keys to set before requesting equity data."""
    return _tools.handle_providers(ctx.services)


# ── CLI: eva markets providers | quote | convert ──────────────────────────────


@plugin.cli_command("markets", "Market data: providers, quote, convert")
def markets(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command("markets providers", "List market data providers, keys and delay labels")
def markets_providers(ctx: CliContext, args) -> CliResult:
    return _cli.providers(ctx, args)


@plugin.cli_command(
    "markets quote",
    "Quote one or more symbols (comma-separated or repeat --symbol)",
    arguments=(
        CliArgument(
            "symbols",
            help="Symbols to quote, comma-separated: AAPL,MSFT or BTC-USD or EUR/USD",
            optional=True,
        ),
        CliArgument("--symbol", help="Symbol to quote; may be repeated", repeat=True),
        CliArgument(
            "--asset-class",
            help="Asset class override (default auto)",
            choices=("auto", "equity", "crypto", "fx", "etf", "index"),
            default="auto",
        ),
    ),
)
def markets_quote(ctx: CliContext, args) -> CliResult:
    return _cli.quote(ctx, args)


@plugin.cli_command(
    "markets convert",
    "Convert an amount between currencies at daily reference rates",
    arguments=(
        CliArgument("amount", kind=float, help="Amount to convert"),
        CliArgument(
            "from_currency",
            help="Source currency (default: the profile's fiat_base, USD)",
            optional=True,
        ),
        CliArgument("to_currency", help="Target currency (or omit FROM to use fiat_base)", optional=True),
    ),
)
def markets_convert(ctx: CliContext, args) -> CliResult:
    return _cli.convert(ctx, args)


__all__ = [
    "ConvertParams",
    "HistoryParams",
    "QuoteParams",
    "SearchParams",
    "TOOLSET",
    "market_convert",
    "market_history",
    "market_providers",
    "market_quote",
    "market_search",
    "markets",
    "markets_convert",
    "markets_providers",
    "markets_quote",
    "plugin",
]
