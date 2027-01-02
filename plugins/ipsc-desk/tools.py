"""Parameter models and handlers for the ipsc-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_CALENDAR_LIMIT,
    DEFAULT_NEWS_LIMIT,
    DEFAULT_PAGE_LIMIT,
    DEFAULT_RESULTS_LIMIT,
    MAX_CALENDAR_LIMIT,
    MAX_NEWS_LIMIT,
    MAX_PAGE_LIMIT,
    MAX_QUERY_LENGTH,
    MAX_RESULTS_LIMIT,
    IpscDeskError,
    IpscDeskStore,
)


class IpscNewsParams(ToolParams):
    limit: int = Field(
        default=DEFAULT_NEWS_LIMIT,
        ge=1,
        le=MAX_NEWS_LIMIT,
        description=(
            f"Maximum news posts to return (1-{MAX_NEWS_LIMIT}, default {DEFAULT_NEWS_LIMIT})."
        ),
    )


class IpscPageParams(ToolParams):
    query: str = Field(
        min_length=1,
        max_length=MAX_QUERY_LENGTH,
        description=(
            "Search text for official ipsc.org WordPress pages (e.g. 'rulebook', "
            "'rules', 'divisions', 'anti-doping')."
        ),
    )
    limit: int = Field(
        default=DEFAULT_PAGE_LIMIT,
        ge=1,
        le=MAX_PAGE_LIMIT,
        description=(
            f"Maximum pages to return (1-{MAX_PAGE_LIMIT}, default {DEFAULT_PAGE_LIMIT})."
        ),
    )


class IpscResultsParams(ToolParams):
    year: int | None = Field(
        default=None,
        description=(
            "Optional results year (2003 onward). Omit for the current year; when the "
            "current year has no results yet, the most recent previous year is shown "
            "with a note."
        ),
    )
    limit: int = Field(
        default=DEFAULT_RESULTS_LIMIT,
        ge=1,
        le=MAX_RESULTS_LIMIT,
        description=(
            f"Maximum result links to return (1-{MAX_RESULTS_LIMIT}, default {DEFAULT_RESULTS_LIMIT})."
        ),
    )


class IpscCalendarParams(ToolParams):
    query: str | None = Field(
        default=None,
        max_length=MAX_QUERY_LENGTH,
        description="Optional search text (match name, city, venue) on ipsc-calendar.com.",
    )
    country: str | None = Field(
        default=None,
        max_length=16,
        description=(
            "Optional ISO 3166-1 alpha-2 country code such as 'CA' or 'US' (or 'all'); "
            "omit for all countries."
        ),
    )
    limit: int = Field(
        default=DEFAULT_CALENDAR_LIMIT,
        ge=1,
        le=MAX_CALENDAR_LIMIT,
        description=(
            f"Maximum calendar matches to return (1-{MAX_CALENDAR_LIMIT}, default {DEFAULT_CALENDAR_LIMIT})."
        ),
    )


# Short aliases matching the plugin's tool names.
NewsParams = IpscNewsParams
PageParams = IpscPageParams
ResultsParams = IpscResultsParams
CalendarParams = IpscCalendarParams


def _error(exc: IpscDeskError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"IPSC Desk {what} failed ({type(exc).__name__}).",
        {"reason": "error"},
    )


def _store(services: Services) -> IpscDeskStore:
    return IpscDeskStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except IpscDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def news(services: Services, args: IpscNewsParams) -> object:
    try:
        return _store(services).news(limit=args.limit)
    except IpscDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("news", exc)


def page(services: Services, args: IpscPageParams) -> object:
    try:
        return _store(services).page(query=args.query, limit=args.limit)
    except IpscDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("page", exc)


def results(services: Services, args: IpscResultsParams) -> object:
    try:
        return _store(services).results(year=args.year, limit=args.limit)
    except IpscDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("results", exc)


def calendar(services: Services, args: IpscCalendarParams) -> object:
    try:
        return _store(services).calendar(
            query=args.query, country=args.country, limit=args.limit
        )
    except IpscDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("calendar", exc)
