"""Parameter models and handlers for the toxic-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import ToxicError, ToxicStore


class FacilitiesParams(ToolParams):
    state: str = Field(
        min_length=2,
        max_length=2,
        description="2-letter USPS state/territory code (e.g. CA, NJ, PR).",
    )
    query: str | None = Field(
        default=None,
        max_length=80,
        description=(
            "Optional TRI facility name substring, case-insensitive (e.g. 'metal finishing')."
        ),
    )
    limit: int = Field(
        default=15,
        ge=1,
        le=25,
        description="Maximum facilities to return (1-25, default 15).",
    )


class ReleasesParams(ToolParams):
    state: str = Field(
        min_length=2,
        max_length=2,
        description="2-letter USPS state/territory code (e.g. CA, NJ, PR).",
    )
    chemical: str | None = Field(
        default=None,
        max_length=80,
        description=(
            "Optional TRI chemical name substring, case-insensitive (e.g. 'toluene', "
            "'nitric acid')."
        ),
    )
    year: int | None = Field(
        default=None,
        ge=1987,
        le=2100,
        description=(
            "TRI reporting year (1987 up to the current year; default 2025, the latest "
            "year verified in Envirofacts on 2027-01-02)."
        ),
    )
    limit: int = Field(
        default=15,
        ge=1,
        le=25,
        description="Maximum release records to return (1-25, default 15).",
    )


class SuperfundParams(ToolParams):
    state: str = Field(
        min_length=2,
        max_length=2,
        description="2-letter USPS state/territory code (e.g. CA, NJ, PR).",
    )
    query: str | None = Field(
        default=None,
        max_length=80,
        description=(
            "Optional SEMS site name substring, case-insensitive (e.g. 'landfill')."
        ),
    )
    limit: int = Field(
        default=15,
        ge=1,
        le=25,
        description="Maximum SEMS sites to return (1-25, default 15).",
    )


def _error(exc: ToxicError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> ToxicStore:
    return ToxicStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except ToxicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Toxic status failed ({type(exc).__name__}).", {"reason": "error"})


def facilities(services: Services, args: FacilitiesParams) -> object:
    try:
        return _store(services).facilities(
            state=args.state, query=args.query, limit=args.limit
        )
    except ToxicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Toxic facilities lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )


def releases(services: Services, args: ReleasesParams) -> object:
    try:
        return _store(services).releases(
            state=args.state,
            chemical=args.chemical,
            year=args.year,
            limit=args.limit,
        )
    except ToxicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Toxic release lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )


def superfund(services: Services, args: SuperfundParams) -> object:
    try:
        return _store(services).superfund(
            state=args.state, query=args.query, limit=args.limit
        )
    except ToxicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Toxic Superfund lookup failed ({type(exc).__name__}).", {"reason": "error"}
        )
