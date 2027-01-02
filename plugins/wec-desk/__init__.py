"""WEC Desk for Eva — FIA World Endurance Championship official pages."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import NewsParams, RaceParams, RacesParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "wec-desk"


@plugin.tool(toolset=TOOLSET, emoji="🏎️", summary="WEC Desk status, sources and limits")
def wec_status(ctx: ToolCall) -> object:
    """Report WEC Desk sources, availability, limits and caveats (no network).

    Returns {ok, plugin, version, toolset, tools, verified_on, keyless, sources,
    endpoints, availability, limits, limitations, attribution, robots_url,
    terms_urls, notes}. Sources are official fiawec.com HTML pages (news, race
    pages, race navigation, standings and results tables) verified live on
    2027-01-02. The OpenWEC API is proprietary and is not used; no free official
    WEC timing/results JSON API was verified; live timing is a paid FIAWEC+ /
    official app service and is not bypassed.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📰", summary="Official WEC news headlines")
def wec_news(ctx: ToolCall, args: NewsParams) -> object:
    """Fetch official FIA WEC news headlines from https://www.fiawec.com/en/news/.

    limit is 1-15 (default 10). Parses article links from the news index HTML
    with html.parser (page 2 is fetched only when needed). Returns {ok, source,
    url, limit, count, pages_fetched, results, fetched_at, attribution, note,
    notes}. Each result is normalized to {title, url}; the index HTML carries no
    dates or summaries, so open the article for details. Returns ToolError
    (never raises) with details.reason.
    """
    return _tools.news(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🗓️", summary="WEC season race links")
def wec_races(ctx: ToolCall, args: RacesParams) -> object:
    """List the current-season FIA WEC races parsed from the official site navigation.

    query optionally filters by race name, slug or country code; limit is 1-30
    (default 20). The official site has no /en/calendar page (404), so this
    parses the season race links (/en/race/<slug>, day/month and country code),
    normally 9 races for 2027, from https://www.fiawec.com/en/. Returns {ok,
    source, url, season, query, limit, total, matched, count, results,
    fetched_at, attribution, note, notes}. Each result is normalized to {name,
    url, date, country_code, slug}; names are slug-derived and dates combine the
    nav day/month with the slug year — call wec_race for official details.
    """
    return _tools.races(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🏁", summary="Official WEC race page details")
def wec_race(ctx: ToolCall, args: RaceParams) -> object:
    """Fetch one official FIA WEC race page (https://www.fiawec.com/en/race/<slug>).

    race accepts a slug such as 'qatar-1812km-2027', '/en/race/<slug>' or a full
    https://www.fiawec.com/en/race/<slug> URL. Parses the page title, h1, meta
    description and schema.org SportsEvent JSON-LD. Returns {ok, source, url,
    slug, name, full_name, title, date, end_date, start_timestamp, end_timestamp,
    date_text, circuit, address, description_short, schedule, fetched_at,
    attribution, note, notes}; normalized keys include {name, url, date, circuit,
    description_short}. An unknown slug returns ToolError with reason 'http'.
    """
    return _tools.race(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🏆", summary="Official WEC standings tables")
def wec_standings(ctx: ToolCall) -> object:
    """Fetch official FIA WEC standings tables from the official standings page.

    Parses the server-rendered HTML tables on
    https://www.fiawec.com/en/page/manufacturers-classification (default season
    shown there, 2026 at verification): Hypercar manufacturers, Hypercar
    drivers, LMGT3 teams and LMGT3 drivers. The season/category selectors are
    JavaScript live components and are not switchable here. Returns {ok, source,
    url, season, count, tables, fetched_at, attribution, note, notes}; each table
    has {title, headers, rounds, row_count, rows} with rows {pos, name, number?,
    round_points, total_points}. Returns ToolError (never raises) when the page
    structure is missing or the request fails.
    """
    return _tools.standings(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="Official WEC results table")
def wec_results(ctx: ToolCall) -> object:
    """Fetch the official FIA WEC results table for the page's default selection.

    Parses the server-rendered table on
    https://www.fiawec.com/en/page/resultats-1 (Hypercar - Final at
    verification, season 2026 / event selector ITALY). The season/event/session/
    category selectors are JavaScript live components and are not switchable
    here, so the tool reports whichever selection the page rendered. Returns
    {ok, source, url, season, event, session, category, table_title, headers,
    count, results, fetched_at, attribution, note, notes}; each result is
    {pos, number, team, laps, total_time, gap, interval, avg_kmh, best_lap, on}.
    'event' is the selector's country label because the HTML lacks the full event
    name. Returns ToolError (never raises) when parsing or the request fails.
    """
    return _tools.results(ctx.services)


__all__ = [
    "TOOLSET",
    "NewsParams",
    "RaceParams",
    "RacesParams",
    "plugin",
    "wec_news",
    "wec_race",
    "wec_races",
    "wec_results",
    "wec_standings",
    "wec_status",
]
