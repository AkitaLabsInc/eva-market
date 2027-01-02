"""Parameter models and handlers for the trial-scout plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import DEFAULT_STATUS, MAX_LIMIT, TrialError, TrialStore


class TrialSearchParams(ToolParams):
    condition: str | None = Field(
        default=None,
        description=(
            "Condition or disease to search (sent as query.cond), e.g. "
            "'type 2 diabetes' or 'melanoma'. Provide this or term (or both)."
        ),
    )
    location: str | None = Field(
        default=None,
        description=(
            "Optional location filter (sent as query.locn), e.g. 'Toronto', "
            "'Ontario, Canada' or 'Boston, MA'."
        ),
    )
    status: str = Field(
        default=DEFAULT_STATUS,
        description=(
            "Overall status filter: RECRUITING (default), NOT_YET_RECRUITING, "
            "ACTIVE_NOT_RECRUITING, COMPLETED, ENROLLING_BY_INVITATION, TERMINATED, "
            "SUSPENDED, WITHDRAWN, UNKNOWN, AVAILABLE, a comma-separated list of "
            "those, or ALL to omit the status filter."
        ),
    )
    term: str | None = Field(
        default=None,
        description=(
            "Optional free-text search term across study fields (sent as "
            "query.term), e.g. 'CAR-T' or 'immunotherapy'. Provide this or condition."
        ),
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=MAX_LIMIT,
        description=(
            f"Maximum studies to return (1-{MAX_LIMIT}). Omit to use the plugin's "
            "default_search_limit setting (default 10)."
        ),
    )


class TrialDetailParams(ToolParams):
    nct_id: str = Field(
        ...,
        description=(
            "ClinicalTrials.gov study id in the exact form NCT######## "
            "(NCT followed by 8 digits), e.g. NCT07754461."
        ),
    )


def _error(exc: TrialError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return TrialStore(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Trial Scout status failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def search(services: Services, args: TrialSearchParams) -> object:
    try:
        return TrialStore(services).search(
            args.condition,
            location=args.location,
            term=args.term,
            status=args.status,
            limit=args.limit,
        )
    except TrialError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Trial Scout search failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def detail(services: Services, args: TrialDetailParams) -> object:
    try:
        return TrialStore(services).detail(args.nct_id)
    except TrialError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Trial Scout detail lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )
