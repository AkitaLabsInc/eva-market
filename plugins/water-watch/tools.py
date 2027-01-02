"""Parameter models and handlers for the water-watch plugin.

Every handler returns a JSON-serializable result or a ``ToolError``; no exception
escapes the tool boundary.
"""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import WaterError, WaterStore


class GaugeParams(ToolParams):
    source: Literal["usgs", "canada"] = Field(
        ...,
        description="Data source: 'usgs' (NWIS instantaneous values) or 'canada' (ECCC MSC GeoMet hydrometric).",
    )
    site_id: str = Field(
        ...,
        max_length=32,
        description="USGS site number (e.g. '01646500') or ECCC station number (e.g. '02GA016').",
    )
    params: list[str] | str | None = Field(
        default=None,
        description="USGS parameter codes (default 00060,00065 = discharge cfs + gage height ft; names discharge/gage_height also accepted) or Canada fields level/discharge (default both).",
    )


class NearbyParams(ToolParams):
    lat: float = Field(..., ge=-90, le=90, description="Latitude in decimal degrees (-90..90).")
    lon: float = Field(..., ge=-180, le=180, description="Longitude in decimal degrees (-180..180).")
    radius_km: float = Field(
        default=25.0,
        gt=0,
        le=100,
        description="Search radius in km (0 < radius_km <= 100, default 25).",
    )
    source: Literal["usgs", "canada", "both"] = Field(
        default="both",
        description="Source to search: usgs, canada or both (default both).",
    )
    limit: int = Field(
        default=10,
        ge=1,
        le=15,
        description="Maximum gauges returned (1-15, default 10).",
    )
    params: list[str] | str | None = Field(
        default=None,
        description="Parameter filter (USGS codes or Canada level/discharge; defaults to discharge + gage height/level).",
    )


class MarineParams(ToolParams):
    station_id: str = Field(
        ...,
        max_length=16,
        description="NOAA NDBC 5-character station id, e.g. '44025' or '41009'.",
    )


def _error(exc: WaterError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> WaterStore:
    return WaterStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Water Watch status failed ({type(exc).__name__}).", {"reason": "error"}
        )


def gauge(services: Services, args: GaugeParams) -> object:
    try:
        return _store(services).gauge(args.source, args.site_id, params=args.params)
    except WaterError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Water gauge lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )


def nearby(services: Services, args: NearbyParams) -> object:
    try:
        return _store(services).nearby(
            args.lat,
            args.lon,
            radius_km=args.radius_km,
            source=args.source,
            limit=args.limit,
            params=args.params,
        )
    except WaterError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Nearby water gauge search failed ({type(exc).__name__}).", {"reason": "error"}
        )


def marine(services: Services, args: MarineParams) -> object:
    try:
        return _store(services).marine(args.station_id)
    except WaterError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Marine observation lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )
