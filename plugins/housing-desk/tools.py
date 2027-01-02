"""Parameter models and tool handlers for the housing-desk plugin."""

from __future__ import annotations

import logging

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import HousingError, HousingStore

logger = logging.getLogger(__name__)


class FmrParams(ToolParams):
    state: str = Field(
        ...,
        description="Two-letter HUD state/territory code such as CA, NY, DC or PR.",
    )
    year: int | None = Field(
        default=None,
        description="Optional HUD data year (four digits, e.g. 2026); omit for HUD's latest.",
    )


class IncomeLimitsParams(ToolParams):
    state: str = Field(
        ...,
        description="Two-letter HUD state/territory code such as CA, NY, DC or PR.",
    )
    year: int | None = Field(
        default=None,
        description="Optional HUD data year (four digits, e.g. 2026); omit for HUD's latest.",
    )


class SearchParams(ToolParams):
    state: str | None = Field(
        default=None,
        description=(
            "Two-letter state/territory code to search FMR areas in. Omit to list HUD's "
            "state/territory codes without making a network request."
        ),
    )
    query: str | None = Field(
        default=None,
        description=(
            "Optional case-insensitive words to match against area name/county/town/metro/code. "
            "Every word must appear."
        ),
    )
    year: int | None = Field(
        default=None,
        description="Optional HUD data year to use when state is provided.",
    )
    limit: int | None = Field(
        default=None,
        description="Maximum rows to return (1-200; default 100).",
    )


def _fail(exc: HousingError) -> ToolError:
    details = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = int(exc.status)
    return ToolError(str(exc), details)


def _internal(name: str, exc: BaseException) -> ToolError:
    logger.error("%s failed (%s)", name, type(exc).__name__)
    return ToolError(f"{name} failed ({type(exc).__name__}).", {"reason": "internal"})


def handle_status(services: Services) -> object:
    try:
        return HousingStore(services).status()
    except HousingError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("housing_status", exc)


def handle_fmr(services: Services, args: FmrParams) -> object:
    try:
        return HousingStore(services).fmr(state=args.state, year=args.year)
    except HousingError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("housing_fmr", exc)


def handle_income_limits(services: Services, args: IncomeLimitsParams) -> object:
    try:
        return HousingStore(services).income_limits(state=args.state, year=args.year)
    except HousingError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("housing_income_limits", exc)


def handle_search(services: Services, args: SearchParams) -> object:
    try:
        return HousingStore(services).search(
            state=args.state, query=args.query, year=args.year, limit=args.limit
        )
    except HousingError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("housing_search", exc)
