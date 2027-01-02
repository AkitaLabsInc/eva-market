"""Parameter models and handlers for the reef-watch plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import ReefError, ReefStore


class ReefPointParams(ToolParams):
    lat: float = Field(
        ge=-90.0,
        le=90.0,
        description=(
            "Latitude in decimal degrees (-90 to 90). Snapped to the nearest "
            "0.05-degree NOAA CRW grid-cell center."
        ),
    )
    lon: float = Field(
        ge=-180.0,
        le=180.0,
        description=(
            "Longitude in decimal degrees (-180 to 180). Snapped to the "
            "nearest 0.05-degree NOAA CRW grid-cell center."
        ),
    )


def _error(exc: ReefError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> ReefStore:
    return ReefStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except ReefError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Reef status failed ({type(exc).__name__}).", {"reason": "error"}
        )


def legend(services: Services) -> object:
    try:
        return _store(services).legend()
    except ReefError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Reef legend failed ({type(exc).__name__}).", {"reason": "error"}
        )


def point(services: Services, args: ReefPointParams) -> object:
    try:
        return _store(services).point(args.lat, args.lon)
    except ReefError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Reef point lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def sst(services: Services, args: ReefPointParams) -> object:
    try:
        return _store(services).sst(args.lat, args.lon)
    except ReefError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Reef SST anomaly lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )
