"""Parameter models and handlers for the hazard-watch plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import HazardError, HazardStore


class HazardAlertsParams(ToolParams):
    lat: float = Field(..., ge=-90.0, le=90.0, description="Latitude in decimal degrees.")
    lon: float = Field(..., ge=-180.0, le=180.0, description="Longitude in decimal degrees.")
    country: Literal["us", "ca", "all"] | None = Field(
        default=None,
        description=(
            "Which alert authority to query: 'us' (NWS point alerts), 'ca' (ECCC GeoMet "
            "alerts), 'all' or omitted (every enabled country in settings)."
        ),
    )


class HazardFloodParams(ToolParams):
    lat: float = Field(..., ge=-90.0, le=90.0, description="Latitude in decimal degrees.")
    lon: float = Field(..., ge=-180.0, le=180.0, description="Longitude in decimal degrees.")
    country: Literal["uk", "ca", "all"] | None = Field(
        default=None,
        description=(
            "Flood/monitoring feed: 'uk' (Environment Agency flood warnings), 'ca' "
            "(ECCC GeoMet hydrometric stations), 'all' or omitted (every enabled source)."
        ),
    )


class HazardQuakesParams(ToolParams):
    lat: float = Field(..., ge=-90.0, le=90.0, description="Latitude in decimal degrees.")
    lon: float = Field(..., ge=-180.0, le=180.0, description="Longitude in decimal degrees.")
    radius_km: float = Field(
        default=100.0,
        ge=1.0,
        le=2000.0,
        description="Search radius in kilometres (1-2000, default 100).",
    )
    min_magnitude: float = Field(
        default=2.5,
        ge=0.0,
        le=10.0,
        description="Minimum earthquake magnitude (0-10, default 2.5).",
    )
    days: int = Field(
        default=7,
        ge=1,
        le=90,
        description="Look-back window in days (1-90, default 7).",
    )


class HazardGlobalParams(ToolParams):
    type: Literal["EQ", "TC", "FL", "VO", "WF", "DR", "all"] = Field(
        default="all",
        description=(
            "GDACS event type: EQ (earthquake), TC (tropical cyclone), FL (flood), "
            "VO (volcano), WF (wildfire), DR (drought) or all (default all)."
        ),
    )
    min_alert: Literal["Green", "Orange", "Red"] = Field(
        default="Orange",
        description="Minimum GDACS alert level: Green, Orange or Red (default Orange).",
    )
    limit: int = Field(
        default=25,
        ge=1,
        le=25,
        description="Maximum global alerts to return (1-25, default 25).",
    )
    days: int = Field(
        default=7,
        ge=1,
        le=30,
        description="Look-back window in days (1-30, default 7).",
    )


def _store(services: Services) -> HazardStore:
    return HazardStore(services)


def _error(exc: HazardError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    return _store(services).status()


def alerts(services: Services, args: HazardAlertsParams) -> object:
    try:
        return _store(services).alerts(
            lat=args.lat, lon=args.lon, country=args.country
        )
    except HazardError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Hazard alerts failed ({type(exc).__name__}).", {"reason": "error"}
        )


def flood(services: Services, args: HazardFloodParams) -> object:
    try:
        return _store(services).flood(
            lat=args.lat, lon=args.lon, country=args.country
        )
    except HazardError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Hazard flood lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )


def quakes(services: Services, args: HazardQuakesParams) -> object:
    try:
        return _store(services).quakes(
            lat=args.lat,
            lon=args.lon,
            radius_km=args.radius_km,
            min_magnitude=args.min_magnitude,
            days=args.days,
        )
    except HazardError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Hazard earthquake lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def global_alerts(services: Services, args: HazardGlobalParams) -> object:
    try:
        return _store(services).global_alerts(
            type=args.type,
            min_alert=args.min_alert,
            limit=args.limit,
            days=args.days,
        )
    except HazardError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Hazard global alert lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )
