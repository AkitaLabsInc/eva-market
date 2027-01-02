"""Parameter models and handlers for the nascar-desk plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_STANDINGS_LIMIT,
    NascarError,
    NascarStore,
)


class ScheduleParams(ToolParams):
    series: str = Field(
        default="cup",
        description="NASCAR series: cup (default, series_id 1), xfinity (2) or trucks (3).",
    )
    season: int | None = Field(
        default=None,
        description=(
            "Season year, e.g. 2027. Omit for the current calendar year (with a fallback "
            "to the most recent published schedule)."
        ),
    )


class RaceParams(ToolParams):
    series: str = Field(
        default="cup",
        description="NASCAR series: cup (default, series_id 1), xfinity (2) or trucks (3).",
    )
    race_id: int | None = Field(
        default=None,
        description=(
            "NASCAR race_id from nascar_schedule, e.g. 5601. Omit (or set latest=true) "
            "to get the latest completed race."
        ),
    )
    latest: bool = Field(
        default=False,
        description=(
            "When true (or when race_id is omitted), return the latest completed race "
            "instead of a specific race_id."
        ),
    )
    season: int | None = Field(
        default=None,
        description=(
            "Season year for the race. Optional: inferred from race_id or latest when "
            "omitted."
        ),
    )
    limit: int | None = Field(
        default=None,
        description="Max result rows to return (1-100); omit for the full classified field.",
    )


class StandingsParams(ToolParams):
    series: str = Field(
        default="cup",
        description="NASCAR series: cup (default, series_id 1), xfinity (2) or trucks (3).",
    )
    season: int | None = Field(
        default=None,
        description=(
            "Season year, e.g. 2026. Omit to use the current season if it has started, "
            "otherwise the most recent completed season (with a note)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_STANDINGS_LIMIT,
        description="Number of drivers to return (1-100, default 20).",
    )


def _error(exc: NascarError) -> ToolError:
    details: dict[str, Any] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"NASCAR desk {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def _store(services: Services) -> NascarStore:
    return NascarStore(services)


def status(services: Services) -> Any:
    try:
        return _store(services).status()
    except NascarError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def schedule(services: Services, args: ScheduleParams) -> Any:
    try:
        return _store(services).schedule(series=args.series, season=args.season)
    except NascarError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("schedule", exc)


def race(services: Services, args: RaceParams) -> Any:
    try:
        return _store(services).race(
            series=args.series,
            race_id=args.race_id,
            latest=args.latest,
            season=args.season,
            limit=args.limit,
        )
    except NascarError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("race", exc)


def standings(services: Services, args: StandingsParams) -> Any:
    try:
        return _store(services).standings(
            series=args.series,
            season=args.season,
            limit=args.limit,
        )
    except NascarError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("standings", exc)
