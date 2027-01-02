"""MotoGP Desk for Eva — keyless MotoGP/Moto2/Moto3 schedule, results, standings and riders.

Tools (toolset ``motogp``):
- ``motogp_status``    source, coverage, limits and timing caveats (no network)
- ``motogp_schedule``  season events, including pre-season tests
- ``motogp_results``   sessions and classification for an event and class
- ``motogp_standings`` rider world standings for a season and class
- ``motogp_riders``    current rider directory (or standings fallback for past seasons)

CLI: ``eva motogp status | schedule | results | standings | riders``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    ResultsParams,
    RidersParams,
    ScheduleParams,
    StandingsParams,
)

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "motogp"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏍️",
    summary="Show MotoGP desk status, coverage and caveats",
)
def motogp_status(ctx: ToolCall) -> object:
    """Report the MotoGP data source, coverage, limits and timing caveats.

    No network request. Covers the public Pulselive API
    (api.motogp.pulselive.com), seasons 1949-2027, classes MotoGP/Moto2/Moto3,
    observed rate-limit headers, and the limits of the riders directory and
    live timing (paid MotoGP subscription, not bypassed).
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📅",
    summary="Fetch a MotoGP season schedule",
)
def motogp_schedule(ctx: ToolCall, args: ScheduleParams) -> object:
    """Fetch a MotoGP season calendar (Grands Prix and test events).

    `season` is 1949-2100 (default: current year). Returns {season,
    season_uuid, count, grand_prix_count, test_count, events: [{event_uuid,
    name, short_name, sponsored_name, circuit, location, country, country_iso,
    date_start, date_end, status, test}], note?}. Test events are included and
    flagged; off-season calendars with only tests carry a note.
    """
    return _tools.handle_schedule(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏁",
    summary="Fetch MotoGP event sessions and classification",
)
def motogp_results(ctx: ToolCall, args: ResultsParams) -> object:
    """Fetch one MotoGP event's sessions and a session classification.

    `event` is a name substring (name, short name, circuit, location, country)
    or an event_uuid; omit it for the latest finished non-test Grand Prix.
    `season` is 1949-2100 (default: current year). `class` is MotoGP, Moto2 or
    Moto3 (default MotoGP). `session` is race (default), sprint, qualifying,
    practice, warmup or a session UUID. Returns {event, sessions, session,
    classification: [{position, rider, number, nationality, team,
    manufacturer, time, gap, best_lap, laps, points, status}], file, note?}.
    """
    return _tools.handle_results(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏆",
    summary="Fetch MotoGP rider world standings",
)
def motogp_standings(ctx: ToolCall, args: StandingsParams) -> object:
    """Fetch rider world standings for a MotoGP season and class.

    `season` is 1949-2100 (default: current year); `class` is MotoGP, Moto2 or
    Moto3 (default MotoGP). Rows are {position, rider, rider_id, number,
    nationality, country_iso, team, manufacturer, points, wins, podiums,
    sprint_wins}. Before a season starts the API returns no standings; the
    result is count=0 with an explicit note.
    """
    return _tools.handle_standings(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧑‍✈️",
    summary="Fetch MotoGP riders for a season and class",
)
def motogp_riders(ctx: ToolCall, args: RidersParams) -> object:
    """Fetch riders for a MotoGP season and class.

    `season` is 1949-2100 (default: current year); `class` is MotoGP, Moto2 or
    Moto3 (default MotoGP). The Pulselive riders directory only exposes each
    rider's current career step (2027 at verification), so the current season
    comes from the directory and older seasons are derived from that season's
    world standings (source field says which). Rows are {rider_id, name,
    number, nationality, country_iso, team, manufacturer, class, season,
    position?, points?}.
    """
    return _tools.handle_riders(ctx.services, args)


__all__ = [
    "ResultsParams",
    "RidersParams",
    "ScheduleParams",
    "StandingsParams",
    "TOOLSET",
    "motogp_results",
    "motogp_riders",
    "motogp_schedule",
    "motogp_standings",
    "motogp_status",
    "plugin",
]
