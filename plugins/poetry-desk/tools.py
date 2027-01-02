"""Parameter models and handlers for the poetry-desk plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    AUTHORS_DEFAULT_LIMIT,
    AUTHORS_MAX_LIMIT,
    RANDOM_MAX_COUNT,
    SEARCH_DEFAULT_LIMIT,
    SEARCH_MAX_LIMIT,
    PoetryError,
    PoetryStore,
)


class AuthorsParams(ToolParams):
    query: str | None = Field(
        default=None,
        description=(
            "Optional case-insensitive substring filter on author names "
            "(e.g. 'Dickinson'). Omit for all authors."
        ),
    )
    limit: int | None = Field(
        default=None,
        description=(
            f"Maximum authors to return (1-{AUTHORS_MAX_LIMIT}). Omit for "
            f"{AUTHORS_DEFAULT_LIMIT}."
        ),
    )


class SearchParams(ToolParams):
    author: str | None = Field(
        default=None,
        description=(
            "Author name or part of it (case-insensitive substring match), "
            "e.g. 'Emily Dickinson'. Provide at least one of author, title, text."
        ),
    )
    title: str | None = Field(
        default=None,
        description=(
            "Poem title or part of it (case-insensitive substring match), "
            "e.g. 'Ozymandias'. Provide at least one of author, title, text."
        ),
    )
    text: str | None = Field(
        default=None,
        description=(
            "A single word to match as a whole word in poem lines (PoetryDB "
            ":word mode). Multi-word text is rejected. Provide at least one of "
            "author, title, text."
        ),
    )
    limit: int | None = Field(
        default=None,
        description=(
            f"Maximum poems to return (1-{SEARCH_MAX_LIMIT}). Omit to use the "
            f"default_search_limit setting (default {SEARCH_DEFAULT_LIMIT})."
        ),
    )


class RandomParams(ToolParams):
    count: int | None = Field(
        default=None,
        description=(
            f"Number of random poems to return (1-{RANDOM_MAX_COUNT}). "
            "Omit for 1."
        ),
    )


def _error(exc: PoetryError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Poetry Desk {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def status(services: Services) -> Any:
    try:
        return PoetryStore(services).status()
    except PoetryError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def authors(services: Services, args: AuthorsParams) -> Any:
    try:
        return PoetryStore(services).authors(query=args.query, limit=args.limit)
    except PoetryError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("authors", exc)


def search(services: Services, args: SearchParams) -> Any:
    try:
        return PoetryStore(services).search(
            author=args.author, title=args.title, text=args.text, limit=args.limit
        )
    except PoetryError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)


def random_poems(services: Services, args: RandomParams) -> Any:
    try:
        return PoetryStore(services).random_poems(count=args.count)
    except PoetryError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("random", exc)
