"""Parameter models and handlers for the chess-desk plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import ChessError, profile as _profile, puzzle as _puzzle, status as _status
from .store import top as _top


class ProfileParams(ToolParams):
    username: str = Field(
        description=(
            "Lichess username (2-30 characters: letters, digits, underscore or "
            "hyphen). Case-insensitive."
        ),
    )


class TopParams(ToolParams):
    perf: str = Field(
        default="blitz",
        description=(
            "Leaderboard perf: ultraBullet, bullet, blitz (default), rapid, classical, "
            "chess960, crazyhouse, antichess, atomic, horde, kingOfTheHill, "
            "racingKings or threeCheck. There is no 'standard' or correspondence "
            "leaderboard."
        ),
    )
    limit: int = Field(
        default=10,
        description="How many players to return (1-20, default 10).",
    )


class PuzzleParams(ToolParams):
    id: str | None = Field(
        default=None,
        description=(
            "Lichess puzzle ID (for example '7xTqf'). Omit to fetch the daily puzzle."
        ),
    )


def _error(exc: ChessError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Chess {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except ChessError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_profile(services: Services, args: ProfileParams) -> Any:
    try:
        return _profile(services, args.username)
    except ChessError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("profile", exc)


def handle_top(services: Services, args: TopParams) -> Any:
    try:
        return _top(services, perf=args.perf, limit=args.limit)
    except ChessError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("top", exc)


def handle_puzzle(services: Services, args: PuzzleParams) -> Any:
    try:
        return _puzzle(services, args.id)
    except ChessError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("puzzle", exc)
