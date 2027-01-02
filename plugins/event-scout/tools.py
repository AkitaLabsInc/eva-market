"""Parameter models and handlers for the event-scout plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import EventError, EventStore


class SearchParams(ToolParams):
    keyword: str | None = Field(
        default=None,
        max_length=120,
        description=(
            "Optional keyword matched against event, attraction and venue text "
            "(optional, up to 120 chars)."
        ),
    )
    city: str | None = Field(
        default=None,
        max_length=100,
        description="Optional city filter, e.g. 'Toronto' or 'New York'.",
    )
    state: str | None = Field(
        default=None,
        max_length=3,
        description=(
            "Optional state/province code filter, e.g. 'ON' or 'NY' "
            "(sent as stateCode)."
        ),
    )
    country: str | None = Field(
        default=None,
        min_length=2,
        max_length=2,
        description=(
            "Optional two-letter ISO 3166-1 country code, e.g. 'US' or 'CA' "
            "(sent as countryCode). Omit for global results; there is no default country."
        ),
    )
    classification: str | None = Field(
        default=None,
        max_length=80,
        description=(
            "Optional category: music, sports, arts&theatre, family, film or "
            "miscellaneous (aliases mapped to Ticketmaster segment names), or a "
            "direct Ticketmaster classification name such as 'Comedy'."
        ),
    )
    start_date: str | None = Field(
        default=None,
        max_length=10,
        description=(
            "Optional ISO date YYYY-MM-DD; events starting on or after this UTC date "
            "(sent as startDateTime=YYYY-MM-DDT00:00:00Z)."
        ),
    )
    end_date: str | None = Field(
        default=None,
        max_length=10,
        description=(
            "Optional ISO date YYYY-MM-DD; events starting on or before this UTC date "
            "(sent as endDateTime=YYYY-MM-DDT23:59:59Z)."
        ),
    )
    limit: int = Field(
        default=20,
        ge=1,
        le=50,
        description="Maximum events to return (1-50, default 20).",
    )
    page: int = Field(
        default=0,
        ge=0,
        le=999,
        description=(
            "Page number, zero-based (default 0). Ticketmaster deep paging requires "
            "limit * page < 1000."
        ),
    )


class DetailParams(ToolParams):
    id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Ticketmaster event id, e.g. 'G5diZfkn0B-bh'.",
    )


class VenuesParams(ToolParams):
    keyword: str | None = Field(
        default=None,
        max_length=120,
        description="Optional venue name keyword, e.g. 'Madison Square Garden'.",
    )
    city: str | None = Field(
        default=None,
        max_length=100,
        description=(
            "Optional city filter, e.g. 'Toronto'. Provide keyword or city (or both). "
            "Results are also filtered by city client-side."
        ),
    )
    limit: int = Field(
        default=20,
        ge=1,
        le=50,
        description="Maximum venues to return (1-50, default 20).",
    )
    page: int = Field(
        default=0,
        ge=0,
        le=999,
        description=(
            "Page number, zero-based (default 0). Ticketmaster deep paging requires "
            "limit * page < 1000."
        ),
    )


def _error(exc: EventError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> EventStore:
    return EventStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except EventError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Event Scout status failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def search(services: Services, args: SearchParams) -> object:
    try:
        return _store(services).search(
            keyword=args.keyword,
            city=args.city,
            state=args.state,
            country=args.country,
            classification=args.classification,
            start_date=args.start_date,
            end_date=args.end_date,
            limit=args.limit,
            page=args.page,
        )
    except EventError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Event search failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def detail(services: Services, args: DetailParams) -> object:
    try:
        return _store(services).detail(args.id)
    except EventError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Event detail lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def venues(services: Services, args: VenuesParams) -> object:
    try:
        return _store(services).venues(
            keyword=args.keyword,
            city=args.city,
            limit=args.limit,
            page=args.page,
        )
    except EventError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Venue search failed ({type(exc).__name__}).",
            {"reason": "error"},
        )
