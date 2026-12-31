"""Calibre libraries for Eva: search your e-book catalog and read EPUB and TXT books.

Configure ``plugins.entries.calibre-library.settings.paths`` with calibre library folders (see
README.md). The plugin declares three tools, ``calibre_search``, ``calibre_book`` and
``calibre_read`` (toolset ``calibre_library``). They are offered to the model only while at least
one path is configured. The library database is opened read-only, every library folder and book
file is checked against Eva's read policy first, and nothing goes over the network.
"""
from __future__ import annotations

import logging
from pathlib import Path

from hermes_sdk import Plugin, Services, ToolCall, ToolError

from . import library as calibre
from . import schemas

logger = logging.getLogger(__name__)

plugin = Plugin()

TOOLSET = "calibre_library"


def _settings(services: Services):
    paths = calibre.configured_paths(services.settings.get("paths", []))
    if not paths:
        raise calibre.SettingsError(
            "no calibre libraries are configured (plugins.entries.calibre-library.settings.paths)")
    return paths, calibre.max_chars(services.settings.get("max_chars"))


def _libraries(services: Services):
    paths, limit_chars = _settings(services)
    found, problems = calibre.discover(paths)
    return found, problems, limit_chars


def _guard(services: Services):
    """``check(path) -> refusal | None`` backed by Eva's read policy; a broken guard fails closed."""

    def check(path) -> str | None:
        target = Path(path).resolve()
        try:
            refusal = services.policy.check_read(str(target))
        except Exception as exc:  # noqa: BLE001 - a broken policy guard must not allow a read
            return f"Eva's read policy could not check {target} ({type(exc).__name__}: {exc})"
        if refusal:
            return f"Eva's read policy refuses to read {target}: {refusal}"
        return None

    return check


def _text_arg(value, key: str):
    """(value or None, ToolError or None) for an optional non-empty string argument."""
    if value is None:
        return None, None
    if not isinstance(value, str) or not value.strip():
        return None, ToolError(f"{key} must be a non-empty string")
    return value.strip(), None


def _int_arg(value, key: str, default=None, minimum=None, maximum=None):
    if value is None:
        value = default
    if value is None:
        return None, ToolError(f"{key} is required")
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or (minimum is not None and value < minimum)
        or (maximum is not None and value > maximum)
    ):
        bounds = (
            f" from {minimum} to {maximum}"
            if maximum is not None
            else (f" of at least {minimum}" if minimum is not None else "")
        )
        return None, ToolError(f"{key} must be an integer{bounds}")
    return value, None


def _run(name: str, work):
    try:
        return work()
    except (calibre.SettingsError, calibre.LookupFailed) as exc:
        return ToolError(str(exc))
    except Exception as exc:
        logger.warning("%s failed: %s", name, exc)
        return ToolError(f"{name} failed: {exc}")


def _available(services: Services) -> bool:
    try:
        return bool(_settings(services)[0])
    except calibre.SettingsError:
        return False


@plugin.tool(
    toolset=TOOLSET,
    available=_available,
    emoji="📚",
    summary="Search calibre e-book libraries",
)
def calibre_search(ctx: ToolCall, args: schemas.SearchParams) -> object:
    """Search the user's calibre e-book libraries on this machine. Every word of the query must
    appear in a book's title, authors, series, tags, publisher or identifiers (ISBN etc.);
    matching ignores case and accents. Filters narrow by author, series, exact tag, file
    format or language. With no query and no filter, lists books in the chosen sort order.
    Returns each book's library, book_id, title, authors, series, tags, formats, languages,
    publication date and rating; pass library and book_id to calibre_book or calibre_read."""
    filters = {}
    for key in ("author", "series", "tag", "format", "language"):
        filters[key], problem = _text_arg(getattr(args, key), key)
        if problem:
            return problem
    library, problem = _text_arg(args.library, "library")
    if problem:
        return problem
    sort = args.sort
    if sort not in calibre.SORTS:
        return ToolError(f"sort must be one of {', '.join(calibre.SORTS)}")
    limit, problem = _int_arg(args.limit, "limit", 10, 1, 50)
    if problem:
        return problem

    def work():
        found, problems, _ = _libraries(ctx.services)
        return calibre.search(
            found, problems, args.query.strip(), filters, library, sort, limit,
            check=_guard(ctx.services),
        )

    return _run("calibre_search", work)


@plugin.tool(
    toolset=TOOLSET,
    available=_available,
    emoji="📖",
    summary="Show a calibre book's details",
)
def calibre_book(ctx: ToolCall, args: schemas.BookParams) -> object:
    """Show everything calibre records about one book: title, authors, series, tags, publisher,
    publication and added dates, languages, rating, identifiers (ISBN, ASIN, ...), its
    description as plain text, and each file with its format, size, path inside the library
    and whether calibre_read can read it."""
    book_id, problem = _int_arg(args.book_id, "book_id", minimum=1)
    if problem:
        return problem
    library, problem = _text_arg(args.library, "library")
    if problem:
        return problem

    def work():
        found, _problems, _ = _libraries(ctx.services)
        return calibre.book(found, library, book_id, check=_guard(ctx.services))

    return _run("calibre_book", work)


@plugin.tool(
    toolset=TOOLSET,
    available=_available,
    emoji="📜",
    summary="Read a calibre book's EPUB or TXT text",
)
def calibre_read(ctx: ToolCall, args: schemas.ReadParams) -> object:
    """Read a book's text from its EPUB or TXT file in the calibre library (EPUB is preferred
    when both exist). EPUB chapters are joined in reading order; headings are marked with #.
    Long books come back in parts: pass the returned next_offset as offset to read on. The
    first part also lists where each chapter starts, as offsets you can jump to. PDF, MOBI,
    AZW3 and other formats cannot be read as text."""
    book_id, problem = _int_arg(args.book_id, "book_id", minimum=1)
    if problem:
        return problem
    library, problem = _text_arg(args.library, "library")
    if problem:
        return problem
    fmt, problem = _text_arg(args.format, "format")
    if problem:
        return problem
    offset, problem = _int_arg(args.offset, "offset", 0, 0)
    if problem:
        return problem

    def work():
        found, _problems, limit_chars = _libraries(ctx.services)
        return calibre.read(
            found, library, book_id, fmt, offset, limit_chars, check=_guard(ctx.services)
        )

    return _run("calibre_read", work)


__all__ = ["plugin"]
