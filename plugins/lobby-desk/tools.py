"""Parameter models and handlers for the lobby-desk plugin."""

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
    MIN_YEAR,
    LobbyDeskError,
    detail as _detail,
    registrants as _registrants,
    search as _search,
    status as _status,
)


class SearchParams(ToolParams):
    query: str | None = Field(
        default=None,
        description=(
            "Optional name text to search (client, registrant or lobbyist "
            "name depending on `match`; up to "
            f"{MAX_QUERY_CHARS} characters), e.g. 'Google' or 'Roberti'."
        ),
    )
    match: str = Field(
        default="any",
        description=(
            "Which name field `query` matches: 'any' (default; runs and merges "
            "client_name, registrant_name and lobbyist_name searches), "
            "'client', 'registrant' or 'lobbyist'."
        ),
    )
    year: int | None = Field(
        default=None,
        description=(
            f"Optional filing year, {MIN_YEAR} through the current year "
            "(e.g. 2025)."
        ),
    )
    filing_type: str | None = Field(
        default=None,
        description=(
            "Optional LDA filing type code: RR (registration), RA (registration "
            "amendment), Q1-Q4 (quarterly reports), 1A-4A (amendments), MM/YY "
            "(mid-year/year-end), or *Y/*T variants; see lobby_status for all "
            "codes."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        description=(
            f"Maximum filings to return from the page (1-{MAX_LIMIT}, default "
            f"{DEFAULT_LIMIT}); the API caps page_size at {MAX_LIMIT}."
        ),
    )
    page: int = Field(
        default=DEFAULT_PAGE,
        description=(
            f"One-based page number (1-{MAX_PAGE}, default 1). Page > 1 "
            "requires at least one filter (query, year or filing_type)."
        ),
    )


class DetailParams(ToolParams):
    id: str = Field(
        description=(
            "Filing UUID as returned by lobby_search in `id` (e.g. "
            "'4f33e46d-4018-4899-8926-c03bb9977ae2')."
        ),
    )


class RegistrantsParams(ToolParams):
    query: str | None = Field(
        default=None,
        description=(
            "Optional registrant (lobbying firm) name filter, e.g. 'Google' or "
            f"'Covenant Government Affairs' (up to {MAX_QUERY_CHARS} characters)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        description=(
            f"Maximum registrants to return from the page (1-{MAX_LIMIT}, "
            f"default {DEFAULT_LIMIT})."
        ),
    )
    page: int = Field(
        default=DEFAULT_PAGE,
        description=f"One-based page number (1-{MAX_PAGE}, default 1).",
    )


def _error(exc: LobbyDeskError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    if exc.retry_after is not None:
        details["retry_after"] = exc.retry_after
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Lobby desk {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except LobbyDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_search(services: Services, args: SearchParams) -> Any:
    try:
        return _search(
            services,
            query=args.query,
            match=args.match,
            year=args.year,
            filing_type=args.filing_type,
            limit=args.limit,
            page=args.page,
        )
    except LobbyDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)


def handle_detail(services: Services, args: DetailParams) -> Any:
    try:
        return _detail(services, id=args.id)
    except LobbyDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("detail", exc)


def handle_registrants(services: Services, args: RegistrantsParams) -> Any:
    try:
        return _registrants(
            services,
            query=args.query,
            limit=args.limit,
            page=args.page,
        )
    except LobbyDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("registrants", exc)
