"""Parameter models and handlers for the book-scout plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import BookError, BookStore, MAX_LIMIT

SourceChoice = Literal["all", "openlibrary", "gutenberg"]
DetailSourceChoice = Literal["openlibrary", "gutenberg"]


class BookSearchParams(ToolParams):
    query: str = Field(
        ...,
        description=(
            "Search text, e.g. 'dune frank herbert' or 'pride and prejudice'. "
            "Searched against Open Library and/or the Project Gutenberg catalogue (Gutendex)."
        ),
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=MAX_LIMIT,
        description=(
            f"Maximum results to return (1-{MAX_LIMIT}). Omit to use the plugin's "
            "default_search_limit setting (default 10)."
        ),
    )
    source: SourceChoice = Field(
        default="all",
        description=(
            "'all' (default) queries Open Library and Gutendex and interleaves their "
            "results; 'openlibrary' or 'gutenberg' queries one source only. If one "
            "source fails under 'all', results from the other are returned with "
            "partial=true and an errors list."
        ),
    )


class BookDetailParams(ToolParams):
    id: str = Field(
        ...,
        description=(
            "Open Library work key (/works/OL893414W or OL893414W) or Project "
            "Gutenberg ebook number (e.g. 1342)."
        ),
    )
    source: DetailSourceChoice | None = Field(
        default=None,
        description=(
            "Optional source hint: 'openlibrary' or 'gutenberg'. When omitted the "
            "source is inferred from the id (work keys -> Open Library, digits -> "
            "Project Gutenberg)."
        ),
    )


class BookAuthorParams(ToolParams):
    author_id: str | None = Field(
        default=None,
        description=(
            "Open Library author key (/authors/OL79034A or OL79034A). Provide this "
            "or query (exactly one)."
        ),
    )
    query: str | None = Field(
        default=None,
        description=(
            "Author name to search on Open Library (e.g. 'frank herbert'). "
            "Provide this or author_id (exactly one)."
        ),
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=MAX_LIMIT,
        description=(
            f"Maximum results (1-{MAX_LIMIT}): works listed for an author_id "
            f"(default 10) or author matches for a query. Omit to use the "
            "default_search_limit setting."
        ),
    )
    include_works: bool = Field(
        default=True,
        description=(
            "When author_id is given, also fetch the author's top works from "
            "Open Library (default true)."
        ),
    )


def _error(exc: BookError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return BookStore(services).status()
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Book Scout status failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def search(services: Services, args: BookSearchParams) -> object:
    try:
        return BookStore(services).search(
            args.query, limit=args.limit, source=args.source
        )
    except BookError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Book Scout search failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def detail(services: Services, args: BookDetailParams) -> object:
    try:
        return BookStore(services).detail(args.id, source=args.source)
    except BookError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Book Scout detail lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def author(services: Services, args: BookAuthorParams) -> object:
    try:
        return BookStore(services).author(
            args.author_id,
            query=args.query,
            limit=args.limit,
            include_works=args.include_works,
        )
    except BookError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Book Scout author lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )
