"""Parameter models and tool handlers for the rail-desk plugin."""

from __future__ import annotations

import logging
from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_ALERTS_LIMIT,
    DEFAULT_ARRIVALS_LIMIT,
    DEFAULT_TRAINS_LIMIT,
    RailStore,
    StoreError,
)

logger = logging.getLogger(__name__)


class AlertsParams(ToolParams):
    network: Literal["tfl", "london", "mta"] = Field(
        default="tfl",
        description=(
            "tfl (or alias london) = TfL line status/disruptions; mta = MTA service "
            "alerts (all-alerts JSON feed)."
        ),
    )
    line: str | None = Field(
        default=None,
        max_length=20,
        description=(
            "Optional line/route filter: TfL line id (e.g. 'victoria', 'elizabeth') "
            "or MTA route id (e.g. 'F', 'A', 'M4')."
        ),
    )
    include_good_service: bool = Field(
        default=False,
        description=(
            "TfL only: include Good Service statuses alongside disruptions "
            "(default false)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_ALERTS_LIMIT,
        ge=1,
        le=50,
        description="Maximum alert/status rows (1-50, default 25).",
    )


class ArrivalsParams(ToolParams):
    stop_id: str = Field(
        min_length=1,
        max_length=40,
        description=(
            "TfL NaPTAN stop id, e.g. '940GZZLUVIC' (Victoria Underground Station)."
        ),
    )
    line: str | None = Field(
        default=None,
        max_length=20,
        description="Optional TfL line id or line name filter (e.g. 'victoria').",
    )
    limit: int = Field(
        default=DEFAULT_ARRIVALS_LIMIT,
        ge=1,
        le=20,
        description="Maximum arrivals (1-20, default 10).",
    )


class TrainsParams(ToolParams):
    provider: Literal["amtraker"] = Field(
        default="amtraker",
        description="Train provider; amtraker is the only implemented provider.",
    )
    train_num: str | None = Field(
        default=None,
        max_length=12,
        description="Optional train number or train id filter (e.g. '1' or '1-2').",
    )
    limit: int = Field(
        default=DEFAULT_TRAINS_LIMIT,
        ge=1,
        le=25,
        description="Maximum trains (1-25, default 10).",
    )
    lat: float | None = Field(
        default=None,
        ge=-90,
        le=90,
        description="Optional centre latitude for a near search (requires lon); results sorted by distance.",
    )
    lon: float | None = Field(
        default=None,
        ge=-180,
        le=180,
        description="Optional centre longitude for a near search (requires lat).",
    )
    radius_km: float | None = Field(
        default=None,
        gt=0,
        le=500,
        description="Optional near radius in km (default 80 when lat/lon given, max 500).",
    )


def _fail(exc: StoreError) -> ToolError:
    details: dict[str, str | int] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _internal(name: str, exc: BaseException) -> ToolError:
    logger.error("%s failed (%s)", name, type(exc).__name__)
    return ToolError(f"{name} failed ({type(exc).__name__}).", {"reason": "internal"})


def handle_status(services: Services) -> object:
    try:
        return RailStore(services).status()
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("rail_status", exc)


def handle_alerts(services: Services, args: AlertsParams) -> object:
    try:
        return RailStore(services).alerts(
            network=args.network,
            line=args.line,
            include_good_service=args.include_good_service,
            limit=args.limit,
        )
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("rail_alerts", exc)


def handle_arrivals(services: Services, args: ArrivalsParams) -> object:
    try:
        return RailStore(services).arrivals(
            args.stop_id, line=args.line, limit=args.limit
        )
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("rail_arrivals", exc)


def handle_trains(services: Services, args: TrainsParams) -> object:
    try:
        return RailStore(services).trains(
            provider=args.provider,
            train_num=args.train_num,
            limit=args.limit,
            lat=args.lat,
            lon=args.lon,
            radius_km=args.radius_km,
        )
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("rail_trains", exc)
