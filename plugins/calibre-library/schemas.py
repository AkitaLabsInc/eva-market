"""Tool inputs the model reads: strict ``ToolParams`` objects with the old field descriptions.

The public argument names and their meaning are unchanged from the legacy JSON schemas. Ranges and
enums that the legacy handler checked itself (``sort``, ``limit``, ``format``, ``book_id``,
``offset``) stay plain types here so the handler can return its original, clearer error text
through ``ToolError``.
"""

from __future__ import annotations

from pydantic import Field

from hermes_sdk import ToolParams


class SearchParams(ToolParams, extra="ignore"):
    """Arguments for calibre_search."""

    query: str = Field(
        default="",
        description="Words to look for, e.g. 'tolkien hobbit' or an ISBN.",
    )
    author: str | None = Field(
        default=None,
        description="Only books with an author whose name contains this.",
    )
    series: str | None = Field(
        default=None,
        description="Only books in a series whose name contains this.",
    )
    tag: str | None = Field(
        default=None,
        description="Only books with exactly this tag (case and accents ignored).",
    )
    format: str | None = Field(
        default=None,
        description="Only books with a file in this format, e.g. EPUB, PDF, MOBI.",
    )
    language: str | None = Field(
        default=None,
        description=(
            "Only books in this language, as calibre stores it (ISO 639-2, e.g. eng, deu, fra)."
        ),
    )
    library: str | None = Field(
        default=None,
        description="Search only this library. Default: every configured library.",
    )
    sort: str = Field(
        default="relevance",
        description=(
            "relevance (default: titles starting with the query first), title, added (newest "
            "first) or published (newest first)."
        ),
    )
    limit: int = Field(
        default=10,
        description="Maximum number of results (1-50, default 10).",
    )


class BookParams(ToolParams, extra="ignore"):
    """Arguments for calibre_book."""

    book_id: int = Field(description="book_id from calibre_search.")
    library: str | None = Field(
        default=None,
        description=(
            "Library from calibre_search. May be left out when only one library is configured."
        ),
    )


class ReadParams(ToolParams, extra="ignore"):
    """Arguments for calibre_read."""

    book_id: int = Field(description="book_id from calibre_search.")
    library: str | None = Field(
        default=None,
        description=(
            "Library from calibre_search. May be left out when only one library is configured."
        ),
    )
    format: str | None = Field(
        default=None,
        description="Which file to read. Default: EPUB if the book has one, else TXT.",
    )
    offset: int = Field(
        default=0,
        description="Character offset to start at (default 0).",
    )
