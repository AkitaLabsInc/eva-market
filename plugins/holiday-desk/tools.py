"""Parameter models and handlers for the holiday-desk plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_COUNTRIES_LIMIT,
    DEFAULT_NEXT_LIMIT,
    HolidayError,
    countries as _countries,
    list_holidays as _list_holidays,
    long_weekend as _long_weekend,
    next_holidays as _next_holidays,
    status as _status,
)


class CountriesParams(ToolParams):
    query: str | None = Field(
        default=None,
        description=(
            "Optional filter: case-insensitive substring of the country name, or an "
            "exact ISO 3166-1 alpha-2 code (e.g. 'CA')."
        ),
    )
    limit: int = Field(
        default=DEFAULT_COUNTRIES_LIMIT,
        description="Maximum countries to return (1-200, default 200).",
    )


class ListParams(ToolParams):
    country: str = Field(
        description=(
            "ISO 3166-1 alpha-2 country code, e.g. 'CA', 'US', 'DE' (use "
            "holiday_countries for supported codes)."
        ),
    )
    year: int | None = Field(
        default=None,
        description=(
            "Calendar year 2020-2035 (default: current UTC year). Years outside "
            "2020-2035 are rejected."
        ),
    )


class NextParams(ToolParams):
    country: str | None = Field(
        default=None,
        description=(
            "Optional ISO 3166-1 alpha-2 country code; omit for worldwide upcoming "
            "holidays (today through the next 7 days)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_NEXT_LIMIT,
        description="Maximum holidays to return (1-10, default 10).",
    )


class LongWeekendParams(ToolParams):
    country: str = Field(
        description=(
            "ISO 3166-1 alpha-2 country code, e.g. 'CA', 'US', 'DE' (use "
            "holiday_countries for supported codes)."
        ),
    )
    year: int | None = Field(
        default=None,
        description=(
            "Calendar year 2020-2035 (default: current UTC year). Years outside "
            "2020-2035 are rejected."
        ),
    )


def _error(exc: HolidayError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Nager.Date {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except HolidayError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_countries(services: Services, args: CountriesParams) -> Any:
    try:
        return _countries(services, query=args.query, limit=args.limit)
    except HolidayError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("countries", exc)


def handle_list(services: Services, args: ListParams) -> Any:
    try:
        return _list_holidays(services, args.country, year=args.year)
    except HolidayError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("list", exc)


def handle_next(services: Services, args: NextParams) -> Any:
    try:
        return _next_holidays(services, country=args.country, limit=args.limit)
    except HolidayError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("next", exc)


def handle_long_weekend(services: Services, args: LongWeekendParams) -> Any:
    try:
        return _long_weekend(services, args.country, year=args.year)
    except HolidayError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("long-weekend", exc)
