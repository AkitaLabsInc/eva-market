"""GDELT Desk for Eva — global news discovery through the keyless GDELT DOC 2.0 API."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import SearchParams

plugin = Plugin()
TOOLSET = "gdelt-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌍",
    summary="GDELT DOC 2.0 endpoint, query syntax, limits and caveats",
)
def gdelt_status(ctx: ToolCall) -> object:
    """GDELT DOC 2.0 source status, query syntax hints, limits and caveats. No network.

    Returns {ok, plugin, version, checked_at, source, verified, verified_at, endpoint,
    verification, query_syntax, timespans, default_timespan, sorts, default_sort,
    maxrecords, country_param, rate_limit, geo_api, timeout_seconds, settings,
    settings_errors, caveats, notes}. The DOC 2.0 artlist endpoint was live-verified on
    2027-01-02; the GEO 2.0 endpoint returned HTTP 404 and is intentionally omitted.
    GDELT is a public news index, not fact-checked; GDELT asks for at most one request
    every 5 seconds (HTTP 429 otherwise).
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📰",
    summary="Search global news via the GDELT DOC 2.0 artlist API",
)
def gdelt_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search global news via the keyless GDELT DOC 2.0 artlist API.

    Sends GET https://api.gdeltproject.org/api/v2/doc/doc?query=&mode=artlist&
    format=json&maxrecords=&timespan=&sort= with urlencode. `query` is required
    (phrases in quotes, OR blocks in parentheses, operators such as sourcecountry:CAN,
    theme:, sourcelang:, domain: separated by spaces). `timespan` is 15min, 1h, 24h
    (default) or 7d. `maxrecords` is 1-50 (default 20; capped locally at 50). `sort` is
    hybridrel (default) or datedesc. `country` is an optional 3-letter code appended to
    the query as ' sourcecountry:CODE'.

    Returns {ok, fetched_at, source, query, effective_query, country, timespan,
    maxrecords, sort, retrieved, skipped, duplicates, count, articles, source_url,
    note, caveats, empty_body}. Each article is normalized to {title, url, domain,
    seendate, language, sourcecountry, socialimage?}: URLs must be http/https,
    duplicates by URL are dropped, titles have HTML stripped/entities decoded and are
    capped at 300 characters, seendate is converted from GDELT's compact UTC stamp to
    ISO 8601 UTC when parseable, and socialimage is only included when it is a valid
    http/https URL. HTTP 429 becomes a ToolError with reason rate_limited. GDELT is a
    public news index, not fact-checked; duplicates, paywalls and sensational coverage
    are possible.
    """
    return _tools.search(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "SearchParams",
    "gdelt_search",
    "gdelt_status",
    "plugin",
]
