"""Parameter models and tool handlers for the bundes-desk plugin."""

from __future__ import annotations

import logging
from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import BundesStore, StoreError

logger = logging.getLogger(__name__)


class HolidaysParams(ToolParams):
    year: int = Field(
        ge=2020,
        le=2035,
        description="Calendar year (2020-2035).",
    )
    state: str | None = Field(
        default=None,
        max_length=20,
        description=(
            "Optional two-letter German state code (BW, BY, BE, BB, HB, HH, HE, MV, NI, NW, RP, SL, SN, ST, SH, TH). "
            "Omit for nationwide (NATIONAL) holidays only."
        ),
    )


class AutobahnParams(ToolParams):
    road: str = Field(
        min_length=2,
        max_length=6,
        description="Autobahn id such as 'A1', 'A3', 'A7' or 'A99'.",
    )
    service: Literal["roadworks", "warnings", "closures", "webcams", "charging"] = Field(
        default="roadworks",
        description=(
            "Data service: roadworks, warnings (traffic warnings), closures, webcams or charging "
            "(electric charging stations)."
        ),
    )
    limit: int = Field(default=10, ge=1, le=25, description="Maximum items returned (1-25).")


class WarningsParams(ToolParams):
    state: str | None = Field(
        default=None,
        max_length=20,
        description=(
            "Optional two-letter state code to filter DWD warnings (BW, BY, BE, BB, HB, HH, HE, MV, NI, NW, "
            "RP, SL, SN, ST, SH, TH). Omit for all of Germany."
        ),
    )
    limit: int = Field(default=10, ge=1, le=25, description="Maximum warnings returned (1-25).")


def _fail(exc: StoreError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _internal(name: str, exc: BaseException) -> ToolError:
    logger.error("%s failed (%s)", name, type(exc).__name__)
    return ToolError(f"{name} failed ({type(exc).__name__}).", {"reason": "internal"})


def handle_status(services: Services) -> object:
    try:
        return BundesStore(services).status()
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("bundes_status", exc)


def handle_holidays(services: Services, args: HolidaysParams) -> object:
    try:
        return BundesStore(services).holidays(args.year, args.state)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("bundes_holidays", exc)


def handle_autobahn(services: Services, args: AutobahnParams) -> object:
    try:
        return BundesStore(services).autobahn(args.road, args.service, args.limit)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("bundes_autobahn", exc)


def handle_warnings(services: Services, args: WarningsParams) -> object:
    try:
        return BundesStore(services).warnings(args.state, args.limit)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("bundes_warnings", exc)
