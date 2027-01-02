"""Parameter models and handlers for the wiki-desk plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_SEARCH_LIMIT,
    WikiError,
    on_this_day as _on_this_day,
    random_page as _random_page,
    search as _search,
    status as _status,
    summary as _summary,
)


class SummaryParams(ToolParams):
    title: str = Field(
        description=(
            "Article title or topic to look up, e.g. 'Albert Einstein' or "
            "'quantum computing'."
        ),
    )
    lang: str | None = Field(
        default=None,
        description=(
            "Wikipedia language code (default: the plugin's default_language "
            "setting, usually en; e.g. fr, es, de, pt, nl, ht)."
        ),
    )
    resolve: bool = Field(
        default=True,
        description=(
            "When the exact title is missing, search for it and use the first "
            "result (default true)."
        ),
    )
    include_html: bool = Field(
        default=False,
        description=(
            "Include the API's extract_html alongside the plain extract "
            "(default false)."
        ),
    )


class SearchParams(ToolParams):
    query: str = Field(description="Search query, e.g. 'quantum computing'.")
    lang: str | None = Field(
        default=None,
        description=(
            "Wikipedia language code (default: the plugin's default_language "
            "setting, usually en; e.g. fr, es, de, pt, nl, ht)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_SEARCH_LIMIT,
        description="Maximum results to return (1-20, default 10).",
    )


class TodayParams(ToolParams):
    month: int | None = Field(
        default=None,
        description=(
            "Month 1-12 (omit both month and day for today's date, UTC)."
        ),
    )
    day: int | None = Field(
        default=None,
        description=(
            "Day 1-31 valid for the month (omit both month and day for today's "
            "date, UTC)."
        ),
    )
    lang: str | None = Field(
        default=None,
        description=(
            "Wikipedia language code (default: the plugin's default_language "
            "setting, usually en)."
        ),
    )


class RandomParams(ToolParams):
    lang: str | None = Field(
        default=None,
        description=(
            "Wikipedia language code (default: the plugin's default_language "
            "setting, usually en)."
        ),
    )


def _error(exc: WikiError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Wikipedia {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except WikiError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_summary(services: Services, args: SummaryParams) -> Any:
    try:
        return _summary(
            services,
            args.title,
            lang=args.lang,
            resolve=args.resolve,
            include_html=args.include_html,
        )
    except WikiError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("summary", exc)


def handle_search(services: Services, args: SearchParams) -> Any:
    try:
        return _search(services, args.query, lang=args.lang, limit=args.limit)
    except WikiError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)


def handle_on_this_day(services: Services, args: TodayParams) -> Any:
    try:
        return _on_this_day(services, month=args.month, day=args.day, lang=args.lang)
    except WikiError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("on-this-day", exc)


def handle_random(services: Services, args: RandomParams) -> Any:
    try:
        return _random_page(services, lang=args.lang)
    except WikiError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("random", exc)
