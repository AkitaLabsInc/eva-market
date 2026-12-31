"""E-reader highlights for Eva: the user's highlights, notes and bookmarks from Kindle and KOReader.

Configure ``plugins.entries.ereader-highlights.settings.sources`` with Kindle ``My Clippings.txt``
files, KOReader sidecar files, or folders holding them (a mounted e-reader, a backup, KOReader's
``docsettings`` folder). The plugin declares three fixed tools, ``highlights_books``,
``highlights_search`` and ``highlights_book`` (toolset ``ereader_highlights``), offered to the model
only while at least one source is configured. Files are read with the standard library and never
written; every configured source path is checked against Eva's read policy before it is opened,
and nothing goes over the network.
"""
from __future__ import annotations

import logging
from pathlib import Path

from hermes_sdk import Plugin, Services, ToolCall, ToolError

from . import library, schemas, views

logger = logging.getLogger(__name__)

plugin = Plugin()

TOOLSET = "ereader_highlights"


def _configured(services: Services) -> list[Path]:
    paths = library.configured_paths(services.settings.get("sources", []))
    if not paths:
        raise library.SettingsError(
            "no sources are configured (plugins.entries.ereader-highlights.settings.sources)")
    return paths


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


def _string(value, key: str):
    """(value or None, ToolError or None): absent is None; present must be a non-empty string."""
    if value is None:
        return None, None
    if not isinstance(value, str) or not value.strip():
        return None, ToolError(f"{key} must be a non-empty string")
    if len(value) > 500:
        return None, ToolError(f"{key} must be at most 500 characters")
    return value.strip(), None


def _integer(value, key: str, default: int, low: int, high: int):
    if value is None:
        value = default
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        return None, ToolError(f"{key} must be an integer from {low} to {high}")
    return value, None


def _choice(value, key: str, choices: tuple):
    if value is None:
        return None, None
    if value not in choices:
        return None, ToolError(f"{key} must be one of {', '.join(choices)}")
    return value, None


def _run(name: str, work):
    try:
        return work()
    except (library.SettingsError, library.LookupFailed) as exc:
        return ToolError(str(exc))
    except Exception as exc:
        logger.warning("%s failed: %s", name, exc)
        return ToolError(f"{name} failed: {exc}")


def _open_library(services: Services) -> library.Library:
    paths = _configured(services)
    return library.load(paths, check=_guard(services))


def _available(services: Services) -> bool:
    try:
        return bool(library.configured_paths(services.settings.get("sources", [])))
    except library.SettingsError:
        return False


@plugin.tool(
    toolset=TOOLSET,
    available=_available,
    emoji="📚",
    summary="List books with e-reader highlights",
)
def highlights_books(ctx: ToolCall, args: schemas.HighlightsBooksParams) -> object:
    """List the books the user has highlighted, annotated or bookmarked on an e-reader (Kindle's My
    Clippings.txt, KOReader's book sidecars): id, title, authors, source, counts of highlights, notes
    and bookmarks, and when the last one was added, newest first. KOReader books also give the
    reading status, rating and progress. Read-only; works offline."""
    query, problem = _string(args.query, "query")
    if problem:
        return problem
    source, problem = _choice(args.source, "source", ("kindle", "koreader"))
    if problem:
        return problem
    status, problem = _choice(args.status, "status", views.STATUSES)
    if problem:
        return problem
    limit, problem = _integer(args.limit, "limit", 50, 1, library.MAX_LIMIT)
    if problem:
        return problem
    offset, problem = _integer(args.offset, "offset", 0, 0, 10**9)
    if problem:
        return problem
    return _run("highlights_books", lambda: views.list_books(
        _open_library(ctx.services), query, source, status, limit, offset))


@plugin.tool(
    toolset=TOOLSET,
    available=_available,
    emoji="🔎",
    summary="Search e-reader highlights and notes",
)
def highlights_search(ctx: ToolCall, args: schemas.HighlightsSearchParams) -> object:
    """Search the user's e-reader highlights and notes across all books, newest first: the
    highlighted text, the user's note, the book, chapter, page or Kindle location, the date, and
    the highlight's style and color. query keeps entries whose text, note or chapter has all its
    words (case and accents ignored)."""
    values = {}
    for key in ("query", "book", "author", "color", "since", "until"):
        values[key], problem = _string(getattr(args, key), key)
        if problem:
            return problem
    kind, problem = _choice(args.kind, "kind", library.KINDS)
    if problem:
        return problem
    limit, problem = _integer(args.limit, "limit", 50, 1, library.MAX_LIMIT)
    if problem:
        return problem
    offset, problem = _integer(args.offset, "offset", 0, 0, 10**9)
    if problem:
        return problem
    try:
        views.date_bound(values["since"], "since", False)
        views.date_bound(values["until"], "until", True)
    except library.LookupFailed as exc:
        return ToolError(str(exc))
    return _run("highlights_search", lambda: views.search(
        _open_library(ctx.services), values["query"], values["book"], values["author"], kind,
        values["color"], values["since"], values["until"], limit, offset))


@plugin.tool(
    toolset=TOOLSET,
    available=_available,
    emoji="📖",
    summary="One book's highlights in reading order",
)
def highlights_book(ctx: ToolCall, args: schemas.HighlightsBookParams) -> object:
    """One book's highlights, notes and bookmarks in reading order, with the book's details: file,
    and for KOReader the reading status, rating, review, progress, pages, series and document path."""
    book, problem = _string(args.book, "book")
    if problem:
        return problem
    if book is None:
        return ToolError("book is required")
    kind, problem = _choice(args.kind, "kind", library.KINDS)
    if problem:
        return problem
    limit, problem = _integer(args.limit, "limit", 50, 1, library.MAX_LIMIT)
    if problem:
        return problem
    offset, problem = _integer(args.offset, "offset", 0, 0, 10**9)
    if problem:
        return problem
    return _run("highlights_book", lambda: views.book_details(
        _open_library(ctx.services), book, kind, limit, offset))


__all__ = ["plugin"]
