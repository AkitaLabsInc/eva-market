"""Chess Desk for Eva — keyless Lichess profiles, leaderboards and puzzles.

Tools (toolset ``chess``):
- ``chess_status``   source, coverage, rate limits and caveats (no network)
- ``chess_profile``  public Lichess profile, perfs, counts and online flag
- ``chess_top``      leaderboard for one Lichess perf
- ``chess_puzzle``   daily puzzle or a specific puzzle by ID

CLI: ``eva chess status | profile | top | puzzle``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import ProfileParams, PuzzleParams, TopParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "chess"


@plugin.tool(
    toolset=TOOLSET,
    emoji="♟️",
    summary="Show chess desk source, coverage and rate limits",
)
def chess_status(ctx: ToolCall) -> object:
    """Report the Lichess source, coverage, rate limits and caveats.

    No network request. Covers Lichess public profiles, ratings (Glicko-2, not
    FIDE), leaderboards and puzzles, the one-request-at-a-time guidance,
    HTTP 429 handling, and what the plugin does not do (account actions, engine
    analysis).
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="👤",
    summary="Fetch a Lichess player profile",
)
def chess_profile(ctx: ToolCall, args: ProfileParams) -> object:
    """Fetch a public Lichess profile by username.

    Returns {username, title?, name?, country?, created_at?, last_seen?, online?,
    perfs: {bullet?, blitz?, rapid?, classical?, puzzle?, correspondence? with
    rating, rd, progress, games, provisional?}, counts: {games, rated, wins,
    losses, draws, playing?, puzzle?}, url, source, fetched_at, notes?}.
    Makes up to two Lichess requests (profile + online status).
    """
    return _tools.handle_profile(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏆",
    summary="Fetch a Lichess leaderboard",
)
def chess_top(ctx: ToolCall, args: TopParams) -> object:
    """Fetch the Lichess leaderboard for a speed or variant.

    `perf` is one of ultraBullet, bullet, blitz (default), rapid, classical,
    chess960, crazyhouse, antichess, atomic, horde, kingOfTheHill, racingKings,
    threeCheck; `limit` is 1-20 (default 10). Returns {source, perf, limit,
    count, players: [{rank, username, title?, rating?, progress?, online?}],
    fetched_at, note}. Leaderboard rows have no country field upstream.
    """
    return _tools.handle_top(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧩",
    summary="Fetch the daily or a specific Lichess puzzle",
)
def chess_puzzle(ctx: ToolCall, args: PuzzleParams) -> object:
    """Fetch the daily Lichess puzzle, or one puzzle when `id` is supplied.

    Returns {source, id, rating?, plays?, themes, initial_fen?, initial_ply?,
    last_move?, solution (UCI list), moves (same UCI list), solution_first?,
    solution_length, url, game_url?, game?: {id, url, perf?, perf_name?,
    rated?, clock?, players?, pgn?}, fetched_at, spoiler_note}. The solution is
    included — do not reveal it unless the user asks for the answer. An unknown
    id returns a not_found tool error.
    """
    return _tools.handle_puzzle(ctx.services, args)


__all__ = [
    "ProfileParams",
    "PuzzleParams",
    "TOOLSET",
    "TopParams",
    "chess_profile",
    "chess_puzzle",
    "chess_status",
    "chess_top",
    "plugin",
]
