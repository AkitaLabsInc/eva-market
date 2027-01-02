"""Parameter models and handlers for the court-desk plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_COURTS_LIMIT,
    DEFAULT_LIMIT,
    DEFAULT_PAGE,
    MAX_COURTS_LIMIT,
    MAX_COURTS_QUERY_CHARS,
    MAX_LIMIT,
    MAX_PAGE,
    MAX_QUERY_CHARS,
    TEXT_EXCERPT_CHARS,
    CourtDeskError,
    courts as _courts,
    detail as _detail,
    search as _search,
    status as _status,
)


class SearchParams(ToolParams):
    query: str = Field(
        description=(
            "Search text for U.S. court records (keywords, phrases, or "
            "CourtListener query operators such as caseName:miranda; "
            f"1-{MAX_QUERY_CHARS} characters)."
        ),
    )
    type: str = Field(
        default="opinions",
        description=(
            "What to search: 'opinions' (case law, default; API type=o) or "
            "'dockets' (PACER/RECAP dockets plus Supreme Court, API type=r)."
        ),
    )
    court: str | None = Field(
        default=None,
        description=(
            "Optional CourtListener court id to filter by (e.g. 'scotus', "
            "'ca9', 'nysd'); a parent court id includes its child courts. "
            "Find ids with court_courts."
        ),
    )
    filed_after: str | None = Field(
        default=None,
        description=(
            "Optional earliest filing date in YYYY-MM-DD format (inclusive), "
            "e.g. '2024-01-31'."
        ),
    )
    filed_before: str | None = Field(
        default=None,
        description=(
            "Optional latest filing date in YYYY-MM-DD format (inclusive), "
            "e.g. '2024-12-31'."
        ),
    )
    order_by: str | None = Field(
        default=None,
        description=(
            "Result ordering: 'newest' (dateFiled desc, default), 'oldest' "
            "(dateFiled asc) or 'relevance' (score desc)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        description=(
            f"Maximum results to return from the first page (1-{MAX_LIMIT}, "
            f"default {DEFAULT_LIMIT})."
        ),
    )


class DetailParams(ToolParams):
    id: int = Field(
        description=(
            "CourtListener numeric id: an opinion-cluster id when kind='opinion' "
            "(the id returned by court_search for type=opinions) or a docket id "
            "when kind='docket' (the id returned by court_search for type=dockets)."
        ),
    )
    kind: str = Field(
        default="opinion",
        description=(
            "'opinion' (default; id is an opinion-cluster id, returning case "
            "metadata plus a text excerpt) or 'docket' (id is a docket id, "
            "returning docket metadata and linked cluster_ids)."
        ),
    )


class CourtsParams(ToolParams):
    query: str | None = Field(
        default=None,
        description=(
            "Optional court name prefix to search (matched against short_name "
            "and full_name, e.g. 'Supreme' or 'California Court of Appeals'); "
            f"up to {MAX_COURTS_QUERY_CHARS} characters."
        ),
    )
    jurisdiction: str | None = Field(
        default=None,
        description=(
            "Optional jurisdiction code: F, FD, FB, FBP, FS (federal); S, SA, "
            "ST, SS, SAG (state); TRS, TRA, TRT, TRX (tribal); TS, TA, TT, TSP "
            "(territory); MA, MT (military); C (committee); I (international); "
            "T (testing)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_COURTS_LIMIT,
        description=(
            f"Maximum courts to return from the page (1-{MAX_COURTS_LIMIT}, "
            f"default {DEFAULT_COURTS_LIMIT}); the API serves 20 courts per page."
        ),
    )
    page: int = Field(
        default=DEFAULT_PAGE,
        description=(
            f"One-based page number (1-{MAX_PAGE}, default 1); each page holds "
            "up to 20 courts."
        ),
    )


def _error(exc: CourtDeskError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    if exc.retry_after is not None:
        details["retry_after"] = exc.retry_after
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Court desk {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except CourtDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_search(services: Services, args: SearchParams) -> Any:
    try:
        return _search(
            services,
            query=args.query,
            type=args.type,
            court=args.court,
            filed_after=args.filed_after,
            filed_before=args.filed_before,
            order_by=args.order_by,
            limit=args.limit,
        )
    except CourtDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)


def handle_detail(services: Services, args: DetailParams) -> Any:
    try:
        return _detail(services, id=args.id, kind=args.kind)
    except CourtDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("detail", exc)


def handle_courts(services: Services, args: CourtsParams) -> Any:
    try:
        return _courts(
            services,
            query=args.query,
            jurisdiction=args.jurisdiction,
            limit=args.limit,
            page=args.page,
        )
    except CourtDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("courts", exc)
