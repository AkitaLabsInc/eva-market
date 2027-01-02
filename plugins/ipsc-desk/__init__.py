"""IPSC Desk for Eva — IPSC practical shooting news, pages, results and calendar."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import CalendarParams, NewsParams, PageParams, ResultsParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "ipsc-desk"


@plugin.tool(toolset=TOOLSET, emoji="🎯", summary="IPSC Desk status, sources and caveats")
def ipsc_status(ctx: ToolCall) -> object:
    """Report IPSC Desk sources, coverage, limits and caveats (no network).

    Returns {ok, plugin, version, toolset, tools, verified_on, keyless, sources,
    endpoints, availability, limits, caveats, attribution, terms_urls, notes}.
    Sources verified live 2027-01-02: the official ipsc.org WordPress REST API
    (posts and pages search), the official match-results listing embedded at
    ipsc.org/ipsc-match-results (legacy.ipscadmin.org results pages with
    matchResult.php links) and the independent ipsc-calendar.com aggregator.
    Caveats: IPSC results are published by match organizers; PractiScore has no
    documented public API and is not scraped; scoring.services is an analysis/
    import platform, not an official federation API, and is link-out only.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📰", summary="Latest official IPSC news posts")
def ipsc_news(ctx: ToolCall, args: NewsParams) -> object:
    """Fetch official IPSC news posts from the ipsc.org WordPress REST API.

    Calls GET https://ipsc.org/wp-json/wp/v2/posts?per_page=<limit>&_fields=...
    (keyless). limit is 1-15 (default 10). Returns {ok, source, url, limit,
    count, returned_by_api, skipped, results, fetched_at, attribution, note,
    notes}. Each result is normalized to {id, title, date, excerpt_short, url};
    title/excerpt are rendered HTML stripped to plain text and truncated, and
    date is UTC from date_gmt. Returns ToolError (never raises) with
    details.reason (invalid_arguments, http, network, too_large,
    bad_upstream_response, error).
    """
    return _tools.news(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📖", summary="Search official IPSC pages")
def ipsc_page(ctx: ToolCall, args: PageParams) -> object:
    """Search official ipsc.org WordPress pages (rules, divisions, FAQs, anti-doping).

    Calls GET https://ipsc.org/wp-json/wp/v2/pages?search=<query>&per_page=<limit>
    with _fields (keyless). query is required (1-100 chars); limit is 1-10
    (default 5). Returns {ok, source, url, query, limit, count, returned_by_api,
    skipped, results, fetched_at, attribution, note, notes}. Each result is
    normalized to {title, url, excerpt_short}. WordPress search matches page
    content as well as titles, so results can be tangential; rulebooks are PDFs
    linked from ipsc.org pages, not structured data. Returns ToolError (never
    raises).
    """
    return _tools.page(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🏆", summary="Official IPSC match result links")
def ipsc_results(ctx: ToolCall, args: ResultsParams) -> object:
    """List official IPSC match result links for a year from the official listing.

    Reads the server-rendered table at https://legacy.ipscadmin.org/results/
    indexnew.php?year=<year>, the listing embedded in an iframe on
    https://www.ipsc.org/ipsc-match-results/. year is optional (2003 onward);
    omitted uses the current year, falling back one year with a note when the
    current year has no results posted yet. limit is 1-15 (default 10). Returns
    {ok, source, url, requested_year, year, fallback, limit, count, total_rows,
    results, available_years, fetched_at, attribution, note, notes}. Each result
    is normalized to {title, url, date, level}. Results are Level III+ matches
    submitted by organizers; PractiScore is not scraped. Returns ToolError
    (never raises).
    """
    return _tools.results(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🗓️", summary="Upcoming IPSC matches calendar")
def ipsc_calendar(ctx: ToolCall, args: CalendarParams) -> object:
    """List upcoming IPSC matches from the independent ipsc-calendar.com aggregator.

    Parses server-rendered match cards from https://ipsc-calendar.com/matches
    with optional query (q), country (ISO 3166-1 alpha-2 code or 'all'; omitted
    defaults to all so the site's IP-based country guess is not applied) and
    limit 1-25 (default 10; at most 2 pages of 24 cards are fetched). Returns
    {ok, source, url, query, country, limit, count, total_matches,
    pages_fetched, results, fetched_at, attribution, note, notes}. Each result
    is normalized to {name, date, date_text, location, url, level, disciplines,
    status, deadline, meta, country_code}; date is YYYY-MM-DD or a range
    YYYY-MM-DD..YYYY-MM-DD when the card spans days. ipsc-calendar.com is an
    independent aggregator, not ipsc.org — verify details with the organizer.
    Returns ToolError (never raises).
    """
    return _tools.calendar(ctx.services, args)


__all__ = [
    "TOOLSET",
    "CalendarParams",
    "NewsParams",
    "PageParams",
    "ResultsParams",
    "ipsc_calendar",
    "ipsc_news",
    "ipsc_page",
    "ipsc_results",
    "ipsc_status",
    "plugin",
]
