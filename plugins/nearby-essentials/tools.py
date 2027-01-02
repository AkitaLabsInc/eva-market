"""Parameter models and handlers for the nearby-essentials plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import NearbyError, NearbyStore, CATEGORIES


class NearbySearchParams(ToolParams):
    lat: float = Field(
        ...,
        ge=-90,
        le=90,
        description="Latitude in decimal degrees (-90 to 90).",
    )
    lon: float = Field(
        ...,
        ge=-180,
        le=180,
        description="Longitude in decimal degrees (-180 to 180).",
    )
    category: str = Field(
        ...,
        description=(
            "One supported category: "
            + ", ".join(CATEGORIES)
            + "."
        ),
    )
    radius_m: int | None = Field(
        default=None,
        ge=100,
        le=5000,
        description=(
            "Search radius in metres (100-5000). Omit to use the plugin's "
            "default_radius_m setting (default 700)."
        ),
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=50,
        description=(
            "Maximum results (1-50). Omit to use the plugin's default_limit "
            "setting (default 20)."
        ),
    )


def _error(exc: NearbyError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return NearbyStore(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Nearby Essentials status failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def categories(services: Services) -> object:
    try:
        return NearbyStore(services).categories()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Nearby Essentials category list failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def search(services: Services, args: NearbySearchParams) -> object:
    try:
        return NearbyStore(services).search(
            args.lat,
            args.lon,
            args.category,
            radius_m=args.radius_m,
            limit=args.limit,
        )
    except NearbyError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Nearby search failed ({type(exc).__name__}).",
            {"reason": "error"},
        )
