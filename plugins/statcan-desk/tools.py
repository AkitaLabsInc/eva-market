"""Parameter models and tool handlers for the statcan-desk plugin."""

from __future__ import annotations

import logging

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import StatcanStore, StoreError

logger = logging.getLogger(__name__)


class StatusParams(ToolParams):
    probe: bool = Field(
        default=False,
        description="When true, make one light request to each source and report reachability. Default false.",
    )


class CubeParams(ToolParams):
    product_id: int = Field(
        ge=1,
        le=99_999_999,
        description=(
            "Statistics Canada product id (table number without dashes), e.g. 14100287 for the "
            "Consumer Price Index or 18100004 for CPI monthly. Metadata only, no data points."
        ),
    )


class VectorsParams(ToolParams):
    vector_ids: str = Field(
        min_length=1,
        max_length=300,
        description=(
            "One or more Statistics Canada vector ids as a comma-separated string (up to 20), "
            "e.g. '793469' or '793469,793470'. Vector ids come from a cube's series metadata."
        ),
    )
    latest_n: int | None = Field(
        default=None,
        ge=1,
        le=25,
        description="Number of most recent periods per vector (1-25, default from settings: 5).",
    )


class BocSeriesParams(ToolParams):
    series: str = Field(
        min_length=1,
        max_length=300,
        description=(
            "Bank of Canada Valet series name(s), comma-separated (up to 10), e.g. 'FXUSDCAD' "
            "or 'FXUSDCAD,FXEURCAD'. Case-insensitive; labels come back in `series`."
        ),
    )
    start: str | None = Field(
        default=None,
        description="Optional start date YYYY-MM-DD.",
    )
    end: str | None = Field(
        default=None,
        description="Optional end date YYYY-MM-DD.",
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=500,
        description=(
            "Maximum observations returned (most recent kept when truncated; default from "
            "settings: 60, max 500)."
        ),
    )


class BocListsParams(ToolParams):
    kind: str = Field(
        default="series",
        description="Which Valet list to search: 'series' (default) or 'groups'.",
    )
    query: str | None = Field(
        default=None,
        max_length=100,
        description="Optional case-insensitive filter matched against series/group id, label and description.",
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=200,
        description="Maximum list entries returned (default 25, max 200).",
    )


def _fail(exc: StoreError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _internal(name: str, exc: BaseException) -> ToolError:
    logger.error("%s failed (%s)", name, type(exc).__name__)
    return ToolError(f"{name} failed ({type(exc).__name__}).", {"reason": "internal"})


def handle_status(services: Services, args: StatusParams) -> object:
    try:
        return StatcanStore(services).status(probe=bool(args.probe))
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("statcan_status", exc)


def handle_cube(services: Services, args: CubeParams) -> object:
    try:
        return StatcanStore(services).cube(args.product_id)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("statcan_cube", exc)


def handle_vectors(services: Services, args: VectorsParams) -> object:
    try:
        return StatcanStore(services).vectors(args.vector_ids, args.latest_n)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("statcan_vectors", exc)


def handle_boc_series(services: Services, args: BocSeriesParams) -> object:
    try:
        return StatcanStore(services).boc_series(args.series, args.start, args.end, args.limit)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("boc_series", exc)


def handle_boc_lists(services: Services, args: BocListsParams) -> object:
    try:
        return StatcanStore(services).boc_lists(args.kind, args.query, args.limit)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("boc_lists", exc)
