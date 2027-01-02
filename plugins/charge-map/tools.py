"""Parameter models and handlers for the charge-map plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import ChargeError, ChargeStore


class NearbyParams(ToolParams):
    latitude: float | None = Field(
        default=None,
        ge=-90.0,
        le=90.0,
        description=(
            "Latitude in decimal degrees (-90 to 90). Required; use the maps skill "
            "to geocode an address first."
        ),
    )
    longitude: float | None = Field(
        default=None,
        ge=-180.0,
        le=180.0,
        description="Longitude in decimal degrees (-180 to 180). Required (with latitude).",
    )
    radius_km: float = Field(
        default=25.0,
        ge=0.1,
        le=100.0,
        description="Search radius in kilometres (0.1-100, default 25).",
    )
    connector: str | None = Field(
        default=None,
        max_length=64,
        description=(
            "Optional connector filter: OpenChargeMap connection type code(s) such "
            "as '25' or '25,33', or a name substring such as 'Type 2', 'CCS' or "
            "'CHAdeMO'."
        ),
    )
    limit: int = Field(
        default=25,
        ge=1,
        le=25,
        description=(
            "Maximum stations to return (1-25, default 25; also capped by the "
            "max_results setting)."
        ),
    )


class DetailParams(ToolParams):
    id: int = Field(
        ...,
        ge=1,
        le=999_999_999_999,
        description="OpenChargeMap POI (station) id, e.g. 148527.",
    )


def _store(services: Services) -> ChargeStore:
    return ChargeStore(services)


def _error(exc: ChargeError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except ChargeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Charge Map status failed ({type(exc).__name__}).", {"reason": "error"}
        )


def nearby(services: Services, args: NearbyParams) -> object:
    try:
        return _store(services).nearby(
            latitude=args.latitude,
            longitude=args.longitude,
            radius_km=args.radius_km,
            connector=args.connector,
            limit=args.limit,
        )
    except ChargeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"OpenChargeMap station lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def detail(services: Services, args: DetailParams) -> object:
    try:
        return _store(services).detail(args.id)
    except ChargeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"OpenChargeMap station detail lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )
