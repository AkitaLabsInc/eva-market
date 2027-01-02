"""Parameter models and handlers for the tv-guide plugin."""
from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_SCHEDULE_LIMIT,
    DEFAULT_SEARCH_LIMIT,
    MAX_SCHEDULE_LIMIT,
    MAX_SEARCH_LIMIT,
    TvGuideError,
    TvGuideStore,
)


class TvScheduleParams(ToolParams):
    country: str = Field(
        default="US",
        description=(
            "ISO 3166-1 alpha-2 country code for the schedule (default US; use GB for "
            "the United Kingdom)."
        ),
    )
    date: str | None = Field(
        default=None,
        description="Optional schedule date YYYY-MM-DD (default today UTC).",
    )
    genre: str | None = Field(
        default=None,
        description="Optional case-insensitive genre filter (e.g. Drama, Comedy).",
    )
    limit: int = Field(
        default=DEFAULT_SCHEDULE_LIMIT,
        description=(
            f"Maximum schedule items to return (1-{MAX_SCHEDULE_LIMIT}, "
            f"default {DEFAULT_SCHEDULE_LIMIT})."
        ),
    )


class TvSearchParams(ToolParams):
    query: str = Field(description="Show name or partial name to search for.")
    limit: int = Field(
        default=DEFAULT_SEARCH_LIMIT,
        description=(
            f"Maximum shows to return (1-{MAX_SEARCH_LIMIT}, "
            f"default {DEFAULT_SEARCH_LIMIT})."
        ),
    )


class TvShowParams(ToolParams):
    show_id: int = Field(description="Positive TVmaze show id (find it with tv_search).")


# Convenience aliases without the plugin prefix.
ScheduleParams = TvScheduleParams
SearchParams = TvSearchParams
ShowParams = TvShowParams


def _error(exc: TvGuideError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"TV Guide {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def _store(services: Services) -> TvGuideStore:
    return TvGuideStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except TvGuideError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def schedule(services: Services, args: TvScheduleParams) -> object:
    try:
        return _store(services).schedule(
            country=args.country,
            date=args.date,
            genre=args.genre,
            limit=args.limit,
        )
    except TvGuideError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("schedule", exc)


def search(services: Services, args: TvSearchParams) -> object:
    try:
        return _store(services).search(query=args.query, limit=args.limit)
    except TvGuideError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)


def show(services: Services, args: TvShowParams) -> object:
    try:
        return _store(services).show(show_id=args.show_id)
    except TvGuideError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("show", exc)


# Aliases matching the handle_* naming used by some Eva plugins.
handle_status = status
handle_schedule = schedule
handle_search = search
handle_show = show
