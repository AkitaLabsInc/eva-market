"""Parameter models and handlers for the bikeshare-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import BikeShareError, BikeShareStore


class BikeshareStationsParams(ToolParams):
    city: str = Field(
        ...,
        description=(
            "Supported city key: nyc, toronto, montreal, chicago, vancouver or london "
            "(aliases such as van, mtl, chi and ldn are accepted)."
        ),
    )
    query: str | None = Field(
        default=None,
        description="Optional case-insensitive substring match on station name (e.g. 'Union').",
    )
    lat: float | None = Field(
        default=None,
        description=(
            "Optional latitude in decimal degrees (-90 to 90). Pair with lon to add "
            "distance_m and sort nearest-first; geocode an address first if needed."
        ),
    )
    lon: float | None = Field(
        default=None,
        description="Optional longitude in decimal degrees (-180 to 180); required with lat.",
    )
    radius_m: int | None = Field(
        default=None,
        description=(
            "Optional radius in metres (1-100000) around lat/lon; requires lat and lon. "
            "Only stations at or within this distance are returned."
        ),
    )
    limit: int | None = Field(
        default=None,
        description="Maximum stations to return (1-30; default 10). Larger values are capped at 30.",
    )


class BikeshareStationParams(ToolParams):
    city: str = Field(
        ...,
        description="Supported city key: nyc, toronto, montreal, chicago, vancouver or london.",
    )
    station_id: str = Field(
        ...,
        description=(
            "Station id from bikeshare_stations. For London use a TfL BikePoint id such as "
            "BikePoints_1 (the bare number 1 is also accepted)."
        ),
    )


def _error(exc: BikeShareError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _failed(action: str, exc: Exception) -> ToolError:
    return ToolError(
        f"Bike Share Desk {action} failed ({type(exc).__name__}).", {"reason": "error"}
    )


def status(services: Services) -> object:
    try:
        return BikeShareStore(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("status", exc)


def cities(services: Services) -> object:
    try:
        return BikeShareStore(services).cities()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("city list", exc)


def stations(services: Services, args: BikeshareStationsParams) -> object:
    try:
        return BikeShareStore(services).stations(
            args.city,
            query=args.query,
            lat=args.lat,
            lon=args.lon,
            radius_m=args.radius_m,
            limit=args.limit,
        )
    except BikeShareError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("station list", exc)


def station(services: Services, args: BikeshareStationParams) -> object:
    try:
        return BikeShareStore(services).station(args.city, args.station_id)
    except BikeShareError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("station lookup", exc)
