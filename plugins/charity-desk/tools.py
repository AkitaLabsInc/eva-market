"""Parameter models and handlers for the charity-desk plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_LIMIT,
    DEFAULT_PAGE,
    MAX_LIMIT,
    MAX_PAGE,
    MAX_QUERY_CHARS,
    CharityError,
    detail as _detail,
    search as _search,
    status as _status,
)


class SearchParams(ToolParams):
    query: str = Field(
        description=(
            f"Search text for U.S. nonprofits (name, city, keywords; "
            f"1-{MAX_QUERY_CHARS} characters), e.g. 'Pro Publica' or "
            "'food bank Rochester'."
        ),
    )
    state: str | None = Field(
        default=None,
        description=(
            "Optional 2-letter USPS state code (e.g. 'NY'); sent as state[id] "
            "and validated against USPS codes."
        ),
    )
    page: int = Field(
        default=DEFAULT_PAGE,
        description=(
            f"Zero-indexed result page (0-{MAX_PAGE}, default 0). ProPublica "
            "returns 25 rows per page."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        description=(
            f"Maximum organizations to return from the page (1-{MAX_LIMIT}, "
            f"default {DEFAULT_LIMIT})."
        ),
    )


class DetailParams(ToolParams):
    ein: str = Field(
        description=(
            "Employer Identification Number: 9 digits, e.g. '142007220' or "
            "'14-2007220'."
        ),
    )


def _error(exc: CharityError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Charity desk {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except CharityError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_search(services: Services, args: SearchParams) -> Any:
    try:
        return _search(
            services,
            query=args.query,
            state=args.state,
            page=args.page,
            limit=args.limit,
        )
    except CharityError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)


def handle_detail(services: Services, args: DetailParams) -> Any:
    try:
        return _detail(services, args.ein)
    except CharityError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("detail", exc)
