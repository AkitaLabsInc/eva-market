"""Parameter models and handlers for the grid-pulse plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import GridError, GridStore


class GridIntensityParams(ToolParams):
    zone: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description=(
            "Electricity Maps zone key such as 'DE', 'DK-DK2' or 'US-CAL-CISO'. "
            "Use grid_status for provider configuration."
        ),
    )


class GridMixParams(ToolParams):
    zone: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Electricity Maps zone key such as 'DE' or 'US-CAL-CISO'.",
    )


class GridPriceParams(ToolParams):
    zone: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description=(
            "Electricity Maps zone key for a day-ahead price market (mainly Europe, "
            "e.g. 'DE' or 'DK-DK2')."
        ),
    )


class GridUsRegionParams(ToolParams):
    region_code: str = Field(
        default="US48",
        min_length=1,
        max_length=16,
        description=(
            "EIA balancing-authority/region code from electricity/rto/region-data "
            "(default 'US48'; examples: CISO, PJM, ERCO, MISO, ISNE, NYIS)."
        ),
    )
    metric: Literal["demand", "forecast", "net_generation", "total_interchange"] = Field(
        default="demand",
        description=(
            "EIA-930 metric: 'demand' (D), 'forecast' (DF, day-ahead demand forecast), "
            "'net_generation' (NG) or 'total_interchange' (TI)."
        ),
    )
    limit: int = Field(
        default=24,
        ge=1,
        le=168,
        description="Number of latest hourly observations to return (1-168, default 24).",
    )


def _store(services: Services) -> GridStore:
    return GridStore(services)


def _error(exc: GridError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    return _store(services).status()


def intensity(services: Services, args: GridIntensityParams) -> object:
    try:
        return _store(services).intensity(args.zone)
    except GridError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Grid carbon intensity lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def mix(services: Services, args: GridMixParams) -> object:
    try:
        return _store(services).mix(args.zone)
    except GridError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Grid mix lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )


def price(services: Services, args: GridPriceParams) -> object:
    try:
        return _store(services).price(args.zone)
    except GridError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Grid price lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )


def us_region(services: Services, args: GridUsRegionParams) -> object:
    try:
        return _store(services).us_region(
            region_code=args.region_code, metric=args.metric, limit=args.limit
        )
    except GridError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"EIA regional grid series lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )
