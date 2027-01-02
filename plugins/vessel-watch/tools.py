"""Parameter models and handlers for the vessel-watch plugin."""

from __future__ import annotations

import logging
from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_LOOKUP_LIMIT,
    DEFAULT_NEARBY_LIMIT,
    MAX_MAX_LIMIT,
    MAX_RADIUS_KM,
    MAX_TIMESPAN_MINUTES,
    VesselError,
    lookup,
    nearby,
    status,
)

logger = logging.getLogger(__name__)


class LookupParams(ToolParams):
    query: str = Field(
        description=(
            "Vessel name (at least 3 characters), 7-digit IMO number or 9-digit MMSI. "
            "Labels such as 'IMO 9241061' or 'MMSI 310627000' are accepted in auto mode."
        )
    )
    kind: Literal["auto", "name", "mmsi", "imo"] = Field(
        default="auto",
        description=(
            "How to read query: 'auto' detects 7-digit IMO, 9-digit MMSI or IMO/MMSI "
            "labels and treats everything else as a name; 'name', 'mmsi' or 'imo' "
            "force one kind."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LOOKUP_LIMIT,
        ge=1,
        le=MAX_MAX_LIMIT,
        description=(
            "Maximum vessels to return and position requests to make (default 5, "
            f"max {MAX_MAX_LIMIT}); clamped to the plugin max_limit setting."
        ),
    )
    timespan_minutes: int | None = Field(
        default=None,
        ge=1,
        le=MAX_TIMESPAN_MINUTES,
        description=(
            "Maximum position age in minutes (1-2880). Omit to use the MarineTraffic "
            "default (5 minutes)."
        ),
    )
    include_position: bool = Field(
        default=True,
        description=(
            "Fetch the latest position for each matched vessel (one API request per "
            "vessel). Set false to return search identities only, saving API calls."
        ),
    )


class NearbyParams(ToolParams):
    lamin: float | None = Field(
        default=None,
        ge=-90,
        le=90,
        description="Southern latitude bound (-90 to 90); provide with lomin, lamax and lomax.",
    )
    lomin: float | None = Field(
        default=None,
        ge=-180,
        le=180,
        description="Western longitude bound (-180 to 180); antimeridian crossing is not supported.",
    )
    lamax: float | None = Field(
        default=None,
        ge=-90,
        le=90,
        description="Northern latitude bound (-90 to 90); must be greater than lamin.",
    )
    lomax: float | None = Field(
        default=None,
        ge=-180,
        le=180,
        description="Eastern longitude bound (-180 to 180); must be greater than lomin.",
    )
    lat: float | None = Field(
        default=None,
        ge=-90,
        le=90,
        description="Centre latitude for a radius search; provide with lon instead of a bounding box.",
    )
    lon: float | None = Field(
        default=None,
        ge=-180,
        le=180,
        description="Centre longitude for a radius search; provide with lat instead of a bounding box.",
    )
    radius_km: float | None = Field(
        default=None,
        gt=0,
        le=MAX_RADIUS_KM,
        description=(
            "Radius in kilometres around lat/lon (default 25, max 250). Converted to "
            "a bounding box before the request; only valid with lat and lon."
        ),
    )
    limit: int = Field(
        default=DEFAULT_NEARBY_LIMIT,
        ge=1,
        le=MAX_MAX_LIMIT,
        description=(
            "Maximum vessels to return, nearest first (default 25, max "
            f"{MAX_MAX_LIMIT}); clamped to the plugin max_limit setting."
        ),
    )
    timespan_minutes: int | None = Field(
        default=None,
        ge=1,
        le=MAX_TIMESPAN_MINUTES,
        description=(
            "Maximum position age in minutes (1-2880). Omit to use the MarineTraffic "
            "default (5 minutes)."
        ),
    )


def _error(exc: VesselError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    if exc.code:
        details["code"] = exc.code
    if exc.retry_after is not None:
        details["retry_after_seconds"] = exc.retry_after
    return ToolError(str(exc), details)


def handle_status(services: Services) -> object:
    try:
        return status(services)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("vessel_status failed (%s)", type(exc).__name__)
        return ToolError(f"Vessel status failed ({type(exc).__name__}).")


def handle_lookup(services: Services, args: LookupParams) -> object:
    try:
        return lookup(
            services,
            query=args.query,
            kind=args.kind,
            limit=args.limit,
            timespan_minutes=args.timespan_minutes,
            include_position=args.include_position,
        )
    except VesselError as exc:
        return _error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("vessel_lookup failed (%s)", type(exc).__name__)
        return ToolError(f"Vessel lookup failed ({type(exc).__name__}).")


def handle_nearby(services: Services, args: NearbyParams) -> object:
    try:
        return nearby(
            services,
            lamin=args.lamin,
            lomin=args.lomin,
            lamax=args.lamax,
            lomax=args.lomax,
            lat=args.lat,
            lon=args.lon,
            radius_km=args.radius_km,
            limit=args.limit,
            timespan_minutes=args.timespan_minutes,
        )
    except VesselError as exc:
        return _error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("vessel_nearby failed (%s)", type(exc).__name__)
        return ToolError(f"Vessel nearby failed ({type(exc).__name__}).")
