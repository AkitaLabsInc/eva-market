"""Parameter models and handlers for the entity-desk plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_RELATIONSHIP_LIMIT,
    DEFAULT_SEARCH_LIMIT,
    EntityError,
    detail as _detail,
    relationships as _relationships,
    search as _search,
    status as _status,
)


class SearchParams(ToolParams):
    query: str = Field(
        description=(
            "Legal entity name (or part of it) to search, e.g. 'Apple Inc.' or "
            "'Bloomberg Finance'."
        ),
    )
    country: str | None = Field(
        default=None,
        description=(
            "Optional ISO 3166-1 alpha-2 country filter on the legal address, "
            "e.g. 'US' or 'CA'."
        ),
    )
    page: int = Field(
        default=1,
        description="1-based result page (1-10000, default 1).",
    )
    limit: int = Field(
        default=DEFAULT_SEARCH_LIMIT,
        description="Maximum results to return (1-25, default 10).",
    )


class DetailParams(ToolParams):
    lei: str = Field(
        description=(
            "20-character Legal Entity Identifier (ISO 17442), e.g. "
            "'HWUPKR0MPOU8FGXBT394'."
        ),
    )


class RelationshipsParams(ToolParams):
    lei: str = Field(
        description=(
            "20-character Legal Entity Identifier (ISO 17442), e.g. "
            "'5493001KJTIIGC8Y1R12'."
        ),
    )
    limit: int = Field(
        default=DEFAULT_RELATIONSHIP_LIMIT,
        description="Maximum direct children to return (1-25, default 25).",
    )


def _error(exc: EntityError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"GLEIF {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except EntityError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_search(services: Services, args: SearchParams) -> Any:
    try:
        return _search(
            services,
            args.query,
            country=args.country,
            page=args.page,
            limit=args.limit,
        )
    except EntityError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)


def handle_detail(services: Services, args: DetailParams) -> Any:
    try:
        return _detail(services, args.lei)
    except EntityError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("detail", exc)


def handle_relationships(services: Services, args: RelationshipsParams) -> Any:
    try:
        return _relationships(services, args.lei, limit=args.limit)
    except EntityError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("relationships", exc)
