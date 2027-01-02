"""Auto Parts Desk for Eva — parts lookup and retailer search links.

Tools (toolset ``parts``):
- ``parts_status``  markets, retailer link builders, verified notes and caveats (no network)
- ``parts_search``  Amazon.ca / Amazon.com search results normalized to part listings
- ``parts_links``   verified retailer search URLs for Amazon, eBay, RockAuto, AutoZone,
                    NAPA Canada, O'Reilly, Canadian Tire and PartSource

CLI: ``eva parts status | search | links``.
"""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import LinksParams, SearchParams

plugin = Plugin()
TOOLSET = "parts"


@plugin.tool(toolset=TOOLSET, emoji="🔧", summary="Auto parts sources, markets and caveats")
def parts_status(ctx: ToolCall) -> object:
    """Report auto-parts sources, markets, retailer link builders and caveats.

    No network request. Returns {ok, plugin, version, toolset, verified_on,
    markets, retailers, capabilities, no_free_oem_api, caveats, amazon_tos,
    limits, notes}. `markets` lists Amazon.ca (`ca`, default currency CAD) and
    Amazon.com (`com`, default currency USD); `retailers` carries each link
    builder's URL pattern and honest verification status (`live`, `pattern` or
    `blocked`). No free keyless OEM part-catalog API was verified — use
    parts_links with year/make/model and verify fitment against the OEM part
    number or VIN. Amazon search pages can block/captcha/change; no purchases,
    logins or credentials.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Search Amazon.ca / Amazon.com for parts")
def parts_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search Amazon marketplaces and return normalized part listings.

    `query` is required (part number or keywords); `market` is 'ca', 'com' or
    'both' (default 'both'); `limit` is 1-10 per market (default 10);
    `min_price`/`max_price` filter client-side on displayed price (no currency
    conversion; items with no parsed price are excluded when set). Returns {ok,
    query, market, markets, limit, filters, count, counts, results,
    search_urls, errors, partial, notes, retrieved_at}. Each result is
    {market, asin, title, price, currency, rating, review_count, url}; price,
    currency, rating and review_count are null when absent, and url is
    https://www.amazon.ca/dp/{ASIN} or https://www.amazon.com/dp/{ASIN}.
    Sponsored results are kept; duplicate ASINs are dropped.

    Failure contract: if one market fails (HTTP 403/429/503, captcha/interstitial
    challenge, network error or markup change), the other market's results are
    returned with `partial: true` and `errors: [{market, reason, message,
    search_url}]`. If every requested market fails, a ToolError with reason
    `amazon_unavailable` is returned and its details include `search_urls` and
    `errors` so the user can open Amazon directly. Invalid input (empty query,
    bad price range) is a ToolError (`invalid_query`, `invalid_price`,
    `invalid_price_range`). Never raises, never buys, logs in or stores
    credentials; a short in-process cache (cache_ttl_seconds, default 120) keeps
    repeat searches polite.
    """
    return _tools.search(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔗", summary="Build verified retailer parts search links")
def parts_links(ctx: ToolCall, args: LinksParams) -> object:
    """Build verified retailer search URLs for a part number and/or keywords.

    Supply `part_number` or `query` (required; both may be combined); optional
    `year` (1900-2100), `make` and `model` are appended to the search keywords.
    Returns {ok, part_number, query, keyword, vehicle, count, links, notes,
    caveats, retrieved_at}. `links` is [{retailer, url}] for Amazon.ca,
    Amazon.com, eBay.ca, eBay.com, RockAuto, AutoZone, NAPA Canada, O'Reilly
    Auto Parts, Canadian Tire and PartSource. RockAuto uses its part-number
    search when part_number is given, else its catalog path for the supplied
    make/year/model (catalog root when no vehicle is given). `year` outside
    1900-2100 returns ToolError `invalid_year`; a missing part_number and query
    returns ToolError `missing_query`. Links only — no pages fetched, no live
    prices, no orders; verify fitment against the OEM/part number or VIN.
    """
    return _tools.links(ctx.services, args)


_cli.register(plugin)

__all__ = [
    "TOOLSET",
    "LinksParams",
    "SearchParams",
    "parts_links",
    "parts_search",
    "parts_status",
    "plugin",
]
