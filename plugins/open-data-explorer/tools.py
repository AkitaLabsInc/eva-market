"""Parameter models and handlers for the open-data-explorer plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    OpenDataError,
    dataset as _dataset,
    search as _search,
    status as _status,
)


class SearchParams(ToolParams):
    query: str = Field(description="Keywords describing the dataset to find (max 200 characters).")
    portal: str | None = Field(
        default=None,
        description=(
            "Optional configured portal id (for example 'open-canada', 'ontario', "
            "'toronto', 'data-europa'), base URL, or configured host. Omit to search every "
            "configured portal."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        description=f"Maximum results overall ({1}-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )


class DatasetParams(ToolParams):
    portal: str = Field(
        description="Configured CKAN portal id, base URL, or configured host (allowlisted only)."
    )
    id: str = Field(
        description="CKAN dataset id or name (from odx_search results on a CKAN portal)."
    )


def _error(exc: OpenDataError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Open data {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except OpenDataError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_search(services: Services, args: SearchParams) -> Any:
    try:
        return _search(services, args.query, args.portal, args.limit)
    except OpenDataError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)


def handle_dataset(services: Services, args: DatasetParams) -> Any:
    try:
        return _dataset(services, args.portal, args.id)
    except OpenDataError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("dataset", exc)
