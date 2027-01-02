"""Parameter models and handlers for the fire-watch plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import FireError, FireStore

FireSource = Literal["nifc", "bc", "nasa", "all"]
FirmsDataset = Literal["VIIRS_SNPP_NRT", "MODIS_NRT"]


class FireActiveParams(ToolParams):
    source: FireSource = Field(
        default="all",
        description=(
            "Which source(s) to query: 'nifc', 'bc', 'nasa' or 'all' (default). "
            "NASA is included in 'all' only when a FIRMS MAP_KEY and lat/lon are given."
        ),
    )
    lat: float | None = Field(
        default=None,
        ge=-90.0,
        le=90.0,
        description=(
            "Latitude in decimal degrees. With lon, filters results to radius_km and "
            "builds the NASA FIRMS bounding box."
        ),
    )
    lon: float | None = Field(
        default=None,
        ge=-180.0,
        le=180.0,
        description="Longitude in decimal degrees; provide with lat.",
    )
    radius_km: float | None = Field(
        default=None,
        description=(
            "Radius in km around lat/lon (1-1000, default 50 when lat/lon are given). "
            "Filters official incidents by great-circle distance and converts to a "
            "square FIRMS bounding box."
        ),
    )
    limit: int = Field(
        default=50,
        description="Maximum fires returned newest-discovered first (1-50, default 50).",
    )


class FireFirmsParams(ToolParams):
    dataset: FirmsDataset = Field(
        default="VIIRS_SNPP_NRT",
        description="FIRMS dataset: 'VIIRS_SNPP_NRT' (default) or 'MODIS_NRT'.",
    )
    bbox: str | None = Field(
        default=None,
        description=(
            "Bounding box 'west,south,east,north' in decimal degrees (e.g. '-80,43,-79,44'). "
            "Provide bbox OR lat/lon (with optional radius_km), not both."
        ),
    )
    lat: float | None = Field(
        default=None,
        ge=-90.0,
        le=90.0,
        description="Latitude in decimal degrees (alternative to bbox; provide with lon).",
    )
    lon: float | None = Field(
        default=None,
        ge=-180.0,
        le=180.0,
        description="Longitude in decimal degrees (alternative to bbox; provide with lat).",
    )
    radius_km: float | None = Field(
        default=None,
        description=(
            "Radius in km around lat/lon (1-1000, default 50); converted to a square "
            "bounding box for the FIRMS area endpoint."
        ),
    )
    days: int = Field(
        default=1,
        description="FIRMS day range (1-5, default 1).",
    )
    limit: int = Field(
        default=100,
        description="Maximum detections returned newest first (1-200, default 100).",
    )


def _error(exc: FireError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> FireStore:
    return FireStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except FireError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Fire status failed ({type(exc).__name__}).", {"reason": "error"})


def active(services: Services, args: FireActiveParams) -> object:
    try:
        return _store(services).active(
            source=args.source,
            lat=args.lat,
            lon=args.lon,
            radius_km=args.radius_km,
            limit=args.limit,
        )
    except FireError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Fire active lookup failed ({type(exc).__name__}).", {"reason": "error"})


def firms(services: Services, args: FireFirmsParams) -> object:
    try:
        return _store(services).firms(
            dataset=args.dataset,
            bbox=args.bbox,
            lat=args.lat,
            lon=args.lon,
            radius_km=args.radius_km,
            days=args.days,
            limit=args.limit,
        )
    except FireError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Fire FIRMS lookup failed ({type(exc).__name__}).", {"reason": "error"})
