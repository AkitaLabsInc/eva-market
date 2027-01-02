"""Parameter models and handlers for the ontario-campsites plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_PARKS_LIMIT,
    DEFAULT_PARTY_SIZE,
    HARD_MAX_NIGHTS,
    MAX_PARKS_LIMIT,
    MAX_PARTY_SIZE,
    MIN_NIGHTS,
    MIN_PARTY_SIZE,
    OntarioCampsitesStore,
    OntarioError,
)


class ParksParams(ToolParams):
    region: str | None = Field(
        default=None,
        max_length=60,
        description=(
            "Optional region filter: Algonquin, Northern, Near North, Southwest and Central, "
            "or Southeast (aliases such as 'Northern' or 'Central' work)."
        ),
    )
    query: str | None = Field(
        default=None,
        max_length=100,
        description=(
            "Optional park or campground name search, e.g. 'Mew Lake', 'Algonquin' or "
            "'Sandbanks'."
        ),
    )
    limit: int = Field(
        default=DEFAULT_PARKS_LIMIT,
        ge=1,
        le=MAX_PARKS_LIMIT,
        description=f"Maximum park maps to return (1-{MAX_PARKS_LIMIT}, default {DEFAULT_PARKS_LIMIT}).",
    )


class AvailabilityParams(ToolParams):
    park: str | None = Field(
        default=None,
        max_length=120,
        description=(
            "Park or campground map name from campsites_parks, e.g. 'Algonquin - Mew Lake' or "
            "'Sandbanks - Outlet River A and B'. Required unless map_id is given."
        ),
    )
    map_id: int | None = Field(
        default=None,
        description=(
            "Park map id from campsites_parks (negative integer). Required unless park is given; "
            "takes precedence over park."
        ),
    )
    start_date: str = Field(
        ...,
        min_length=10,
        max_length=10,
        description="First night of the stay as an ISO date YYYY-MM-DD (today or later, Ontario time).",
    )
    nights: int = Field(
        default=1,
        ge=MIN_NIGHTS,
        le=HARD_MAX_NIGHTS,
        description=(
            f"Number of nights ({MIN_NIGHTS}-{HARD_MAX_NIGHTS}; configured max_nights defaults "
            "to 14). The checkout date is start_date + nights."
        ),
    )
    party_size: int = Field(
        default=DEFAULT_PARTY_SIZE,
        ge=MIN_PARTY_SIZE,
        le=MAX_PARTY_SIZE,
        description=f"Number of people ({MIN_PARTY_SIZE}-{MAX_PARTY_SIZE}, default {DEFAULT_PARTY_SIZE}).",
    )
    include_sites: bool = Field(
        default=False,
        description="Include the per-site list (capped at 200 sites). Default false returns counts only.",
    )


def _error(exc: OntarioError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> OntarioCampsitesStore:
    return OntarioCampsitesStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except OntarioError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Ontario Campsites status failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def parks(services: Services, args: ParksParams) -> object:
    try:
        return _store(services).parks(
            region=args.region,
            query=args.query,
            limit=args.limit,
        )
    except OntarioError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Ontario Campsites parks lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def availability(services: Services, args: AvailabilityParams) -> object:
    try:
        return _store(services).availability(
            park=args.park,
            map_id=args.map_id,
            start_date=args.start_date,
            nights=args.nights,
            party_size=args.party_size,
            include_sites=args.include_sites,
        )
    except OntarioError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Ontario Campsites availability lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def rules(services: Services) -> object:
    try:
        return _store(services).rules()
    except OntarioError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Ontario Campsites rules lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )
