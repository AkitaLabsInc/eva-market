"""Tool inputs the model reads: strict ``ToolParams`` objects with the old field descriptions.

The public argument names and their meaning are unchanged from the legacy JSON schemas. Values the
legacy handler checked itself (``limit``, ``offset``, the enums and the date strings) stay plain
types here so the handler can return its original, clearer error text through ``ToolError``.
"""

from __future__ import annotations

from pydantic import Field

from hermes_sdk import ToolParams

_BOOK = "A book: its id from highlights_books, or its title (whole, or a part that only one title has)."
_KIND = (
    "Only highlights, only notes (a highlight with a note, or a note on its own), or only bookmarks."
)
_LIMIT = "Entries per call (1-200, default 50)."
_OFFSET = "Skip this many entries (from next_offset)."


class HighlightsBooksParams(ToolParams, extra="ignore"):
    """Arguments for highlights_books."""

    query: str | None = Field(
        default=None,
        description="Words in the title or authors (all must match; case and accents ignored).",
    )
    source: str | None = Field(default=None, description="Only books from this e-reader.")
    status: str | None = Field(
        default=None, description="Only KOReader books with this reading status."
    )
    limit: int = Field(default=50, description=_LIMIT)
    offset: int = Field(default=0, description=_OFFSET)


class HighlightsSearchParams(ToolParams, extra="ignore"):
    """Arguments for highlights_search."""

    query: str | None = Field(
        default=None, description="Words to find in the highlighted text, the note or the chapter."
    )
    book: str | None = Field(default=None, description=_BOOK)
    author: str | None = Field(default=None, description="Words in the author's name.")
    kind: str | None = Field(default=None, description=_KIND)
    color: str | None = Field(
        default=None, description="KOReader highlight color, such as yellow or blue."
    )
    since: str | None = Field(
        default=None,
        description="Added on or after this date, YYYY-MM-DD (or YYYY-MM-DD HH:MM).",
    )
    until: str | None = Field(
        default=None,
        description="Added on or before this date, YYYY-MM-DD (or YYYY-MM-DD HH:MM).",
    )
    limit: int = Field(default=50, description=_LIMIT)
    offset: int = Field(default=0, description=_OFFSET)


class HighlightsBookParams(ToolParams, extra="ignore"):
    """Arguments for highlights_book."""

    book: str = Field(description=_BOOK)
    kind: str | None = Field(default=None, description=_KIND)
    limit: int = Field(default=50, description=_LIMIT)
    offset: int = Field(default=0, description=_OFFSET)
