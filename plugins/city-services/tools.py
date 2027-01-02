"""Parameter models and handlers for the city-services plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import CityError, CityStore


class City311Params(ToolParams):
    city: str = Field(
        min_length=1,
        max_length=80,
        description=(
            "City to query: nyc, vancouver (verified) or toronto (registered but unavailable "
            "through an API). Unknown cities return a ToolError listing supported cities."
        ),
    )
    query: str | None = Field(
        default=None,
        max_length=120,
        description=(
            "Optional free-text filter matched against complaint type, descriptor, address "
            "and borough/area (NYC) or full-text search over the request (Vancouver)."
        ),
    )
    days: int = Field(
        default=7,
        ge=1,
        le=30,
        description="Look back this many days from now (1-30, default 7).",
    )
    limit: int = Field(
        default=15,
        ge=1,
        le=25,
        description="Maximum normalized records to return (1-25, default 15).",
    )


class CityWasteParams(ToolParams):
    city: str = Field(
        min_length=1,
        max_length=80,
        description="City to query: toronto or calgary. Unknown cities return a ToolError.",
    )
    query: str | None = Field(
        default=None,
        max_length=120,
        description=(
            "Toronto: a collection calendar area (e.g. 'Tuesday1'), a weekday (e.g. 'Tuesday') "
            "for dated CKAN schedule rows, or omitted for the area-level ArcGIS schedule. "
            "Calgary: required address or community substring (e.g. 'CANYON MEADOWS')."
        ),
    )
    limit: int = Field(
        default=25,
        ge=1,
        le=25,
        description="Maximum normalized schedule rows to return (1-25, default 25).",
    )


def _error(exc: CityError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> CityStore:
    return CityStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except CityError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"City status failed ({type(exc).__name__}).", {"reason": "error"})


def city_311(services: Services, args: City311Params) -> object:
    try:
        return _store(services).records_311(
            args.city, query=args.query, days=args.days, limit=args.limit
        )
    except CityError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"City 311 lookup failed ({type(exc).__name__}).", {"reason": "error"})


def city_waste(services: Services, args: CityWasteParams) -> object:
    try:
        return _store(services).waste(args.city, query=args.query, limit=args.limit)
    except CityError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"City waste lookup failed ({type(exc).__name__}).", {"reason": "error"})


# Friendly aliases matching the tool names.
records_311 = city_311
waste = city_waste
