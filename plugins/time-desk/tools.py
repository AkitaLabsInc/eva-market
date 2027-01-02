"""Parameter models and handlers for the time-desk plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    CONVERT_MAX_ZONES,
    LOOKUP_DEFAULT_LIMIT,
    LOOKUP_MAX_LIMIT,
    OVERLAP_MAX_ZONES,
    OVERLAP_MIN_ZONES,
    TimeDesk,
    TimeError,
)


class LookupParams(ToolParams):
    place: str = Field(
        description=(
            "Place name or postal code to geocode, e.g. 'Toronto' or "
            "'Paris, France' (at least 2 characters)."
        ),
    )
    limit: int | None = Field(
        default=None,
        description=(
            f"Maximum geocoding results (1-{LOOKUP_MAX_LIMIT}). Omit to use the "
            f"default_lookup_limit setting (default {LOOKUP_DEFAULT_LIMIT})."
        ),
    )


class NowParams(ToolParams):
    zone: str = Field(
        description=(
            "IANA timezone name, e.g. 'America/Toronto', 'Europe/London' or 'UTC'."
        ),
    )


class ConvertParams(ToolParams):
    when: str = Field(
        description=(
            "ISO 8601 datetime, e.g. '2027-01-02T09:00' (wall time in from_zone) "
            "or '2027-01-02T14:00:00Z' / with an explicit offset (an absolute "
            "instant). Date-only strings are rejected."
        ),
    )
    from_zone: str = Field(
        description=(
            "Source IANA timezone used to interpret a naive `when` and to show "
            "the `from` view, e.g. 'America/Toronto'."
        ),
    )
    to_zone: str | None = Field(
        default=None,
        description=(
            "One target IANA timezone. Provide `to_zone` or `to_zones` "
            f"(at most {CONVERT_MAX_ZONES} targets in total)."
        ),
    )
    to_zones: list[str] | None = Field(
        default=None,
        description=(
            f"Target IANA timezones (at most {CONVERT_MAX_ZONES} in total). "
            "Provide `to_zone` or `to_zones`."
        ),
    )


class OverlapParams(ToolParams):
    zones: list[str] = Field(
        description=(
            f"{OVERLAP_MIN_ZONES}-{OVERLAP_MAX_ZONES} IANA timezone names, e.g. "
            "['America/Toronto', 'Europe/London']."
        ),
    )
    date: str | None = Field(
        default=None,
        description=(
            "UTC calendar date in YYYY-MM-DD form to evaluate. Omit for today's "
            "UTC date. Each zone's local weekday is checked for Mon-Fri."
        ),
    )


def _error(exc: TimeError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Time Desk {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def status(services: Services) -> Any:
    try:
        return TimeDesk(services).status()
    except TimeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def lookup(services: Services, args: LookupParams) -> Any:
    try:
        return TimeDesk(services).lookup(args.place, limit=args.limit)
    except TimeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("lookup", exc)


def now(services: Services, args: NowParams) -> Any:
    try:
        return TimeDesk(services).now(args.zone)
    except TimeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("now", exc)


def convert(services: Services, args: ConvertParams) -> Any:
    try:
        return TimeDesk(services).convert(
            args.when,
            args.from_zone,
            to_zone=args.to_zone,
            to_zones=args.to_zones,
        )
    except TimeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("convert", exc)


def overlap(services: Services, args: OverlapParams) -> Any:
    try:
        return TimeDesk(services).overlap(args.zones, date=args.date)
    except TimeError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("overlap", exc)
