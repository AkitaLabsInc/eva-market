"""Parameter models and handlers for the gdelt-desk plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_MAXRECORDS,
    DEFAULT_SORT,
    DEFAULT_TIMESPAN,
    MAX_MAXRECORDS,
    MAX_QUERY_LENGTH,
    GdeltError,
    GdeltStore,
)


class SearchParams(ToolParams):
    query: str = Field(
        ...,
        min_length=1,
        max_length=MAX_QUERY_LENGTH,
        description=(
            "GDELT DOC 2.0 query. Examples: '\"climate change\"', '(earthquake OR flood)', "
            '"policy" sourcecountry:CAN theme:ENV_CLIMATECHANGE sourcelang:english '
            'domain:cnn.com. Operators go inside this string separated by spaces.'
        ),
    )
    timespan: Literal["15min", "1h", "24h", "7d"] = Field(
        default=DEFAULT_TIMESPAN,
        description="Look-back window: 15min, 1h, 24h (default) or 7d.",
    )
    maxrecords: int = Field(
        default=DEFAULT_MAXRECORDS,
        ge=1,
        le=MAX_MAXRECORDS,
        description=f"Maximum articles to return (1-{MAX_MAXRECORDS}, default {DEFAULT_MAXRECORDS}).",
    )
    sort: Literal["hybridrel", "datedesc"] = Field(
        default=DEFAULT_SORT,
        description="Result order: hybridrel (GDELT relevance blend, default) or datedesc (newest first).",
    )
    country: str | None = Field(
        default=None,
        max_length=10,
        description=(
            "Optional 3-letter sourcecountry code (e.g. CAN for Canada). Appended safely "
            "to the query as ' sourcecountry:CAN'."
        ),
    )


def _store(services: Services) -> GdeltStore:
    return GdeltStore(services)


def _error(exc: GdeltError) -> ToolError:
    details: dict[str, object] = {"reason": exc.reason}
    if getattr(exc, "retry_after", None):
        details["retry_after_seconds"] = exc.retry_after
    return ToolError(str(exc), details)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except GdeltError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"GDELT status failed ({type(exc).__name__}).", {"reason": "error"})


def search(services: Services, args: SearchParams) -> object:
    try:
        return _store(services).search(
            args.query,
            timespan=args.timespan,
            maxrecords=args.maxrecords,
            sort=args.sort,
            country=args.country,
        )
    except GdeltError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"GDELT search failed ({type(exc).__name__}).", {"reason": "error"})


# Friendly alias matching the tool name.
gdelt_search = search
