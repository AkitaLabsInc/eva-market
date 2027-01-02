"""Parameter models and handlers for the word-desk plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_DEFINE_LIMIT,
    DEFAULT_RELATED_LIMIT,
    DEFAULT_SUGGEST_LIMIT,
    MAX_DEFINE_LIMIT,
    MAX_RELATED_LIMIT,
    MAX_SUGGEST_LIMIT,
    WordError,
    define as _define,
    related as _related,
    status as _status,
    suggest as _suggest,
)


class DefineParams(ToolParams):
    word: str = Field(
        description=(
            "Single English word to define (1-64 ASCII letters, hyphens or apostrophes; "
            "e.g. serendipity, well-known, can't). Multi-word phrases are rejected."
        ),
    )
    limit: int = Field(
        default=DEFAULT_DEFINE_LIMIT,
        description=(
            f"Maximum definitions to return per part of speech, 1-{MAX_DEFINE_LIMIT} "
            f"(default {DEFAULT_DEFINE_LIMIT})."
        ),
    )


class RelatedParams(ToolParams):
    word: str = Field(
        description=(
            "Single English word to look up (1-64 ASCII letters, hyphens or apostrophes; "
            "e.g. happy, well-known). Multi-word phrases are rejected."
        ),
    )
    kind: str = Field(
        default="synonyms",
        description=(
            "Relation to fetch: synonyms, antonyms, rhymes or means_like (default synonyms)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_RELATED_LIMIT,
        description=f"Maximum results, 1-{MAX_RELATED_LIMIT} (default {DEFAULT_RELATED_LIMIT}).",
    )


class SuggestParams(ToolParams):
    prefix: str = Field(
        description=(
            "Word prefix to autocomplete (1-64 ASCII letters, hyphens or apostrophes; "
            "e.g. seren). Datamuse may return spell-corrections or related terms as well."
        ),
    )
    limit: int = Field(
        default=DEFAULT_SUGGEST_LIMIT,
        description=f"Maximum suggestions, 1-{MAX_SUGGEST_LIMIT} (default {DEFAULT_SUGGEST_LIMIT}).",
    )


def _error(exc: WordError) -> ToolError:
    details: dict[str, Any] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    if exc.retry_after is not None:
        details["retry_after"] = exc.retry_after
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Word desk {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except WordError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_define(services: Services, args: DefineParams) -> Any:
    try:
        return _define(services, word=args.word, limit=args.limit)
    except WordError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("define", exc)


def handle_related(services: Services, args: RelatedParams) -> Any:
    try:
        return _related(services, word=args.word, kind=args.kind, limit=args.limit)
    except WordError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("related", exc)


def handle_suggest(services: Services, args: SuggestParams) -> Any:
    try:
        return _suggest(services, prefix=args.prefix, limit=args.limit)
    except WordError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("suggest", exc)
