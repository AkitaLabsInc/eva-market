"""Tender Watch for Eva — EU TED notice search and USAspending award search."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import TenderEuParams, TenderUsParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "tender"


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="Tender Watch status and sources")
def tender_status(ctx: ToolCall) -> object:
    """Report tender-watch sources, limits and settings.

    Sources: EU TED Search API v3 (api.ted.europa.eu/v3/notices/search) and USAspending
    spending_by_award (api.usaspending.gov). Neither requires an API key; an optional
    ted_api_key setting is sent as X-API-Key when present. Returns {ok, plugin, sources,
    limits, settings}. Makes no network request.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🇪🇺", summary="Search EU TED tender notices")
def tender_eu(ctx: ToolCall, args: TenderEuParams) -> object:
    """Search EU TED notices by full-text query, optional buyer country and CPV code.

    Builds a TED expert query: FT ~ "<query>" with optional `buyer-country = XXX`
    (3-letter ISO code, e.g. FRA) and `classification-cpv = <code>` (2-8 digit CPV;
    prefixes shorter than 8 digits match by wildcard, e.g. 45 -> 45*), sorted newest
    publication-number first. `limit` is clamped to 1-100 (default 10). Each notice:
    {publication_number, title, buyer, buyer_countries, publication_date, notice_type,
    cpv_codes, deadline_date, deadline_timestamp, estimated_value, url}; title prefers
    English from TED's multilingual field. Returns {source, query, limit, page, total,
    count, timed_out, notices}. Empty notices are a normal result. Invalid input returns
    invalid_arguments; a malformed upstream query returns invalid_query.
    """
    return _tools.eu(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🇺🇸", summary="Search awarded US federal contract spend")
def tender_us(ctx: ToolCall, args: TenderUsParams) -> object:
    """Search USAspending awarded federal contracts by keyword.

    This reads USAspending's spending_by_award endpoint for awarded contracts (award type
    codes A-D), sorted by award amount descending — it is not a feed of open
    solicitations. `keyword` is required (max 200 characters); `limit` is clamped to
    1-100 (default 10). Each award: {award_id, recipient_name, award_amount, description,
    start_date, end_date, awarding_agency, awarding_sub_agency, contract_award_type,
    internal_id}. Returns {source, keyword, limit, count, has_more, awards, note} where
    has_more reflects USAspending page_metadata.hasNext. Invalid input returns
    invalid_arguments; upstream failures return rate_limited/http/network errors.
    """
    return _tools.us(ctx.services, args)
