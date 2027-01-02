"""Parameter models and handlers for the air-watch plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import AirError, AirStore


class AirCurrentParams(ToolParams):
    lat: float = Field(..., ge=-90.0, le=90.0, description="Latitude in decimal degrees.")
    lon: float = Field(..., ge=-180.0, le=180.0, description="Longitude in decimal degrees.")
    sources: str | list[str] | None = Field(
        default=None,
        description=(
            "Optional source subset: comma-separated string or list using 'open-meteo', "
            "'airnow' and/or 'purpleair'. Omit to use Open-Meteo plus every keyed source "
            "whose API key is configured."
        ),
    )
    radius_km: float | None = Field(
        default=None,
        ge=1.0,
        le=100.0,
        description=(
            "Optional PurpleAir search radius in km (1-100). Defaults to the "
            "purpleair_radius_km setting."
        ),
    )


class AirForecastParams(ToolParams):
    lat: float = Field(..., ge=-90.0, le=90.0, description="Latitude in decimal degrees.")
    lon: float = Field(..., ge=-180.0, le=180.0, description="Longitude in decimal degrees.")


def _store(services: Services) -> AirStore:
    return AirStore(services)


def _error(exc: AirError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    return _store(services).status()


def current(services: Services, args: AirCurrentParams) -> object:
    try:
        return _store(services).current(
            lat=args.lat,
            lon=args.lon,
            sources=args.sources,
            radius_km=args.radius_km,
        )
    except AirError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Air quality lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )


def forecast(services: Services, args: AirForecastParams) -> object:
    try:
        return _store(services).open_meteo_forecast(args.lat, args.lon)
    except AirError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Air quality forecast failed ({type(exc).__name__}).", {"reason": "error"}
        )
