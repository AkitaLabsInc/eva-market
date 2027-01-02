"""F1 Desk for Eva — keyless Formula 1 schedule, results, standings and OpenF1 session data.

Tools (toolset ``f1``):
- ``f1_status``    sources, current season, rate limits and timing caveats (no network)
- ``f1_schedule``  season race calendar (Jolpica F1)
- ``f1_standings`` driver or constructor standings (Jolpica F1)
- ``f1_race``      race results with qualifying (Jolpica F1)
- ``f1_drivers``   season driver list, enriched with teams when standings exist
- ``f1_session``   OpenF1 session list, or session data (drivers, positions, laps,
                   race control, weather) when ``session_key`` is supplied

CLI: ``eva f1 status | schedule | standings | race | drivers | sessions | live``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    DriversParams,
    RaceParams,
    ScheduleParams,
    SessionParams,
    StandingsParams,
)

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "f1"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏎️",
    summary="Show F1 desk status, sources and rate limits",
)
def f1_status(ctx: ToolCall) -> object:
    """Report F1 data sources, current season, rate limits and timing caveats.

    No network request. Covers Jolpica F1 (Ergast-compatible) and OpenF1,
    their rate limits (Jolpica 4 req/s burst, 500 req/hour; OpenF1 free tier
    3 req/s, 30 req/min, live data paid), licensing, and verification notes.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📅",
    summary="Fetch an F1 season race schedule",
)
def f1_schedule(ctx: ToolCall, args: ScheduleParams) -> object:
    """Fetch a Formula 1 season calendar from Jolpica F1.

    `season` is 1950-2100 (default: current year). Returns the normalized
    races: {season, round, name, date, time, circuit, circuit_id, locality,
    country, url, has_sprint, sprint_date, sprint_time}. Empty seasons come
    back with count=0 and a note.
    """
    return _tools.handle_schedule(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏆",
    summary="Fetch F1 driver or constructor standings",
)
def f1_standings(ctx: ToolCall, args: StandingsParams) -> object:
    """Fetch Formula 1 driver or constructor standings from Jolpica F1.

    `season` is 1950-2100 (default: current year); `kind` is drivers or
    constructors (default drivers). Driver rows are {position, name, code,
    number, nationality, team, constructors, points, wins, driver_id};
    constructor rows are {position, name, nationality, points, wins,
    constructor_id}. Off-season empty tables return count=0 with a note.
    """
    return _tools.handle_standings(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏁",
    summary="Fetch F1 race results and qualifying",
)
def f1_race(ctx: ToolCall, args: RaceParams) -> object:
    """Fetch one Formula 1 race's results and qualifying from Jolpica F1.

    `season` is 1950-2100 (default: current year); `round` is 1-30. Results
    rows are {position, driver, code, number, nationality, team, laps, grid,
    time, status, points, fastest_lap}. Qualifying rows are {position, driver,
    code, number, team, q1, q2, q3}. A round with no published results (for
    example before the season starts) returns a not_found tool error.
    """
    return _tools.handle_race(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧑‍✈️",
    summary="Fetch an F1 season driver list",
)
def f1_drivers(ctx: ToolCall, args: DriversParams) -> object:
    """Fetch a Formula 1 season's drivers from Jolpica F1.

    `season` is 1950-2100 (default: current year). Rows are {driver_id, name,
    given_name, family_name, code, number, nationality, date_of_birth, url,
    team}; `team` is filled from driver standings when standings exist and is
    null otherwise. Empty pre-season lists return count=0 with a note.
    """
    return _tools.handle_drivers(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📡",
    summary="List OpenF1 sessions or fetch session data",
)
def f1_session(ctx: ToolCall, args: SessionParams) -> object:
    """List OpenF1 sessions, or fetch session data when `session_key` is given.

    With `session_key` omitted: lists sessions for `year` (2023-2100, default
    current year) or `meeting_key`, selecting the next sessions near now (or
    the most recent when the season is over), capped to `limit` (1-20,
    default 10). With `session_key` set (integer or 'latest'; defaults to
    'latest' when only `meeting_key` is given): returns the session, drivers,
    latest positions per driver, last lap per driver, the last 15 race control
    messages and the latest weather sample. Live data (session in progress or
    ended under 30 minutes ago) needs a paid OpenF1 subscription; on the free
    tier live requests may fail with reason live_restricted.
    """
    return _tools.handle_session(ctx.services, args)


__all__ = [
    "DriversParams",
    "RaceParams",
    "ScheduleParams",
    "SessionParams",
    "StandingsParams",
    "TOOLSET",
    "f1_drivers",
    "f1_race",
    "f1_schedule",
    "f1_session",
    "f1_standings",
    "f1_status",
    "plugin",
]
