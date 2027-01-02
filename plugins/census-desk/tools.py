"""Parameter models and tool handlers for the census-desk plugin."""

from __future__ import annotations

import logging

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import CensusStore, StoreError

logger = logging.getLogger(__name__)


class StatusParams(ToolParams):
    probe: bool = Field(
        default=False,
        description=(
            "When true, probe the keyless variable-metadata endpoint and (if an API key is "
            "configured) a one-row data query. Default false (local only, no network)."
        ),
    )


class ProfileParams(ToolParams):
    level: str = Field(
        default="state",
        description="Geography level: 'state' (default), 'county' or 'place'.",
    )
    state: str | None = Field(
        default=None,
        description=(
            "Two-letter state abbreviation (e.g. CA) or 2-digit FIPS code (e.g. 06). Optional at "
            "level='state' (omitted = all states); required for county and place."
        ),
    )
    county: str | None = Field(
        default=None,
        description=(
            "County FIPS code (1-3 digits, e.g. 061) when level='county'; omit or 'all' for all "
            "counties in the state."
        ),
    )
    place: str | None = Field(
        default=None,
        description=(
            "Place FIPS code (1-5 digits, e.g. 51000 for New York city) when level='place'; "
            "omit or 'all' for all places in the state."
        ),
    )
    year: int | None = Field(
        default=None,
        description="ACS 5-year vintage year: 2021, 2022, 2023 or 2024 (default 2024).",
    )
    limit: int | None = Field(
        default=None,
        description=(
            "Maximum rows returned (1-100; default 60 when listing all states, 25 otherwise)."
        ),
    )


def _fail(exc: StoreError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _internal(name: str, exc: BaseException) -> ToolError:
    logger.error("%s failed (%s)", name, type(exc).__name__)
    return ToolError(f"{name} failed ({type(exc).__name__}).", {"reason": "internal"})


def handle_status(services: Services, args: StatusParams) -> object:
    try:
        return CensusStore(services).status(probe=bool(args.probe))
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("census_status", exc)


def handle_indicators(services: Services) -> object:
    try:
        return CensusStore(services).indicators()
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("census_indicators", exc)


def handle_profile(services: Services, args: ProfileParams) -> object:
    try:
        return CensusStore(services).profile(
            level=args.level,
            state=args.state,
            county=args.county,
            place=args.place,
            year=args.year,
            limit=args.limit,
        )
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("census_profile", exc)
