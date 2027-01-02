"""Parameter models and handlers for the maps-dispatch plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_GEOCODE_LIMIT,
    MAX_GEOCODE_LIMIT,
    MapsError,
    geocode as _geocode,
    route as _route,
    status as _status,
)


class GeocodeParams(ToolParams):
    query: str = Field(description="Place name or address to geocode (for example 'Toronto City Hall').")
    limit: int = Field(
        default=DEFAULT_GEOCODE_LIMIT,
        description=f"Maximum places to return (1-{MAX_GEOCODE_LIMIT}, default {DEFAULT_GEOCODE_LIMIT}).",
    )


class RouteParams(ToolParams):
    origin: str = Field(
        description="Origin as a 'lat,lon' string (latitude first) or a place name/address."
    )
    destination: str = Field(
        description="Destination as a 'lat,lon' string (latitude first) or a place name/address."
    )


def _error(exc: MapsError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Maps {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except MapsError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_geocode(services: Services, args: GeocodeParams) -> Any:
    try:
        return _geocode(services, args.query, args.limit)
    except MapsError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("geocode", exc)


def handle_route(services: Services, args: RouteParams) -> Any:
    try:
        return _route(services, args.origin, args.destination)
    except MapsError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("route", exc)
