"""Parameter models and handlers for the spending-desk plugin."""

from __future__ import annotations

from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_AGENCY_LIMIT,
    DEFAULT_LIMIT,
    MAX_AGENCY_LIMIT,
    MAX_LIMIT,
    SpendingError,
    by_agency as _by_agency,
    detail as _detail,
    search as _search,
    status as _status,
)

AwardType = Literal["contracts", "grants", "both"]


class SearchParams(ToolParams):
    query: str | None = Field(
        default=None,
        description=(
            "Optional keywords matched across federal award records "
            "(1-200 characters), e.g. 'lockheed missile'."
        ),
    )
    recipient: str | None = Field(
        default=None,
        description=(
            "Optional recipient name search text (1-200 characters), "
            "e.g. 'Humana' or 'Lockheed Martin'."
        ),
    )
    agency: str | None = Field(
        default=None,
        description=(
            "Optional toptier awarding agency name as USAspending shows it, "
            "e.g. 'Department of Defense' (partial names may return zero rows)."
        ),
    )
    award_type: AwardType = Field(
        default="contracts",
        description=(
            "Award type group: contracts (codes A,B,C,D), grants "
            "(02,03,04,05) or both (two requests merged; default contracts)."
        ),
    )
    state: str | None = Field(
        default=None,
        description=(
            "Optional 2-letter USPS place-of-performance state code "
            "(e.g. 'NY'); filters place_of_performance_locations."
        ),
    )
    start_date: str | None = Field(
        default=None,
        description=(
            "Optional start date YYYY-MM-DD (earliest 2007-10-01). Defaults to "
            "90 days before end_date."
        ),
    )
    end_date: str | None = Field(
        default=None,
        description=(
            "Optional end date YYYY-MM-DD. Defaults to today (UTC)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        description=(
            f"Maximum awards to return (1-{MAX_LIMIT}, default {DEFAULT_LIMIT})."
        ),
    )


class ByAgencyParams(ToolParams):
    award_type: AwardType = Field(
        default="contracts",
        description=(
            "Award type group: contracts (codes A,B,C,D), grants "
            "(02,03,04,05) or both (two requests summed per agency; default "
            "contracts)."
        ),
    )
    start_date: str | None = Field(
        default=None,
        description=(
            "Optional start date YYYY-MM-DD (earliest 2007-10-01). Defaults to "
            "90 days before end_date."
        ),
    )
    end_date: str | None = Field(
        default=None,
        description="Optional end date YYYY-MM-DD. Defaults to today (UTC).",
    )
    limit: int = Field(
        default=DEFAULT_AGENCY_LIMIT,
        description=(
            f"Maximum agencies to return (1-{MAX_AGENCY_LIMIT}, "
            f"default {DEFAULT_AGENCY_LIMIT})."
        ),
    )


class DetailParams(ToolParams):
    award_id: str = Field(
        description=(
            "USAspending Award ID (e.g. 'HT940216C0001', 'NY-2024-057') or the "
            "generated detail_id from spending_search (e.g. "
            "'CONT_AWD_HT940216C0001_9700_-NONE-_-NONE-')."
        ),
    )


def _error(exc: SpendingError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Spending desk {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except SpendingError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_search(services: Services, args: SearchParams) -> Any:
    try:
        return _search(
            services,
            query=args.query,
            recipient=args.recipient,
            agency=args.agency,
            award_type=args.award_type,
            state=args.state,
            start_date=args.start_date,
            end_date=args.end_date,
            limit=args.limit,
        )
    except SpendingError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)


def handle_by_agency(services: Services, args: ByAgencyParams) -> Any:
    try:
        return _by_agency(
            services,
            award_type=args.award_type,
            start_date=args.start_date,
            end_date=args.end_date,
            limit=args.limit,
        )
    except SpendingError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("by-agency", exc)


def handle_detail(services: Services, args: DetailParams) -> Any:
    try:
        return _detail(services, args.award_id)
    except SpendingError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("detail", exc)
