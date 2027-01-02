"""Parameter models and handlers for the f1-desk plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_SESSION_LIMIT,
    F1Error,
    drivers as _drivers,
    race as _race,
    schedule as _schedule,
    session_data as _session_data,
    sessions as _sessions,
    standings as _standings,
    status as _status,
)


class ScheduleParams(ToolParams):
    season: int | None = Field(
        default=None,
        description="Season year 1950-2100 (default: current year).",
    )


class StandingsParams(ToolParams):
    season: int | None = Field(
        default=None,
        description="Season year 1950-2100 (default: current year).",
    )
    kind: str = Field(
        default="drivers",
        description="'drivers' or 'constructors' (default 'drivers').",
    )


class RaceParams(ToolParams):
    season: int | None = Field(
        default=None,
        description="Season year 1950-2100 (default: current year).",
    )
    round: int = Field(
        description="Round number in the season (1-30).",
    )


class DriversParams(ToolParams):
    season: int | None = Field(
        default=None,
        description="Season year 1950-2100 (default: current year).",
    )


class SessionParams(ToolParams):
    session_key: int | str | None = Field(
        default=None,
        description=(
            "OpenF1 session key (positive integer or 'latest'). When supplied, "
            "returns session data (drivers, latest positions, last laps, race "
            "control, weather); omit it to list sessions instead."
        ),
    )
    year: int | None = Field(
        default=None,
        description=(
            "Year for listing sessions (2023-2100; default current year). "
            "Ignored when meeting_key or session_key selects a session."
        ),
    )
    meeting_key: int | str | None = Field(
        default=None,
        description=(
            "OpenF1 meeting key (positive integer or 'latest'): filters listed "
            "sessions, or selects the latest session for that meeting when "
            "session_key is omitted."
        ),
    )
    limit: int = Field(
        default=DEFAULT_SESSION_LIMIT,
        description="Maximum sessions to list (1-20, default 10).",
    )


def _error(exc: F1Error) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"F1 {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except F1Error as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_schedule(services: Services, args: ScheduleParams) -> Any:
    try:
        return _schedule(services, season=args.season)
    except F1Error as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("schedule", exc)


def handle_standings(services: Services, args: StandingsParams) -> Any:
    try:
        return _standings(services, season=args.season, kind=args.kind)
    except F1Error as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("standings", exc)


def handle_race(services: Services, args: RaceParams) -> Any:
    try:
        return _race(services, season=args.season, round_no=args.round)
    except F1Error as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("race", exc)


def handle_drivers(services: Services, args: DriversParams) -> Any:
    try:
        return _drivers(services, season=args.season)
    except F1Error as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("drivers", exc)


def handle_session(services: Services, args: SessionParams) -> Any:
    has_key = not (
        args.session_key is None
        or (isinstance(args.session_key, str) and not args.session_key.strip())
    )
    try:
        if has_key:
            return _session_data(
                services, session_key=args.session_key, meeting_key=args.meeting_key
            )
        return _sessions(
            services,
            year=args.year,
            limit=args.limit,
            meeting_key=args.meeting_key,
        )
    except F1Error as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("session", exc)
