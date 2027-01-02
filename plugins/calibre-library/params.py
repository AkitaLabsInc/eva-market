"""Input models for the three calibre tools.

Field names and defaults are the tool contract.  Range and enum checks stay
in the handlers (rather than in these models) so failures can be reported in
the plugin's own wording instead of as schema errors.
"""

from __future__ import annotations

from pydantic import Field

from hermes_sdk import ToolParams


class SearchArguments(ToolParams, extra="ignore"):
    """Arguments accepted by ``calibre_search``."""

    query: str = Field(default="", description="Words to look for, or an ISBN.")
    author: str | None = Field(
        default=None, description="Keep books whose author name contains this text."
    )
    series: str | None = Field(
        default=None, description="Keep books whose series name contains this text."
    )
    tag: str | None = Field(
        default=None, description="Keep books carrying exactly this tag."
    )
    format: str | None = Field(
        default=None, description="Keep books with a file in this format, such as EPUB."
    )
    language: str | None = Field(
        default=None,
        description="Keep books in this language code as stored by calibre, such as eng.",
    )
    library: str | None = Field(
        default=None, description="Limit the search to this library id."
    )
    sort: str = Field(
        default="relevance",
        description="Ordering: relevance, title, added, or published.",
    )
    limit: int = Field(default=10, description="Result ceiling, from 1 to 50.")


class BookArguments(ToolParams, extra="ignore"):
    """Arguments accepted by ``calibre_book``."""

    book_id: int = Field(description="The book_id value returned by calibre_search.")
    library: str | None = Field(
        default=None,
        description="Library id from calibre_search; unnecessary with one library.",
    )


class ReadArguments(ToolParams, extra="ignore"):
    """Arguments accepted by ``calibre_read``."""

    book_id: int = Field(description="The book_id value returned by calibre_search.")
    library: str | None = Field(
        default=None,
        description="Library id from calibre_search; unnecessary with one library.",
    )
    format: str | None = Field(
        default=None,
        description="File format to read; defaults to EPUB, then TXT.",
    )
    offset: int = Field(default=0, description="Character offset to start reading at.")
