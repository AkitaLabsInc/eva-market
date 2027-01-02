"""NASCAR Desk for Eva — keyless NASCAR schedules, results and standings from cf.nascar.com."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import RaceParams, ScheduleParams, StandingsParams

plugin = Plugin()
TOOLSET = "nascar-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏁",
    summary="NASCAR cacher sources, series ids, limits and caveats",
)
def nascar_status(ctx: ToolCall) -> object:
    """NASCAR cacher sources, series ids, limits and caveats. No network.

    Returns {ok, plugin, version, checked_at, source, verified, verified_at, base_url,
    series, endpoints, default_season, limits, timeout_seconds, settings, caveats,
    verified_notes, omitted_tools}. Series ids: cup=1, xfinity=2, trucks=3.
    Live-verified on 2027-01-02 against cf.nascar.com/cacher. The endpoints are
    unofficial public cacher JSON and may change; results can be provisional until
    NASCAR marks inspection complete; no live timing is implemented; nascar_news is
    omitted because www.nascar.com/feed returned HTTP 403.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗓️",
    summary="NASCAR season schedule by series",
)
def nascar_schedule(ctx: ToolCall, args: ScheduleParams) -> object:
    """NASCAR season schedule for cup (default), xfinity or trucks.

    Fetches GET https://cf.nascar.com/cacher/{season}/{series_id}/race_list_basic.json.
    `season` defaults to the current calendar year with a fallback to the most recent
    published schedule. Returns {ok, series, series_label, series_id, season, count,
    races, source, source_url, fetched_at, note?}; each race is normalized to
    {race_id, name, track?, date_scheduled?, tv?, radio?, laps?, distance?, status?}
    with status completed, pending_results or upcoming (derived from
    inspection_complete and date_scheduled). Dates have no timezone suffix.
    """
    return _tools.schedule(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏎️",
    summary="NASCAR race weekend results by race_id or latest",
)
def nascar_race(ctx: ToolCall, args: RaceParams) -> object:
    """NASCAR race results for a race_id or the latest completed race.

    Fetches GET https://cf.nascar.com/cacher/{season}/{series_id}/{race_id}/weekend-feed.json.
    Pass `race_id` (from nascar_schedule) or omit it / set `latest=true` for the latest
    completed race (falls back to the previous season before the new season starts).
    `season` is inferred when omitted (searches the current year and prior years).
    Returns {ok, series, series_label, series_id, season, race_id, name, track?,
    date_scheduled?, tv?, radio?, laps?, distance?, status, results_provisional,
    winner?, count, total, results, source, source_url, fetched_at, note?}. Each result
    is normalized to {finish, driver, number?, team?, manufacturer?, start?, laps_led?,
    status?, points?}. status is completed, provisional (results present but
    inspection_complete is false), pending_results or scheduled. `limit` caps rows
    (1-100).
    """
    return _tools.race(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏆",
    summary="NASCAR driver standings by series and season",
)
def nascar_standings(ctx: ToolCall, args: StandingsParams) -> object:
    """NASCAR driver points standings for cup (default), xfinity or trucks.

    Fetches GET https://cf.nascar.com/cacher/{season}/{series_id}/points-feed.json,
    falling back to /final/{series_id}-drivers-points.json if the live feed is
    unavailable. A season that has not started is detected from the schedule: an
    explicit not-yet-started season returns an empty list with a note (the cacher path
    otherwise serves the prior season's final file), while an omitted season falls back
    to the most recent completed season with a note. Returns {ok, series, series_label,
    series_id, season, kind, count, total, standings, source, source_url, fetched_at,
    note?}; each row is {position, driver, driver_id?, points?, behind_leader?, wins?,
    top_5?, top_10?, poles?, starts?, laps_led?, dnf?, playoff_points?,
    playoff_rank?}. `limit` is 1-100 (default 20).
    """
    return _tools.standings(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "RaceParams",
    "ScheduleParams",
    "StandingsParams",
    "nascar_race",
    "nascar_schedule",
    "nascar_standings",
    "nascar_status",
    "plugin",
]
