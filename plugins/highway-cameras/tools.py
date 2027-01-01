"""Model-facing parameter models and tool handlers for the highway-cameras plugin.

The SDK declarations live in ``__init__.py``. Handlers turn profile services into JSON
values or ``ToolError`` and never include the API key or unredacted upstream bodies in
messages.
"""

from __future__ import annotations

import logging
from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .service import (
    DEFAULT_NEAR_LIMIT,
    DEFAULT_RADIUS_KM,
    DEFAULT_SEARCH_LIMIT,
    MAX_LIMIT,
    CameraService,
    CameraServiceError,
)
from .transport import FetchError

logger = logging.getLogger(__name__)


class CameraSearchParams(ToolParams):
    query: str | None = Field(
        default=None,
        description=(
            "Free-text match across location, roadway, source id, county, region and view "
            "descriptions, e.g. 'QEW Thompson', 'Highway 401 near Highway 427', "
            "'Quinte West', 'CR-1'. Results are ranked by match strength when query is set."
        ),
    )
    roadway: str | None = Field(
        default=None,
        description=(
            "Filter by roadway name, e.g. 'Highway 401', '401', 'QEW', 'Gardiner Expressway'. "
            "Every word must match a roadway word; numeric fragments match exactly ('4' does "
            "not match 'Highway 401')."
        ),
    )
    location: str | None = Field(
        default=None,
        description=(
            "Filter by words in the location text, e.g. 'Thompson Road', 'Toronto', "
            "'Burlington Skyway'. Every word given must appear in the location."
        ),
    )
    region: str | None = Field(
        default=None,
        description=(
            "Optional Ontario 511 region filter: Central, Eastern, Northeastern, "
            "Northwestern or Southwestern."
        ),
    )
    county: str | None = Field(
        default=None,
        description=(
            "Optional county/district filter, e.g. 'Toronto', 'Niagara', 'Simcoe', "
            "'Ottawa'. Every word given must appear in the county name."
        ),
    )
    limit: int = Field(
        default=DEFAULT_SEARCH_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum cameras to return (1-{MAX_LIMIT}, default {DEFAULT_SEARCH_LIMIT}).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Number of matching cameras to skip for paging (default 0).",
    )
    refresh: bool = Field(
        default=False,
        description="Bypass the cached camera catalogue and re-fetch it from Ontario 511.",
    )


class CameraNearParams(ToolParams):
    place: str | None = Field(
        default=None,
        description=(
            "Place name to geocode with OpenStreetMap Nominatim, e.g. 'Barrie, Ontario', "
            "'Toronto', 'Niagara Falls'. Ontario is searched first, then worldwide. Provide "
            "either place OR both lat and lon."
        ),
    )
    lat: float | None = Field(
        default=None,
        ge=-90,
        le=90,
        description="Latitude in decimal degrees, north positive (-90 to 90). Needs lon.",
    )
    lon: float | None = Field(
        default=None,
        ge=-180,
        le=180,
        description="Longitude in decimal degrees, east positive (-180 to 180). Needs lat.",
    )
    radius_km: float = Field(
        default=DEFAULT_RADIUS_KM,
        ge=0.5,
        le=500.0,
        description=f"Search radius in kilometres around the point (0.5-500, default {DEFAULT_RADIUS_KM}).",
    )
    limit: int = Field(
        default=DEFAULT_NEAR_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum cameras to return, nearest first (1-{MAX_LIMIT}, default {DEFAULT_NEAR_LIMIT}).",
    )
    refresh: bool = Field(
        default=False,
        description="Bypass cached camera and place lookups and re-fetch from the sources.",
    )


class CameraInfoParams(ToolParams):
    camera: str | int = Field(
        description=(
            "Camera site id (e.g. 157 or '157'), source id (e.g. 'CR-1'), view image id "
            "(when no camera-site id matches), or a name/location fragment such as "
            "'QEW West of Thompson Road' or 'Highway 401 near Highway 427'. A bare number "
            "is matched to camera-site ids first, then to view image ids."
        ),
    )
    refresh: bool = Field(
        default=False,
        description="Bypass the cached camera catalogue and re-fetch it from Ontario 511.",
    )


class CameraSnapshotParams(ToolParams):
    camera: str | int = Field(
        description=(
            "Camera site id (e.g. 157 or '157'), source id (e.g. 'CR-1'), view image id "
            "(when no camera-site id matches), or a name/location fragment such as "
            "'Highway 401 near Quinte West RR 33'. A bare number is matched to camera-site "
            "ids first, then to view image ids."
        ),
    )
    image_id: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Optional view image id from camera_info/cameras_search views[].image_id; "
            "selects that exact view. Mutually exclusive with view."
        ),
    )
    view: str | None = Field(
        default=None,
        description=(
            "Optional view description fragment, e.g. 'Looking North', 'Toronto Bound', "
            "'Looking Down'. Mutually exclusive with image_id."
        ),
    )
    refresh: bool = Field(
        default=False,
        description="Bypass the cached camera catalogue and re-fetch it from Ontario 511.",
    )


def _error(services: Services, exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    redaction = getattr(services, "redaction", None)
    if redaction is not None:
        try:
            return str(redaction.redact(text))
        except Exception:
            return text
    return text


def _fetch_reason(exc: FetchError) -> str:
    return {
        "rate_limit": "rate_limit",
        "not_found": "not_found",
        "refused": "refused",
        "parse": "bad_upstream_response",
        "too_large": "too_large",
    }.get(exc.kind, "upstream")


def _fetch_details(exc: FetchError) -> dict[str, Any]:
    details: dict[str, Any] = {"reason": _fetch_reason(exc)}
    if isinstance(exc.status, int):
        details["status"] = int(exc.status)
    return details


def handle_search(services: Services, args: CameraSearchParams) -> object:
    try:
        return CameraService(services).search(
            query=args.query,
            roadway=args.roadway,
            location=args.location,
            region=args.region,
            county=args.county,
            limit=args.limit,
            offset=args.offset,
            refresh=args.refresh,
        )
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except CameraServiceError as exc:
        return ToolError(_error(services, exc), {"reason": exc.reason})
    except FetchError as exc:
        return ToolError(_error(services, exc), _fetch_details(exc))
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("cameras_search failed (%s)", type(exc).__name__)
        return ToolError(f"Highway camera search failed ({type(exc).__name__}).")


def handle_near(services: Services, args: CameraNearParams) -> object:
    try:
        return CameraService(services).near(
            place=args.place,
            lat=args.lat,
            lon=args.lon,
            radius_km=args.radius_km,
            limit=args.limit,
            refresh=args.refresh,
        )
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except CameraServiceError as exc:
        return ToolError(_error(services, exc), {"reason": exc.reason})
    except FetchError as exc:
        return ToolError(_error(services, exc), _fetch_details(exc))
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("cameras_near failed (%s)", type(exc).__name__)
        return ToolError(f"Highway camera proximity search failed ({type(exc).__name__}).")


def handle_info(services: Services, args: CameraInfoParams) -> object:
    try:
        return CameraService(services).info(args.camera, refresh=args.refresh)
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except CameraServiceError as exc:
        return ToolError(_error(services, exc), {"reason": exc.reason})
    except FetchError as exc:
        return ToolError(_error(services, exc), _fetch_details(exc))
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("camera_info failed (%s)", type(exc).__name__)
        return ToolError(f"Highway camera lookup failed ({type(exc).__name__}).")


def handle_snapshot(services: Services, args: CameraSnapshotParams) -> object:
    try:
        return CameraService(services).snapshot(
            args.camera,
            image_id=args.image_id,
            view=args.view,
            refresh=args.refresh,
        )
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except CameraServiceError as exc:
        return ToolError(_error(services, exc), {"reason": exc.reason})
    except FetchError as exc:
        return ToolError(_error(services, exc), _fetch_details(exc))
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("camera_snapshot failed (%s)", type(exc).__name__)
        return ToolError(f"Highway camera snapshot failed ({type(exc).__name__}).")
