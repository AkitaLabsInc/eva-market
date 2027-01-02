"""Sports Desk for Eva — keyless scores, standings, teams and schedules.

Tools (toolset ``sports``):
- ``sports_status``      supported league keys, sources and verification notes
- ``sports_scoreboard``  normalized games for a league and date (default today UTC)
- ``sports_standings``   normalized standings groups/rows for a league
- ``sports_teams``       normalized team list for a league

CLI: ``eva sports status | scores | standings | teams``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import ScoreboardParams, StandingsParams, TeamsParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "sports"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏟️",
    summary="Show sports desk coverage and sources",
)
def sports_status(ctx: ToolCall) -> object:
    """Report supported league keys, sources, fallbacks, timeout and verification notes.

    Makes no network request. Returns {ok, plugin, keyless, timeout_seconds,
    supported_leagues, leagues, sources, standings_limit, verified_notes, notes}.
    Call this first when a user asks what leagues or data sources Sports Desk covers.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📅",
    summary="Fetch scores and schedules for a league",
)
def sports_scoreboard(ctx: ToolCall, args: ScoreboardParams) -> object:
    """Fetch normalized games for one league on one date (scores or schedule).

    `league` is a friendly key (nfl, nba, wnba, mlb, nhl, mls, epl, laliga,
    champions, ncaaf, ncaab, ufc, f1, golf). `date` is optional YYYY-MM-DD (UTC);
    omit it for today (UTC). Past dates return finals, today's date returns live
    and upcoming games, and future dates act as a schedule. Returns {ok, league,
    label, date, source, count, games, note}. Each game carries {league, id, date,
    status, status_detail, name, home, away, venue?} where status is usually
    final, live or upcoming (also postponed, canceled, delayed, suspended or
    other); home/away are {name, abbr, score} (null for events without
    competitors, e.g. F1 sessions). Off-season or off-day dates return games: []
    with an explanatory note. ESPN is primary; MLB and NHL can fall back to MLB
    StatsAPI and the NHL API.
    """
    return _tools.handle_scoreboard(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏆",
    summary="Fetch league standings",
)
def sports_standings(ctx: ToolCall, args: StandingsParams) -> object:
    """Fetch normalized standings for one league.

    `league` is a friendly key; `limit` caps returned rows (1-400, default 100).
    Returns {ok, league, label, source, season, groups, count, total_rows,
    truncated, limit, note}. Each group has {name, abbr, rows}; each row has
    {team, abbr, id, stats} with stats as a name -> display-value map (for
    example wins, losses, points, winPercent). Leagues with no published
    standings (for example golf, UFC) return groups: [] with a note. ESPN is
    primary; MLB and NHL can fall back to MLB StatsAPI and the NHL API.
    """
    return _tools.handle_standings(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="👥",
    summary="List teams in a league",
)
def sports_teams(ctx: ToolCall, args: TeamsParams) -> object:
    """List normalized teams for one league.

    `league` is a friendly key. Returns {ok, league, label, source, count,
    teams, note}. Each team carries {id, name, abbr, location, nickname, slug}
    (MLB fallback rows also carry league and division). Individual sports
    (UFC, F1, golf) return teams: [] with a note. ESPN is primary; MLB and NHL
    can fall back to MLB StatsAPI and the NHL API.
    """
    return _tools.handle_teams(ctx.services, args)


__all__ = [
    "ScoreboardParams",
    "StandingsParams",
    "TOOLSET",
    "TeamsParams",
    "plugin",
    "sports_scoreboard",
    "sports_standings",
    "sports_status",
    "sports_teams",
]
