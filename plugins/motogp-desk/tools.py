"""Parameter models and handlers for the motogp-desk plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    MotoGpError,
    results as _results,
    riders as _riders,
    schedule as _schedule,
    standings as _standings,
    status as _status,
)


class ScheduleParams(ToolParams):
    season: int | None = Field(
        default=None,
        description="Season year 1949-2100 (default: current year).",
    )


class ResultsParams(ToolParams):
    event: str | None = Field(
        default=None,
        description=(
            "Event name substring (matched against name, short name, circuit, "
            "location, country) or an event_uuid. Default: the latest finished "
            "non-test Grand Prix of the season."
        ),
    )
    season: int | None = Field(
        default=None,
        description="Season year 1949-2100 (default: current year).",
    )
    class_name: str = Field(
        default="MotoGP",
        alias="class",
        description="Racing class: MotoGP, Moto2 or Moto3 (default MotoGP).",
    )
    session: str = Field(
        default="race",
        description=(
            "Session to classify: race (default), sprint, qualifying, practice, "
            "warmup, or a session UUID from the event's sessions."
        ),
    )


class StandingsParams(ToolParams):
    season: int | None = Field(
        default=None,
        description="Season year 1949-2100 (default: current year).",
    )
    class_name: str = Field(
        default="MotoGP",
        alias="class",
        description="Racing class: MotoGP, Moto2 or Moto3 (default MotoGP).",
    )


class RidersParams(ToolParams):
    season: int | None = Field(
        default=None,
        description=(
            "Season year 1949-2100 (default: current year). The Pulselive "
            "directory only holds the current career step; other seasons fall "
            "back to world standings."
        ),
    )
    class_name: str = Field(
        default="MotoGP",
        alias="class",
        description="Racing class: MotoGP, Moto2 or Moto3 (default MotoGP).",
    )


def _error(exc: MotoGpError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"MotoGP {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except MotoGpError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_schedule(services: Services, args: ScheduleParams) -> Any:
    try:
        return _schedule(services, season=args.season)
    except MotoGpError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("schedule", exc)


def handle_results(services: Services, args: ResultsParams) -> Any:
    try:
        return _results(
            services,
            event=args.event,
            season=args.season,
            cls=args.class_name,
            session=args.session,
        )
    except MotoGpError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("results", exc)


def handle_standings(services: Services, args: StandingsParams) -> Any:
    try:
        return _standings(services, season=args.season, cls=args.class_name)
    except MotoGpError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("standings", exc)


def handle_riders(services: Services, args: RidersParams) -> Any:
    try:
        return _riders(services, season=args.season, cls=args.class_name)
    except MotoGpError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("riders", exc)
