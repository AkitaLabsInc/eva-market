"""Calibre Library tools for Eva.

Configure library folders through
``plugins.entries.calibre-library.settings.paths``.  While at least one path
is configured, the model is offered ``calibre_search``, ``calibre_book`` and
``calibre_read`` in the ``calibre_library`` toolset.  Libraries are read
through a read-only database connection, every folder and book file is
checked against Eva's read policy first, and nothing is written or fetched
from the network.
"""

from __future__ import annotations

import logging
from pathlib import Path

from hermes_sdk import Plugin, Services, ToolCall, ToolError

from . import catalog
from . import params

logger = logging.getLogger(__name__)
plugin = Plugin()

TOOLSET = "calibre_library"
_SETTINGS_HINT = (
    "no calibre libraries are configured "
    "(plugins.entries.calibre-library.settings.paths)"
)


def _configured(services: Services):
    """Configured library paths plus the per-call character budget."""
    paths = catalog.parse_paths_setting(services.settings.get("paths", []))
    if not paths:
        raise catalog.BadSettings(_SETTINGS_HINT)
    return paths, catalog.parse_char_budget(services.settings.get("max_chars"))


def _indexed(services: Services):
    paths, budget = _configured(services)
    libraries, problems = catalog.index_libraries(paths)
    return libraries, problems, budget


def _tools_visible(services: Services) -> bool:
    try:
        return bool(_configured(services)[0])
    except catalog.BadSettings:
        return False


def _read_guard(services: Services):
    """Build the guard handed to the catalog layer; failures refuse the read."""

    def guard(path) -> str | None:
        target = Path(path).resolve()
        try:
            refusal = services.policy.check_read(str(target))
        except Exception as exc:  # a broken policy check must fail closed
            return f"Eva's read policy could not check {target} ({type(exc).__name__}: {exc})"
        if refusal:
            return f"Eva's read policy refuses to read {target}: {refusal}"
        return None

    return guard


def _optional_text(value, key: str):
    """Validate an optional text argument, returning ``(cleaned, error)``."""
    if value is None:
        return None, None
    if not isinstance(value, str) or not value.strip():
        return None, ToolError(f"{key} must be a non-empty string")
    return value.strip(), None


def _bounded_int(value, key: str, default=None, minimum=None, maximum=None):
    """Validate an integer argument, returning ``(cleaned, error)``."""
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
        if minimum is not None and maximum is not None:
            bounds = f" from {minimum} to {maximum}"
        elif minimum is not None:
            bounds = f" of at least {minimum}"
        else:
            bounds = ""
        return None, ToolError(f"{key} must be an integer{bounds}")
    return value, None


def _invoke(tool_name: str, action):
    """Run a tool body, translating expected failures into ``ToolError``."""
    try:
        return action()
    except (catalog.BadSettings, catalog.NotFound) as exc:
        return ToolError(str(exc))
    except Exception as exc:
        logger.warning("%s failed: %s", tool_name, exc)
        return ToolError(f"{tool_name} failed: {exc}")


@plugin.tool(
    toolset=TOOLSET,
    available=_tools_visible,
    emoji="📚",
    summary="Search calibre e-book libraries",
)
def calibre_search(ctx: ToolCall, args: params.SearchArguments) -> object:
    """Search the user's calibre e-book libraries on this machine. Every word of the query must
    appear in a book's title, authors, series, tags, publisher or identifiers (ISBN etc.);
    matching ignores case and accents. Filters narrow by author, series, exact tag, file
    format or language. With no query and no filter, lists books in the chosen sort order.
    Returns each book's library, book_id, title, authors, series, tags, formats, languages,
    publication date and rating; pass library and book_id to calibre_book or calibre_read."""
    cleaned: dict[str, str | None] = {}
    for key in ("author", "series", "tag", "format", "language", "library"):
        cleaned[key], problem = _optional_text(getattr(args, key), key)
        if problem is not None:
            return problem
    if args.sort not in catalog.SORT_ORDERS:
        return ToolError(f"sort must be one of {', '.join(catalog.SORT_ORDERS)}")
    limit, problem = _bounded_int(args.limit, "limit", 10, 1, 50)
    if problem is not None:
        return problem
    filters = {key: cleaned[key] for key in ("author", "series", "tag", "format", "language")}

    def run():
        libraries, problems, _budget = _indexed(ctx.services)
        return catalog.search_catalog(
            libraries, problems, args.query.strip(), filters,
            cleaned["library"], args.sort, limit, guard=_read_guard(ctx.services),
        )

    return _invoke("calibre_search", run)


@plugin.tool(
    toolset=TOOLSET,
    available=_tools_visible,
    emoji="📖",
    summary="Show a calibre book's details",
)
def calibre_book(ctx: ToolCall, args: params.BookArguments) -> object:
    """Show everything calibre records about one book: title, authors, series, tags, publisher,
    publication and added dates, languages, rating, identifiers (ISBN, ASIN, ...), its
    description as plain text, and each file with its format, size, path inside the library
    and whether calibre_read can read it."""
    book_id, problem = _bounded_int(args.book_id, "book_id", minimum=1)
    if problem is not None:
        return problem
    library, problem = _optional_text(args.library, "library")
    if problem is not None:
        return problem

    def run():
        libraries, _problems, _budget = _indexed(ctx.services)
        return catalog.describe_book(
            libraries, library, book_id, guard=_read_guard(ctx.services)
        )

    return _invoke("calibre_book", run)


@plugin.tool(
    toolset=TOOLSET,
    available=_tools_visible,
    emoji="📜",
    summary="Read a calibre book's EPUB or TXT text",
)
def calibre_read(ctx: ToolCall, args: params.ReadArguments) -> object:
    """Read a book's text from its EPUB or TXT file in the calibre library (EPUB is preferred
    when both exist). EPUB chapters are joined in reading order; headings are marked with #.
    Long books come back in parts: pass the returned next_offset as offset to read on. The
    first part also lists where each chapter starts, as offsets you can jump to. PDF, MOBI,
    AZW3 and other formats cannot be read as text."""
    book_id, problem = _bounded_int(args.book_id, "book_id", minimum=1)
    if problem is not None:
        return problem
    library, problem = _optional_text(args.library, "library")
    if problem is not None:
        return problem
    fmt, problem = _optional_text(args.format, "format")
    if problem is not None:
        return problem
    offset, problem = _bounded_int(args.offset, "offset", 0, 0)
    if problem is not None:
        return problem

    def run():
        libraries, _problems, budget = _indexed(ctx.services)
        return catalog.read_book_text(
            libraries, library, book_id, fmt, offset, budget,
            guard=_read_guard(ctx.services),
        )

    return _invoke("calibre_read", run)


__all__ = ["plugin"]
