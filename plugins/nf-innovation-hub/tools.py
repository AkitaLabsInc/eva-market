"""Parameter models and handlers for the nf-innovation-hub plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_EVENT_LIMIT,
    DEFAULT_NEWS_LIMIT,
    DEFAULT_SEARCH_LIMIT,
    MAX_EVENT_LIMIT,
    MAX_NEWS_LIMIT,
    MAX_QUERY_LENGTH,
    MAX_SEARCH_LIMIT,
    RankinError,
    RankinStore,
)


class EventsParams(ToolParams):
    upcoming_only: bool = Field(
        default=True,
        description="When true (default), exclude events whose parseable start is before now. Events with unparseable dates are kept.",
    )
    limit: int = Field(
        default=DEFAULT_EVENT_LIMIT,
        ge=1,
        le=MAX_EVENT_LIMIT,
        description=f"Maximum events to return (1-{MAX_EVENT_LIMIT}, default {DEFAULT_EVENT_LIMIT}).",
    )


class NewsParams(ToolParams):
    limit: int = Field(
        default=DEFAULT_NEWS_LIMIT,
        ge=1,
        le=MAX_NEWS_LIMIT,
        description=f"Maximum media-article posts to return (1-{MAX_NEWS_LIMIT}, default {DEFAULT_NEWS_LIMIT}).",
    )


class SearchParams(ToolParams):
    query: str = Field(
        ...,
        min_length=1,
        max_length=MAX_QUERY_LENGTH,
        description="Site search terms for the Hub's wp-json search endpoint.",
    )
    limit: int = Field(
        default=DEFAULT_SEARCH_LIMIT,
        ge=1,
        le=MAX_SEARCH_LIMIT,
        description=f"Maximum results to return (1-{MAX_SEARCH_LIMIT}, default {DEFAULT_SEARCH_LIMIT}).",
    )


def _store(services: Services) -> RankinStore:
    return RankinStore(services)


def _error(exc: RankinError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except RankinError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Rankin Hub status failed ({type(exc).__name__}).", {"reason": "error"})


def events(services: Services, args: EventsParams) -> object:
    try:
        return _store(services).events(upcoming_only=args.upcoming_only, limit=args.limit)
    except RankinError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Rankin Hub events failed ({type(exc).__name__}).", {"reason": "error"})


def programs(services: Services) -> object:
    try:
        return _store(services).programs()
    except RankinError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Rankin Hub programs failed ({type(exc).__name__}).", {"reason": "error"})


def contact(services: Services) -> object:
    try:
        return _store(services).contact()
    except RankinError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Rankin Hub contact failed ({type(exc).__name__}).", {"reason": "error"})


def tour(services: Services) -> object:
    try:
        return _store(services).tour()
    except RankinError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Rankin Hub tour failed ({type(exc).__name__}).", {"reason": "error"})


def news(services: Services, args: NewsParams) -> object:
    try:
        return _store(services).news(limit=args.limit)
    except RankinError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Rankin Hub news failed ({type(exc).__name__}).", {"reason": "error"})


def updates(services: Services) -> object:
    try:
        return _store(services).updates()
    except RankinError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Rankin Hub updates failed ({type(exc).__name__}).", {"reason": "error"})


def search(services: Services, args: SearchParams) -> object:
    try:
        return _store(services).search(args.query, limit=args.limit)
    except RankinError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Rankin Hub search failed ({type(exc).__name__}).", {"reason": "error"})


# Friendly aliases matching the tool names.
hub_status = status
hub_events = events
hub_programs = programs
hub_contact = contact
hub_tour = tour
hub_news = news
hub_updates = updates
hub_search = search
