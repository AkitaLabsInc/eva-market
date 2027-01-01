"""Model-facing parameter models and tool handlers for the border-waits plugin.

The SDK declarations live in ``__init__.py``. Handlers turn profile services into JSON values
or ``ToolError`` and never echo credentials or raw URLs in messages.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .service import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    MAX_TOP,
    BorderError,
    BorderService,
)

logger = logging.getLogger(__name__)

Direction = Literal["into-us", "into-canada", "both"]
DirectionOne = Literal["into-us", "into-canada"]
BorderFilter = Literal["canada", "mexico", "all"]
Vehicle = Literal["passenger", "commercial", "pedestrian"]
Lane = Literal["standard", "nexus", "fast", "ready", "all"]


class CrossingsParams(ToolParams):
    direction: Direction = Field(
        default="both",
        description=(
            "Which direction to list: 'into-us' (CBP feed: US ports on the Canadian and "
            "Mexican borders), 'into-canada' (CBSA feed: Canadian customs offices), or "
            "'both' (default)."
        ),
    )
    border: BorderFilter = Field(
        default="all",
        description=(
            "Filter by border: 'canada', 'mexico' or 'all' (default). Applies to the CBP "
            "feed only; CBSA crossings are always on the Canadian border."
        ),
    )
    query: str | None = Field(
        default=None,
        description=(
            "Optional name filter (port, crossing, bridge, city or CBSA location fragment), "
            "e.g. 'Niagara', 'Windsor', 'Lacolle'. Results are ranked by match strength."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum crossings to return (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )
    refresh: bool = Field(
        default=False,
        description="When true, bypass the cached feed and fetch the live source now.",
    )


class WaitsParams(ToolParams):
    direction: DirectionOne = Field(
        description=(
            "'into-us' (entering the United States, from the US CBP feed; Canadian and "
            "Mexican borders) or 'into-canada' (entering Canada, from the CBSA feed)."
        ),
    )
    crossing: str = Field(
        description=(
            "Crossing, bridge, port or customs-office name: e.g. 'Peace Bridge', "
            "'Ambassador Bridge', 'Blaine Pacific Highway', 'Pacific Highway', "
            "'St-Bernard-de-Lacolle'. An ambiguous or unknown name returns an error listing "
            "the candidates or closest known names."
        ),
    )
    vehicle: Vehicle = Field(
        default="passenger",
        description=(
            "Lane group: 'passenger' (default), 'commercial' or 'pedestrian'. CBSA's feed has "
            "no pedestrian lanes for travel into Canada."
        ),
    )
    lane: Lane = Field(
        default="standard",
        description=(
            "'standard' (general-purpose lanes, default), 'nexus' (CBP passenger NEXUS/SENTRI), "
            "'fast' (CBP commercial FAST), 'ready' (CBP ready lanes) or 'all' (every lane of the "
            "vehicle group, with the standard lane mirrored at the top level when present)."
        ),
    )
    refresh: bool = Field(
        default=False,
        description="When true, bypass the cached feed and fetch the live source now.",
    )


class SummaryParams(ToolParams):
    direction: Direction = Field(
        default="both",
        description="'into-us', 'into-canada', or 'both' (default).",
    )
    border: BorderFilter = Field(
        default="all",
        description="'canada', 'mexico' or 'all' (default); applied to the CBP feed only.",
    )
    vehicle: Vehicle = Field(
        default="passenger",
        description="Lane group to summarize: 'passenger' (default), 'commercial' or 'pedestrian'.",
    )
    lane: Literal["standard", "nexus", "fast", "ready"] = Field(
        default="standard",
        description="Single lane type to summarize (default 'standard').",
    )
    top: int = Field(
        default=5,
        ge=1,
        le=MAX_TOP,
        description=f"Number of worst-delay crossings to include per direction (1-{MAX_TOP}, default 5).",
    )
    refresh: bool = Field(
        default=False,
        description="When true, bypass the cached feed and fetch the live source now.",
    )


def _tool_error(exc: BorderError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.source:
        details["source"] = exc.source
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    logger.error("border %s failed (%s)", what, type(exc).__name__)
    return ToolError(f"Border {what} request failed ({type(exc).__name__}).")


def _service(services: Services) -> BorderService:
    return BorderService(services)


def handle_crossings(services: Services, args: CrossingsParams) -> Any:
    try:
        return _service(services).crossings(
            direction=args.direction,
            border=args.border,
            query=args.query,
            limit=args.limit,
            refresh=args.refresh,
        )
    except BorderError as exc:
        return _tool_error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("crossings", exc)


def handle_waits(services: Services, args: WaitsParams) -> Any:
    try:
        return _service(services).waits(
            direction=args.direction,
            crossing=args.crossing,
            vehicle=args.vehicle,
            lane=args.lane,
            refresh=args.refresh,
        )
    except BorderError as exc:
        return _tool_error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("wait", exc)


def handle_summary(services: Services, args: SummaryParams) -> Any:
    try:
        return _service(services).summary(
            direction=args.direction,
            border=args.border,
            vehicle=args.vehicle,
            lane=args.lane,
            top=args.top,
            refresh=args.refresh,
        )
    except BorderError as exc:
        return _tool_error(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("summary", exc)
