"""Parameter models and handlers for the civic-311 plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import CivicError, CivicStore


class RoadEventsParams(ToolParams):
    jurisdiction: str | None = Field(
        default=None,
        description=(
            "Open511 jurisdiction: 'bc' (default, DriveBC), 'all' to omit the jurisdiction "
            "filter, or an Open511 jurisdiction id such as 'drivebc.ca'. With a custom "
            "open511_base and jurisdiction omitted, no jurisdiction filter is sent."
        ),
    )
    bbox: str | None = Field(
        default=None,
        description=(
            "Optional bounding box as 'min_lon,min_lat,max_lon,max_lat' in WGS84 degrees, "
            "e.g. '-123.5,49.0,-122.5,49.5'."
        ),
    )
    limit: int = Field(default=20, ge=1, le=50, description="Maximum road events to return (1-50, default 20).")


class ServicesParams(ToolParams):
    city: str = Field(
        ...,
        min_length=1,
        max_length=80,
        description=(
            "City registry key or alias: boston, chicago, san-francisco (verified); "
            "montreal, vancouver (link_only); ottawa, surrey, toronto (unavailable). "
            "Additional cities can be configured in the cities setting."
        ),
    )


class RequestsParams(ToolParams):
    city: str = Field(
        ...,
        min_length=1,
        max_length=80,
        description="City registry key or alias (e.g. boston, chicago, san-francisco).",
    )
    status: Literal["open", "closed", "all"] = Field(
        default="open",
        description="Request status filter: 'open' (default), 'closed' or 'all' (omit status).",
    )
    service_code: str | None = Field(
        default=None,
        max_length=200,
        description="Optional service_code from civic_311_services to filter requests.",
    )
    limit: int = Field(default=20, ge=1, le=50, description="Maximum service requests to return (1-50, default 20).")


def _store(services: Services) -> CivicStore:
    return CivicStore(services)


def _error(exc: CivicError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except CivicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Civic status failed ({type(exc).__name__}).", {"reason": "error"})


def road_events(services: Services, args: RoadEventsParams) -> object:
    try:
        return _store(services).road_events(
            jurisdiction=args.jurisdiction, bbox=args.bbox, limit=args.limit
        )
    except CivicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Civic road events failed ({type(exc).__name__}).", {"reason": "error"})


def services_lookup(services: Services, args: ServicesParams) -> object:
    try:
        return _store(services).services(args.city)
    except CivicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Civic 311 services failed ({type(exc).__name__}).", {"reason": "error"})


def requests_lookup(services: Services, args: RequestsParams) -> object:
    try:
        return _store(services).requests(
            args.city, status=args.status, service_code=args.service_code, limit=args.limit
        )
    except CivicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Civic 311 requests failed ({type(exc).__name__}).", {"reason": "error"})


# Friendly aliases matching the tool names.
services = services_lookup
requests = requests_lookup
