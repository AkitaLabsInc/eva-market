"""Parameter models and handlers for the brewery-desk plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import BreweryError
from .store import detail as _detail
from .store import search as _search
from .store import status as _status
from .store import types as _types


class SearchParams(ToolParams):
    query: str | None = Field(
        default=None,
        description=(
            "Brewery-name search term (partial, case-insensitive). Used alone it "
            "calls /v1/breweries/search; combined with location/type/postal "
            "filters it is sent as by_name."
        ),
    )
    city: str | None = Field(
        default=None,
        description="City filter (for example 'Toronto').",
    )
    state: str | None = Field(
        default=None,
        description=(
            "Full state or province name (for example 'New York' or 'Ontario'); "
            "two-letter abbreviations are rejected because the API requires full names."
        ),
    )
    country: str | None = Field(
        default=None,
        description="Country filter (for example 'United States' or 'Canada').",
    )
    type: str | None = Field(
        default=None,
        description=(
            "Brewery type filter (see brewery_types): micro, nano, regional, "
            "brewpub, large, planning, bar, contract, proprietor, closed, taproom, "
            "cidery or beergarden."
        ),
    )
    postal: str | None = Field(
        default=None,
        description="Postal or ZIP code filter (for example '90210' or 'K1A 0B1').",
    )
    limit: int = Field(
        default=10,
        description="Maximum results to return (1-25, default 10).",
    )


class DetailParams(ToolParams):
    id: str = Field(
        description="Open Brewery DB brewery id (UUID, for example 'ae7b3174-8be8-4d53-a3a5-9b8240970eea').",
    )


def _error(exc: BreweryError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Brewery {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except BreweryError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_search(services: Services, args: SearchParams) -> Any:
    try:
        return _search(
            services,
            query=args.query,
            city=args.city,
            state=args.state,
            country=args.country,
            brewery_type=args.type,
            postal=args.postal,
            limit=args.limit,
        )
    except BreweryError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)


def handle_detail(services: Services, args: DetailParams) -> Any:
    try:
        return _detail(services, args.id)
    except BreweryError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("detail", exc)


def handle_types(services: Services) -> Any:
    try:
        return _types(services)
    except BreweryError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("types", exc)
