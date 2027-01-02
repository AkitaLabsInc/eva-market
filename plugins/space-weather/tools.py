"""Parameter models and handlers for the space-weather plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import SpaceError, SpaceStore


class SpaceKpParams(ToolParams):
    hours: int = Field(
        default=24,
        description="Hours of Kp history to return (1-48, default 24).",
    )


class SpaceSolarWindParams(ToolParams):
    hours: int = Field(
        default=24,
        description="Hours of solar wind to summarize (1-24, default 24).",
    )


class SpaceAlertsParams(ToolParams):
    limit: int = Field(
        default=10,
        description="Maximum SWPC alerts newest first (1-20, default 10).",
    )


class SpaceAuroraParams(ToolParams):
    lat: float | None = Field(
        default=None,
        ge=-90.0,
        le=90.0,
        description="Latitude in decimal degrees; provide with lon for a nearest-grid probability lookup.",
    )
    lon: float | None = Field(
        default=None,
        ge=-180.0,
        le=180.0,
        description="Longitude in decimal degrees; provide with lat. Omit both for the grid summary.",
    )


def _error(exc: SpaceError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> SpaceStore:
    return SpaceStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except SpaceError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Space status failed ({type(exc).__name__}).", {"reason": "error"})


def kp(services: Services, args: SpaceKpParams) -> object:
    try:
        return _store(services).kp(hours=args.hours)
    except SpaceError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Space Kp lookup failed ({type(exc).__name__}).", {"reason": "error"})


def solar_wind(services: Services, args: SpaceSolarWindParams) -> object:
    try:
        return _store(services).solar_wind(hours=args.hours)
    except SpaceError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Space solar wind lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )


def alerts(services: Services, args: SpaceAlertsParams) -> object:
    try:
        return _store(services).alerts(limit=args.limit)
    except SpaceError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Space alerts lookup failed ({type(exc).__name__}).", {"reason": "error"})


def aurora(services: Services, args: SpaceAuroraParams) -> object:
    try:
        return _store(services).aurora(lat=args.lat, lon=args.lon)
    except SpaceError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Space aurora lookup failed ({type(exc).__name__}).", {"reason": "error"})
