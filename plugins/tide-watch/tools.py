"""Parameter models and handlers for the tide-watch plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_STATIONS,
    MAX_PREDICTION_DAYS,
    MAX_STATIONS,
    TideError,
    current as _current,
    marine as _marine,
    predictions as _predictions,
    stations as _stations,
    status as _status,
)


class TideStationsParams(ToolParams):
    query: str | None = Field(
        default=None,
        description=(
            "Optional station search text: name, US state/territory code or station "
            "id (case-insensitive; all words must match)."
        ),
    )
    lat: float | None = Field(
        default=None,
        description=(
            "Optional latitude in decimal degrees (-90 to 90) for nearest-station "
            "search; requires lon."
        ),
    )
    lon: float | None = Field(
        default=None,
        description=(
            "Optional longitude in decimal degrees (-180 to 180) for nearest-station "
            "search; requires lat."
        ),
    )
    limit: int = Field(
        default=DEFAULT_STATIONS,
        description=(
            f"Maximum stations to return (1-{MAX_STATIONS}, default {DEFAULT_STATIONS})."
        ),
    )


class TidePredictionsParams(ToolParams):
    station: str = Field(
        description="NOAA station id (e.g. 8518750 for New York (The Battery)). Find one with tide_stations."
    )
    date: str | None = Field(
        default=None,
        description=(
            "Optional single date YYYY-MM-DD. Cannot be combined with start_date, "
            "end_date or days. Omit all date fields for today (UTC)."
        ),
    )
    start_date: str | None = Field(
        default=None,
        description="Optional range start YYYY-MM-DD. Defaults to today (UTC).",
    )
    end_date: str | None = Field(
        default=None,
        description=(
            "Optional range end YYYY-MM-DD. Defaults to start_date + days - 1. "
            "The whole range may span at most 7 calendar days."
        ),
    )
    days: int | None = Field(
        default=None,
        description=(
            f"Days to cover from start_date when end_date is omitted (1-{MAX_PREDICTION_DAYS}, "
            "default 1). Cannot be combined with date or end_date."
        ),
    )
    high_low: bool = Field(
        default=False,
        description=(
            "If true, request only high and low tide events (NOAA interval=hilo) "
            "instead of the default fine-grained predictions."
        ),
    )


class TideCurrentParams(ToolParams):
    station: str = Field(
        description="NOAA station id with a water level sensor (e.g. 8518750)."
    )


class MarineForecastParams(ToolParams):
    latitude: float = Field(
        description="Latitude in decimal degrees (-90 to 90)."
    )
    longitude: float = Field(
        description="Longitude in decimal degrees (-180 to 180)."
    )


def _error(exc: TideError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Tide Watch {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except TideError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_stations(services: Services, args: TideStationsParams) -> Any:
    try:
        return _stations(
            services,
            query=args.query,
            lat=args.lat,
            lon=args.lon,
            limit=args.limit,
        )
    except TideError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("stations", exc)


def handle_predictions(services: Services, args: TidePredictionsParams) -> Any:
    try:
        return _predictions(
            services,
            args.station,
            date=args.date,
            start_date=args.start_date,
            end_date=args.end_date,
            days=args.days,
            high_low=args.high_low,
        )
    except TideError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("predictions", exc)


def handle_current(services: Services, args: TideCurrentParams) -> Any:
    try:
        return _current(services, args.station)
    except TideError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("current", exc)


def handle_marine(services: Services, args: MarineForecastParams) -> Any:
    try:
        return _marine(services, args.latitude, args.longitude)
    except TideError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("marine", exc)
