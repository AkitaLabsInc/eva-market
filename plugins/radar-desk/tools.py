"""Parameter models and handlers for the radar-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import RadarError, RadarStore


class RadarFramesParams(ToolParams):
    kind: str | None = Field(
        default=None,
        description="Frame set: past, nowcast or all (default all).",
    )
    limit: int | None = Field(
        default=None,
        description=(
            "Maximum frames to return (1-30, default 10). When fewer than matched, "
            "the most recent frames are returned in chronological order."
        ),
    )


class RadarTileParams(ToolParams):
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
    zoom: int | None = Field(
        default=None,
        description=(
            "Slippy-map zoom level 1-10 (default 7). RainViewer docs state the "
            "maximum useful zoom is 7; 8-10 are accepted with a warning."
        ),
    )
    size: int | None = Field(
        default=None,
        description="Tile size in pixels: 256 or 512 (default 256).",
    )
    color: int | None = Field(
        default=None,
        description=(
            "RainViewer color scheme id 1-8 (default 2, Universal Blue; current "
            "docs list only scheme 2)."
        ),
    )
    smooth: bool | None = Field(
        default=None,
        description="Smooth the radar image — options smooth flag (default true).",
    )
    snow: bool | None = Field(
        default=None,
        description="Show snow colouring — options snow flag (default true).",
    )
    kind: str | None = Field(
        default=None,
        description=(
            "Which frame to use: past, nowcast or all (default all — the latest "
            "available frame across both lists)."
        ),
    )


def _error(exc: RadarError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _failed(action: str, exc: Exception) -> ToolError:
    return ToolError(
        f"Radar Desk {action} failed ({type(exc).__name__}).", {"reason": "error"}
    )


def status(services: Services) -> object:
    try:
        return RadarStore(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("status", exc)


def frames(services: Services, args: RadarFramesParams) -> object:
    try:
        return RadarStore(services).frames(args.kind, args.limit)
    except RadarError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("frame lookup", exc)


def tile_url(services: Services, args: RadarTileParams) -> object:
    try:
        return RadarStore(services).tile_url(
            args.lat,
            args.lon,
            args.zoom,
            args.size,
            args.color,
            args.smooth,
            args.snow,
            args.kind,
        )
    except RadarError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _failed("tile lookup", exc)
