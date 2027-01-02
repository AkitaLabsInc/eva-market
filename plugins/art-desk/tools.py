"""Parameter models and handlers for the art-desk plugin."""

from __future__ import annotations

from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    MET_DETAIL_FETCH_CAP,
    ArtError,
    detail as _detail,
    search as _search,
    status as _status,
)

ArtSource = Literal["met", "aic", "cleveland"]
ArtSearchSource = Literal["met", "aic", "cleveland", "all"]


class SearchParams(ToolParams):
    query: str = Field(
        description=(
            "Search text, e.g. 'Claude Monet', 'Japanese armor' or "
            "'impressionist landscape' (1-200 characters)."
        ),
    )
    source: ArtSearchSource = Field(
        default="all",
        description="Museum source: met, aic, cleveland or all (default all).",
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        description=(
            f"Maximum results to return (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}). "
            f"For met, details are fetched for at most {MET_DETAIL_FETCH_CAP} "
            "hits per call because the search API returns IDs only."
        ),
    )


class DetailParams(ToolParams):
    source: ArtSource = Field(
        description="Museum source: met, aic or cleveland."
    )
    id: str = Field(
        description=(
            "Numeric artwork id from art_search (Met objectID, AIC id or "
            "Cleveland id)."
        ),
    )


def _error(exc: ArtError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {
        "reason": exc.reason
    }
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Art desk {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except ArtError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_search(services: Services, args: SearchParams) -> Any:
    try:
        return _search(services, args.query, args.source, args.limit)
    except ArtError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)


def handle_detail(services: Services, args: DetailParams) -> Any:
    try:
        return _detail(services, args.source, args.id)
    except ArtError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("detail", exc)
