"""Parameter models and handlers for the storm-belt plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import StormError, StormStore

Basin = Literal["atlantic", "east_pacific", "central_pacific"]


class StormActiveParams(ToolParams):
    basin: Basin | None = Field(
        default=None,
        description=(
            "Optional basin filter: 'atlantic', 'east_pacific' or 'central_pacific'. "
            "Omit for every basin NHC reports."
        ),
    )


class StormTrackParams(ToolParams):
    storm: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description=(
            "Active storm id (e.g. 'ep222026') or name (e.g. 'Vance'), case-insensitive."
        ),
    )


class StormOutlookParams(ToolParams):
    basin: Basin = Field(
        default="atlantic",
        description=(
            "Basin outlook: 'atlantic' (MIATWOAT), 'east_pacific' (MIATWOEP) or "
            "'central_pacific' (HFOTWOCP, default 'atlantic')."
        ),
    )


class StormAlertsParams(ToolParams):
    state: str | None = Field(
        default=None,
        max_length=2,
        description="Two-letter US state/territory code (e.g. 'FL'). Provide state OR lat/lon.",
    )
    lat: float | None = Field(
        default=None, ge=-90.0, le=90.0, description="Latitude in decimal degrees (with lon)."
    )
    lon: float | None = Field(
        default=None, ge=-180.0, le=180.0, description="Longitude in decimal degrees (with lat)."
    )


def _store(services: Services) -> StormStore:
    return StormStore(services)


def _error(exc: StormError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except StormError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Storm status failed ({type(exc).__name__}).", {"reason": "error"})


def active(services: Services, args: StormActiveParams) -> object:
    try:
        return _store(services).active(basin=args.basin)
    except StormError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Storm lookup failed ({type(exc).__name__}).", {"reason": "error"})


def track(services: Services, args: StormTrackParams) -> object:
    try:
        return _store(services).track(storm=args.storm)
    except StormError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Storm track lookup failed ({type(exc).__name__}).", {"reason": "error"})


def outlook(services: Services, args: StormOutlookParams) -> object:
    try:
        return _store(services).outlook(basin=args.basin)
    except StormError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Storm outlook lookup failed ({type(exc).__name__}).", {"reason": "error"})


def alerts(services: Services, args: StormAlertsParams) -> object:
    try:
        return _store(services).alerts(state=args.state, lat=args.lat, lon=args.lon)
    except StormError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Storm alert lookup failed ({type(exc).__name__}).", {"reason": "error"})
