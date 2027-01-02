"""Parameter models and handlers for the wrc-desk plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_RALLY_LIMIT,
    DEFAULT_STANDINGS_LIMIT,
    WrcError,
    WrcStore,
)


class ScheduleParams(ToolParams):
    season: int | None = Field(
        default=None,
        description=(
            "Season year, e.g. 2026 or 2027. Omit for the current calendar year "
            "(the upcoming or active WRC season)."
        ),
    )


class StandingsParams(ToolParams):
    season: int | None = Field(
        default=None,
        description=(
            "Season year, e.g. 2026. Omit to use the current season if it has started, "
            "otherwise the previous completed season (with a note)."
        ),
    )
    kind: str = Field(
        default="drivers",
        description="Championship: drivers (default), co-drivers or manufacturers.",
    )
    limit: int = Field(
        default=DEFAULT_STANDINGS_LIMIT,
        description="Number of entries to return (1-100, default 20).",
    )


class RallyParams(ToolParams):
    event_id: int | None = Field(
        default=None,
        description=(
            "WRC event id from wrc_schedule, e.g. 635. Omit and pass name, or omit both "
            "for the latest completed rally."
        ),
    )
    name: str | None = Field(
        default=None,
        description=(
            "Rally name or substring to search for, e.g. 'Monte-Carlo' or 'Sardegna'. "
            "Cannot be combined with event_id."
        ),
    )
    season: int | None = Field(
        default=None,
        description=(
            "Season year to search. Omit to search the current calendar year first and "
            "then earlier seasons (or use the latest completed rally when no event is "
            "specified)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_RALLY_LIMIT,
        description="Max classification rows to return (1-50, default 10).",
    )


def _error(exc: WrcError) -> ToolError:
    details: dict[str, Any] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"WRC desk {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def _store(services: Services) -> WrcStore:
    return WrcStore(services)


def status(services: Services) -> Any:
    try:
        return _store(services).status()
    except WrcError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def schedule(services: Services, args: ScheduleParams) -> Any:
    try:
        return _store(services).schedule(season=args.season)
    except WrcError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("schedule", exc)


def standings(services: Services, args: StandingsParams) -> Any:
    try:
        return _store(services).standings(
            season=args.season,
            kind=args.kind,
            limit=args.limit,
        )
    except WrcError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("standings", exc)


def rally(services: Services, args: RallyParams) -> Any:
    try:
        return _store(services).rally(
            event_id=args.event_id,
            name=args.name,
            season=args.season,
            limit=args.limit,
        )
    except WrcError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("rally", exc)
