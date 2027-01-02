"""Parameter models and handlers for the boxing-desk plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_DAYS,
    DEFAULT_LIMIT,
    DEFAULT_WHEN,
    MAX_DAYS,
    MAX_LIMIT,
    MAX_QUERY_CHARS,
    MIN_DAYS,
    MIN_QUERY_CHARS,
    WHEN_VALUES,
    BoxingError,
    BoxingStore,
)

When = Literal["today", "tonight", "weekend", "30d"]


class ScheduleParams(ToolParams):
    when: When = Field(
        default=DEFAULT_WHEN,
        description=(
            "Boxerbook schedule window: today, tonight, weekend or 30d (default 30d). "
            "Arbitrary date ranges are not supported by Boxerbook; results cover recent days only."
        ),
    )
    country: str | None = Field(
        default=None,
        max_length=8,
        description="Optional ISO 3166-1 alpha-2 country code of the bout, e.g. US or GB.",
    )
    division: str | None = Field(
        default=None,
        max_length=16,
        description="Optional Boxerbook division code, e.g. hea (heavyweight), wel (welterweight), w_fea (women's featherweight).",
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum bouts to return (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )


class ResultsParams(ToolParams):
    days: int = Field(
        default=DEFAULT_DAYS,
        ge=MIN_DAYS,
        le=MAX_DAYS,
        description=f"UTC calendar days ending today to include (1-{MAX_DAYS}, default {DEFAULT_DAYS}).",
    )
    country: str | None = Field(
        default=None,
        max_length=8,
        description="Optional ISO 3166-1 alpha-2 country code of the bout, e.g. US or GB.",
    )
    division: str | None = Field(
        default=None,
        max_length=16,
        description="Optional Boxerbook division code, e.g. hea, wel, w_fea.",
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum bouts to return (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )


class BoxerParams(ToolParams):
    query: str | None = Field(
        default=None,
        min_length=MIN_QUERY_CHARS,
        max_length=MAX_QUERY_CHARS,
        description=(
            "Boxer name or part of it (2-80 characters, e.g. 'Naoya Inoue'). Works without a key "
            "(basic search fields); with a key, the plugin also fetches the full boxer card."
        ),
    )
    id: str | int | None = Field(
        default=None,
        description=(
            "Boxerbook numeric id or slug (e.g. 1218 or naoya-inoue-q11372978; string or integer). "
            "Requires a Boxerbook API key (boxerbook_api_key / BOXERBOOK_API_KEY); without one returns key_required."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum search candidates to include (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )


def _store(services: Services) -> BoxingStore:
    return BoxingStore(services)


def _error(exc: BoxingError) -> ToolError:
    details: dict[str, object] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except BoxingError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"boxing status failed ({type(exc).__name__}).", {"reason": "error"})


def schedule(services: Services, args: ScheduleParams) -> object:
    try:
        return _store(services).schedule(
            args.when,
            country=args.country,
            division=args.division,
            limit=args.limit,
        )
    except BoxingError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"boxing schedule failed ({type(exc).__name__}).", {"reason": "error"})


def results(services: Services, args: ResultsParams) -> object:
    try:
        return _store(services).results(
            args.days,
            country=args.country,
            division=args.division,
            limit=args.limit,
        )
    except BoxingError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"boxing results failed ({type(exc).__name__}).", {"reason": "error"})


def boxer(services: Services, args: BoxerParams) -> object:
    try:
        return _store(services).boxer(query=args.query, id=args.id, limit=args.limit)
    except BoxingError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"boxing boxer failed ({type(exc).__name__}).", {"reason": "error"})


__all__ = [
    "BoxerParams",
    "ResultsParams",
    "ScheduleParams",
    "WHEN_VALUES",
    "boxer",
    "results",
    "schedule",
    "status",
]
