"""Crypto Desk for Eva — keyless crypto market data via the CoinGecko public API v3.

Tools (toolset ``crypto``):
- ``crypto_status``   source, auth mode, rate limits, caveats and attribution (no network)
- ``crypto_price``    quotes up to 10 CoinGecko ids, symbols or names (CAD/USD/EUR/GBP)
- ``crypto_markets``  top coins by market cap (limit 1-25, optional page)
- ``crypto_detail``   coin profile: description, categories, price, market cap, supply, links

CLI: ``eva crypto status | price | markets | detail``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import DetailParams, MarketsParams, PriceParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "crypto"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🪙",
    summary="Show crypto desk source and limits",
)
def crypto_status(ctx: ToolCall) -> object:
    """Report CoinGecko source, keyless/Demo-key mode, rate limits, caveats and attribution.

    No network request. Returns {ok, plugin, keyless, keyless_supported,
    api_key_configured, api_key_source, mode, source, api_base, docs_url,
    attribution, attribution_url, disclaimer, default_vs_currency,
    supported_vs_currencies, timeout_seconds, rate_limits, limits, endpoints,
    caveats, verified, verified_notes, notes}. keyless=True means the public API
    works without a key; api_key_configured reports whether the optional
    coingecko_api_key setting (or COINGECKO_API_KEY env) is populated. Keyless
    access is limited to roughly 5 calls/min shared per IP (HTTP 429 carries
    Retry-After); a free Demo key raises limits to the Demo plan quota. Prices
    are indicative, may lag, and are not financial advice. CoinGecko attribution
    is included.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="💰",
    summary="Quote crypto prices by id, symbol or name",
)
def crypto_price(ctx: ToolCall, args: PriceParams) -> object:
    """Quote up to 10 coins in cad, usd, eur or gbp (default cad).

    `coins` is a comma-separated string or list of CoinGecko coin ids, symbols
    or names (max 10). Each token is first tried as a CoinGecko id via
    GET /simple/price; tokens CoinGecko does not recognize are resolved through
    GET /search requiring an exact case-insensitive match on id, symbol or name
    (best market_cap_rank wins among exact matches), then quoted with a second
    /simple/price call. Returns {ok, service, currency, count, prices:[{id,
    symbol?, name?, price, currency, change_24h_pct?, market_cap?}], source,
    attribution, disclaimer, request_urls, unresolved?, note?}. symbol/name are
    present only for tokens resolved via /search. Unknown tokens are omitted and
    listed in `unresolved` with a note; if none can be quoted the tool returns
    ToolError reason=not_found. Errors are returned as hermes_sdk.ToolError
    (never raised): invalid_coins, invalid_currency, not_found (with candidates
    when /search had close matches), rate_limited (details.retry_after),
    unauthorized, invalid_response, network_error, http_error, internal_error.
    CoinGecko data is indicative, may lag, and is not financial advice.
    """
    return _tools.handle_price(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📈",
    summary="List top crypto markets by market cap",
)
def crypto_markets(ctx: ToolCall, args: MarketsParams) -> object:
    """List top coins by market cap from CoinGecko /coins/markets.

    `vs_currency` is cad, usd, eur or gbp (default the plugin's
    default_vs_currency, usually cad). `limit` is 1-25 (default 10) and `page`
    is 1-10 (default 1). Returns {ok, service, currency, count, markets:[{id,
    symbol, name, price, market_cap?, rank?, change_24h_pct?, volume_24h?,
    image?}], source, attribution, disclaimer, request_url}. Values are in the
    requested currency; change_24h_pct is a percentage. Errors are returned as
    ToolError with reason invalid_currency, invalid_limit, invalid_page,
    rate_limited (details.retry_after), invalid_response, network_error,
    http_error, internal_error. CoinGecko data is indicative and not financial
    advice.
    """
    return _tools.handle_markets(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔍",
    summary="Show coin details from CoinGecko",
)
def crypto_detail(ctx: ToolCall, args: DetailParams) -> object:
    """Return a normalized CoinGecko coin profile for a coin id.

    `coin` must be a lowercase CoinGecko id such as 'bitcoin' (not a symbol).
    `vs_currency` selects cad, usd, eur or gbp (default default_vs_currency) for
    current_price, market_cap, ath and atl. Returns {ok, service, id, symbol,
    name, description_short?, categories?, current_price?, currency, market_cap?,
    rank?, circulating_supply?, ath?, atl?, homepage?, whitepaper?,
    last_updated?, source, attribution, disclaimer, request_url}. Descriptions
    are stripped of HTML and clipped; categories are capped. Errors are returned
    as ToolError with reason invalid_coin_id, invalid_currency, not_found
    (HTTP 404), rate_limited (details.retry_after), invalid_response,
    network_error, http_error, internal_error. Data is indicative, may lag, and
    is not financial advice.
    """
    return _tools.handle_detail(ctx.services, args)


__all__ = [
    "DetailParams",
    "MarketsParams",
    "PriceParams",
    "TOOLSET",
    "crypto_detail",
    "crypto_markets",
    "crypto_price",
    "crypto_status",
    "plugin",
]
