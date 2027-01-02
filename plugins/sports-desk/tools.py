"""Parameter models and handlers for the sports-desk plugin."""
from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_STANDINGS_LIMIT,
    MAX_STANDINGS_LIMIT,
    SportsError,
    scoreboard as _scoreboard,
    standings as _standings,
    status as _status,
    teams as _teams,
)


class ScoreboardParams(ToolParams):
    league: str = Field(
        description="Friendly league key: nfl, nba, wnba, mlb, nhl, mls, epl, laliga, champions, ncaaf, ncaab, ufc, f1 or golf."
    )
    date: str | None = Field(
        default=None,
        description="Optional UTC date in YYYY-MM-DD form; omit for today (UTC).",
    )


class StandingsParams(ToolParams):
    league: str = Field(
        description="Friendly league key: nfl, nba, wnba, mlb, nhl, mls, epl, laliga, champions, ncaaf, ncaab, ufc, f1 or golf."
    )
    limit: int = Field(
        default=DEFAULT_STANDINGS_LIMIT,
        description=(
            f"Maximum rows to return (1-{MAX_STANDINGS_LIMIT}, "
            f"default {DEFAULT_STANDINGS_LIMIT})."
        ),
    )


class TeamsParams(ToolParams):
    league: str = Field(
        description="Friendly league key: nfl, nba, wnba, mlb, nhl, mls, epl, laliga, champions, ncaaf, ncaab, ufc, f1 or golf."
    )


def _error(exc: SportsError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Sports {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except SportsError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_scoreboard(services: Services, args: ScoreboardParams) -> Any:
    try:
        return _scoreboard(services, args.league, args.date)
    except SportsError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("scoreboard", exc)


def handle_standings(services: Services, args: StandingsParams) -> Any:
    try:
        return _standings(services, args.league, args.limit)
    except SportsError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("standings", exc)


def handle_teams(services: Services, args: TeamsParams) -> Any:
    try:
        return _teams(services, args.league)
    except SportsError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("teams", exc)
