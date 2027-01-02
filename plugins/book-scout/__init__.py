"""Book Scout for Eva — Open Library and Project Gutenberg (Gutendex) book discovery."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import BookAuthorParams, BookDetailParams, BookSearchParams

plugin = Plugin()
TOOLSET = "book-scout"


@plugin.tool(toolset=TOOLSET, emoji="📚", summary="Book Scout sources, limits and attribution")
def book_status(ctx: ToolCall) -> object:
    """Open Library and Gutendex endpoints, limits, timeout and attribution (no network).

    Returns {ok, plugin, version, keyless, sources, limits, settings, timeout_seconds,
    attribution, caveats, notes}. Keyless; makes no network request. Open Library is
    a community-edited catalogue and Project Gutenberg ebooks are public domain in
    the United States only (copyright laws vary by country).
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Search Open Library and Project Gutenberg")
def book_search(ctx: ToolCall, args: BookSearchParams) -> object:
    """Search books via Open Library and/or Project Gutenberg (Gutendex), keyless.

    `source` is 'all' (default: both sources, round-robin interleaved), 'openlibrary'
    or 'gutenberg'. `limit` is 1-25 (omit for the plugin's default_search_limit,
    default 10). Returns {ok, query, source, limit, count, counts, returned, results,
    partial, errors, attribution}. `count`/`counts` are upstream totals per source and
    are not de-duplicated across sources.

    Each result is {source, id, key, title, authors, year, isbn, isbn_total, subjects,
    subjects_total, language, languages, cover_url, read_url, editions, source_url}.
    Gutendex results are filtered to English (languages=en); Open Library `editions`
    is the work's edition_count while Gutendex `editions` is null.

    Under source='all' a failing source is reported in `errors` with `partial: true`
    rather than failing the call; if both fail the ToolError is returned.
    """
    return _tools.search(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📖", summary="Book details from Open Library or Gutenberg")
def book_detail(ctx: ToolCall, args: BookDetailParams) -> object:
    """Fetch one book by Open Library work key or Project Gutenberg ebook number.

    `id` is an Open Library work key (/works/OL893414W or OL893414W) or a Gutenberg
    number (e.g. 1342); `source` optionally pins the source, otherwise it is inferred.
    Open Library detail reads the work, up to 10 editions and up to 3 author records
    (author resolution is best-effort; unresolved names stay null with the key kept)
    and returns {source, id, key, title, authors, authors_detail, authors_total,
    first_publish_year, description, description_truncated, description_chars,
    subjects, subjects_total, publishers, publishers_total, isbn, isbn_total,
    edition_count, editions, language, languages, cover_url, read_url, links,
    links_total, source_url, attribution}. Gutendex detail returns the book with
    summaries/description (truncated at 1200 chars with flags), subjects, bookshelves,
    formats, copyright, media_type, download_count.

    Long text is truncated with disclosure (description 1200 chars); links/cover/read
    URLs are third-party links the plugin does not fetch.
    """
    return _tools.detail(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="✍️", summary="Open Library author profile or search")
def book_author(ctx: ToolCall, args: BookAuthorParams) -> object:
    """Look up an Open Library author by key or search authors by name (keyless).

    Provide exactly one of `author_id` (/authors/OL79034A or OL79034A) or `query`.
    With `author_id` the author profile is fetched plus their top works (up to 10 by
    default; `include_works` controls the works request) and returns {source, id, key,
    name, personal_name, role, bio, bio_truncated, bio_chars, birth_date, death_date,
    alternate_names, photo_url, links, work_count, works_top, source_url, attribution}.
    With `query` the Open Library author search is used and returns {ok, query, limit,
    count, returned, results: [{source, id, key, name, birth_date, death_date,
    top_subjects, top_work, work_count, photo_url, source_url}], attribution}.

    If both or neither of author_id/query are given a ToolError with
    reason 'invalid_request' is returned. Bio text is truncated at 1200 chars with a
    disclosure flag.
    """
    return _tools.author(ctx.services, args)


_cli.register(plugin)

__all__ = [
    "TOOLSET",
    "BookAuthorParams",
    "BookDetailParams",
    "BookSearchParams",
    "book_author",
    "book_detail",
    "book_search",
    "book_status",
    "plugin",
]
