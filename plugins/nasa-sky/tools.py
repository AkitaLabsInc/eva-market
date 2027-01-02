"""Parameter models and handlers for the nasa-sky plugin."""

from __future__ import annotations

from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_MARS_LIMIT,
    DEFAULT_ROVER,
    MAX_MARS_LIMIT,
    MIN_MARS_LIMIT,
    NasaError,
    apod as _apod,
    mars as _mars,
    neos as _neos,
    status as _status,
)

Rover = Literal["curiosity", "opportunity", "spirit", "perseverance"]


class ApodParams(ToolParams):
    date: str | None = Field(
        default=None,
        description=(
            "Optional date in YYYY-MM-DD form (on or after 1995-06-16 and not in the "
            "future, UTC). Omit for today's APOD."
        ),
    )


class NeosParams(ToolParams):
    start_date: str | None = Field(
        default=None,
        description=(
            "Optional range start YYYY-MM-DD. Defaults to end_date, or today (UTC) when "
            "both are omitted. The window may span at most 7 days."
        ),
    )
    end_date: str | None = Field(
        default=None,
        description=(
            "Optional range end YYYY-MM-DD. Defaults to start_date when omitted."
        ),
    )


class MarsParams(ToolParams):
    rover: Rover = Field(
        default=DEFAULT_ROVER,
        description="Rover name: curiosity, opportunity, spirit or perseverance.",
    )
    sol: int | None = Field(
        default=None,
        description=(
            "Optional Martian solar day since landing (0-100000). Omit to query the "
            "rover's photos endpoint without a sol filter."
        ),
    )
    limit: int = Field(
        default=DEFAULT_MARS_LIMIT,
        description=(
            f"Maximum photos to return ({MIN_MARS_LIMIT}-{MAX_MARS_LIMIT}, "
            f"default {DEFAULT_MARS_LIMIT})."
        ),
    )


def _error(exc: NasaError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"NASA {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except NasaError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_apod(services: Services, args: ApodParams) -> Any:
    try:
        return _apod(services, args.date)
    except NasaError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("apod", exc)


def handle_neos(services: Services, args: NeosParams) -> Any:
    try:
        return _neos(services, args.start_date, args.end_date)
    except NasaError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("neos", exc)


def handle_mars(services: Services, args: MarsParams) -> Any:
    try:
        return _mars(services, args.rover, args.sol, args.limit)
    except NasaError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("mars", exc)
