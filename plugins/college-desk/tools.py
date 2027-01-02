"""Parameter models and handlers for the college-desk plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_LIMIT,
    DEFAULT_PAGE,
    MAX_LIMIT,
    MAX_PAGE,
    MAX_QUERY_CHARS,
    MAX_SCHOOL_ID,
    MIN_SCHOOL_ID,
    CollegeError,
    CollegeStore,
)

Ownership = Literal["public", "private_nonprofit", "private_forprofit"]


class SearchParams(ToolParams):
    query: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_QUERY_CHARS,
        description=(
            "Optional school name search text (1-200 characters), e.g. 'Harvard' or "
            "'Community College'. Sent as school.name. Provide at least one of query, state "
            "or ownership."
        ),
    )
    state: str | None = Field(
        default=None,
        max_length=10,
        description="Optional 2-letter USPS state/territory code, e.g. 'MA' or 'CA'.",
    )
    ownership: Ownership | None = Field(
        default=None,
        description=(
            "Optional ownership type: public, private_nonprofit or private_forprofit "
            "(sent as school.ownership 1, 2 or 3)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum schools to return (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )
    page: int = Field(
        default=DEFAULT_PAGE,
        ge=0,
        le=MAX_PAGE,
        description=(
            f"Zero-indexed result page (0-{MAX_PAGE}, default {DEFAULT_PAGE}); the API's "
            "metadata.page is 0 for the first page."
        ),
    )


class DetailParams(ToolParams):
    id: int = Field(
        ...,
        ge=MIN_SCHOOL_ID,
        le=MAX_SCHOOL_ID,
        description=(
            "College Scorecard numeric school id, e.g. 166027 for Harvard University. "
            "Use college_search to find ids."
        ),
    )


def _store(services: Services) -> CollegeStore:
    return CollegeStore(services)


def _error(exc: CollegeError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except CollegeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"college status failed ({type(exc).__name__}).", {"reason": "error"}
        )


def search(services: Services, args: SearchParams) -> object:
    try:
        return _store(services).search(
            args.query,
            state=args.state,
            ownership=args.ownership,
            limit=args.limit,
            page=args.page,
        )
    except CollegeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"college search failed ({type(exc).__name__}).", {"reason": "error"}
        )


def detail(services: Services, args: DetailParams) -> object:
    try:
        return _store(services).detail(args.id)
    except CollegeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"college detail failed ({type(exc).__name__}).", {"reason": "error"}
        )
