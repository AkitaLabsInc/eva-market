"""WRC Desk for Eva — World Rally Championship calendar, standings and rally results."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import RallyParams, ScheduleParams, StandingsParams

plugin = Plugin()
TOOLSET = "wrc-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌐",
    summary="WRC API sources, coverage, limits and caveats",
)
def wrc_status(ctx: ToolCall) -> object:
    """WRC API sources, coverage, limits and caveats. No network.

    Returns {ok, plugin, version, checked_at, source, verified, verified_at, base_url,
    endpoints, coverage, kinds, limits, timeout_seconds, settings, caveats,
    verified_notes, dead_endpoints, omitted_tools}. The working source is the keyless
    WRC Live Integration widget API at
    https://p-p.redbull.com/rb-wrccom-lintegration-yv-prod/api (verified live on
    2027-01-02; WRC seasons 2018-2027). api.wrc.com from older guides is dead (DNS
    CNAME with no A record), www.wrc.com returns HTTP 403 to non-browser clients, and
    wrc_news is omitted. No subscription-free live stage timing; results are
    post-stage/final classifications.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗓️",
    summary="WRC season calendar by year",
)
def wrc_schedule(ctx: ToolCall, args: ScheduleParams) -> object:
    """WRC season calendar (rallies, dates, countries, derived status).

    Fetches GET /seasons.json then /season-detail.json?seasonId= from the WRC Live
    Integration API. `season` defaults to the current calendar year (2027 on
    2027-01-02, 15 rounds starting 2027-01-21). Returns {ok, season, season_id, name,
    count, rallies, source, source_url, fetched_at}; each rally is normalized to
    {round?, id, name, country?, location?, slug?, date_start, date_end, status} with
    status upcoming, ongoing or completed derived from date-only event-local dates
    compared to the UTC date. An out-of-range or unpublished year becomes a ToolError
    with reason invalid_season.
    """
    return _tools.schedule(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏆",
    summary="WRC championship standings (drivers, co-drivers, manufacturers)",
)
def wrc_standings(ctx: ToolCall, args: StandingsParams) -> object:
    """WRC championship standings for drivers, co-drivers or manufacturers.

    Resolves the season from /seasons.json, maps `kind` to the matching WRC1
    championship in /season-detail.json, then reads /championship-detail.json and
    /championship-overall-results.json. `kind` is drivers (default), co-drivers or
    manufacturers (accepts constructors/manufacturer aliases). Returns {ok, season,
    season_id, kind, championship, count, total, standings, source, source_url,
    fetched_at, note?}; rows are {position, name, points?, country?, manufacturer?,
    team?} (for co-drivers standings, `name` is the co-driver's name; for
    manufacturers, `name` is the entrant and `manufacturer` the make). A not-yet-started
    season is handled explicitly: an omitted season falls back to the previous
    completed season with a note, while an explicit season returns an empty list with a
    note (2027 standings were empty upstream on 2027-01-02). `limit` is 1-100, default
    20.
    """
    return _tools.standings(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚗",
    summary="WRC rally details and classification by event id, name or latest",
)
def wrc_rally(ctx: ToolCall, args: RallyParams) -> object:
    """WRC rally details plus overall classification.

    Resolves the rally from the season calendar by `event_id` (from wrc_schedule), a
    `name` substring (searches the current season first, then earlier seasons), or,
    when both are omitted, the latest completed rally. Then reads
    /events/{eventId}.json, /events/{eventId}/rallies/{rallyId}/entries.json and
    .../results.json. Returns {ok, season, season_id, round?, event_id, rally_id,
    name, country?, location?, date_start?, date_end?, slug?, status,
    results_provisional, count, total, results, source, source_url, fetched_at, note?}.
    Each result row is normalized to {position, driver, co_driver, entry_id?, car?,
    team?, class?, time?, gap?, time_ms?, gap_ms?}: time is H:MM:SS.mmm from
    totalTimeMs, gap is None for the leader and +51.8s / +2:02.200 style otherwise.
    A future rally returns an empty list with status upcoming and a note; an ongoing
    rally sets results_provisional=true. `limit` is 1-50, default 10.
    """
    return _tools.rally(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "RallyParams",
    "ScheduleParams",
    "StandingsParams",
    "plugin",
    "wrc_rally",
    "wrc_schedule",
    "wrc_standings",
    "wrc_status",
]
