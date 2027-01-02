"""Parameter models and handlers for the drought-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import DroughtError, DroughtStore


class StateParams(ToolParams):
    state: str = Field(
        min_length=1,
        max_length=40,
        description=(
            "US state: 2-letter code (CA), full name (California) or 2-digit FIPS (06). "
            "USDM covers the 50 states, DC and Puerto Rico."
        ),
    )


class HistoryParams(ToolParams):
    state: str = Field(
        min_length=1,
        max_length=40,
        description="US state: 2-letter code (CA), full name (California) or 2-digit FIPS (06).",
    )
    weeks: int = Field(
        default=12,
        ge=1,
        le=52,
        description="Number of weekly USDM maps to return, oldest to newest (1-52, default 12).",
    )


class CountyParams(ToolParams):
    county_fips: str | None = Field(
        default=None,
        max_length=10,
        description=(
            "5-digit county FIPS code, e.g. 06037 for Los Angeles County. Provide either "
            "county_fips or state."
        ),
    )
    state: str | None = Field(
        default=None,
        max_length=40,
        description=(
            "US state (2-letter code, name or 2-digit FIPS) to list all counties for that "
            "state on the latest USDM map. Provide either county_fips or state."
        ),
    )
    county: str | None = Field(
        default=None,
        max_length=80,
        description=(
            "Optional county name substring filter (case-insensitive), only when listing a "
            "state's counties (e.g. 'Los Angeles')."
        ),
    )
    limit: int = Field(
        default=15,
        ge=1,
        le=25,
        description="Maximum counties to return when listing a state (1-25, default 15).",
    )


def _error(exc: DroughtError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> DroughtStore:
    return DroughtStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except DroughtError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Drought status failed ({type(exc).__name__}).", {"reason": "error"})


def state(services: Services, args: StateParams) -> object:
    try:
        return _store(services).state(state=args.state)
    except DroughtError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Drought state lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )


def history(services: Services, args: HistoryParams) -> object:
    try:
        return _store(services).history(state=args.state, weeks=args.weeks)
    except DroughtError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Drought history lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )


def county(services: Services, args: CountyParams) -> object:
    try:
        return _store(services).county(
            county_fips=args.county_fips,
            state=args.state,
            county=args.county,
            limit=args.limit,
        )
    except DroughtError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Drought county lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )
