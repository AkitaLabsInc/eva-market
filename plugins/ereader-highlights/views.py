"""What the three tools return."""
from __future__ import annotations

import re

from .library import KINDS, MAX_TEXT, Book, Item, Library, LookupFailed, find_book, fold

MAX_WARNINGS = 20
_DATE = re.compile(r"\A(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?\Z")
STATUSES = ("reading", "complete", "abandoned")


def _warnings(payload: dict, library: Library) -> dict:
    if library.warnings:
        payload["warnings"] = library.warnings[:MAX_WARNINGS]
        if len(library.warnings) > MAX_WARNINGS:
            payload["warnings_not_shown"] = len(library.warnings) - MAX_WARNINGS
    return payload


def _paged(payload: dict, total: int, offset: int, limit: int) -> dict:
    payload["total"] = total
    payload["offset"] = offset
    if offset + limit < total:
        payload["next_offset"] = offset + limit
    return payload


def _words(query: str | None) -> list:
    return fold(query).split() if query else []


def _matches(words: list, *fields) -> bool:
    if not words:
        return True
    haystack = fold("\n".join(f for f in fields if f))
    return all(w in haystack for w in words)


def date_bound(value: str | None, name: str, end: bool) -> str | None:
    """'YYYY-MM-DD[ HH:MM[:SS]]' as a bound to compare dates with; a day alone covers the whole day."""
    if value is None:
        return None
    m = _DATE.match(value.strip())
    if not m or not (1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(3)) <= 31):
        raise LookupFailed(f"{name} must be a date, YYYY-MM-DD or YYYY-MM-DD HH:MM")
    day = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    if m.group(4) is None:
        return day + (" 23:59:59" if end else " 00:00:00")
    return f"{day} {m.group(4)}:{m.group(5)}:{m.group(6) or ('59' if end else '00')}"


def _clip(text: str | None, key: str, out: dict):
    if text is None:
        return
    if len(text) > MAX_TEXT:
        out[key] = text[:MAX_TEXT]
        out[f"{key}_truncated"] = len(text)
    else:
        out[key] = text


def _item(item: Item, book: Book | None = None) -> dict:
    out: dict = {}
    if book is not None:
        out["book_id"] = book.id
        out["book"] = book.title
        if book.authors:
            out["authors"] = book.authors
    out["kind"] = item.kind
    _clip(item.text, "text", out)
    _clip(item.note, "note", out)
    for key in ("notice", "chapter", "page", "location", "created", "updated", "style", "color"):
        value = getattr(item, key)
        if value is not None:
            out[key] = value
    return out


def _kind_ok(item: Item, kind: str | None) -> bool:
    if kind is None:
        return True
    if kind == "note":
        return item.kind == "note" or bool(item.note)
    return item.kind == kind


def _book_summary(book: Book) -> dict:
    out = {"id": book.id, "title": book.title, "authors": book.authors, "source": book.source}
    out.update(book.counts())
    last = book.last_added()
    if last:
        out["last_added"] = last
    for key in ("status", "rating", "progress", "series", "series_index"):
        if key in book.extra:
            out[key] = book.extra[key]
    return out


def list_books(library: Library, query, source, status, limit, offset) -> dict:
    if status is not None and status not in STATUSES:
        raise LookupFailed(f"status must be one of {', '.join(STATUSES)}")
    words = _words(query)
    books = [b for b in library.books
             if (source is None or b.source == source)
             and (status is None or b.extra.get("status") == status)
             and _matches(words, b.title, *b.authors)]
    books.sort(key=lambda b: (b.last_added() is None, _negate(b.last_added() or ""), fold(b.title), b.id))
    page = books[offset:offset + limit]
    return _warnings(_paged({"books": [_book_summary(b) for b in page]}, len(books), offset, limit), library)


def _negate(text: str) -> tuple:
    return tuple(-ord(c) for c in text)


def search(library: Library, query, book_ref, author, kind, color, since, until, limit, offset) -> dict:
    if kind is not None and kind not in KINDS:
        raise LookupFailed(f"kind must be one of {', '.join(KINDS)}")
    low, high = date_bound(since, "since", False), date_bound(until, "until", True)
    books = [find_book(library, book_ref)] if book_ref else library.books
    author_words = _words(author)
    words = _words(query)
    want_color = fold(color.strip()) if color else None
    hits = []
    for book in books:
        if author_words and not _matches(author_words, *book.authors):
            continue
        for item in book.items:
            if not _kind_ok(item, kind):
                continue
            if want_color is not None and (item.color is None or fold(item.color) != want_color):
                continue
            when = item.created or item.updated
            if (low or high) and (when is None or (low and when < low) or (high and when > high)):
                continue
            if not _matches(words, item.text, item.note, item.chapter):
                continue
            hits.append((book, item))
    # Newest first; undated ones after, in reading order.
    hits.sort(key=lambda h: (h[1].created is None, _negate(h[1].created or ""), h[0].id, h[1].position))
    page = hits[offset:offset + limit]
    return _warnings(_paged({"results": [_item(i, b) for b, i in page]}, len(hits), offset, limit), library)


def book_details(library: Library, book_ref, kind, limit, offset) -> dict:
    if kind is not None and kind not in KINDS:
        raise LookupFailed(f"kind must be one of {', '.join(KINDS)}")
    book = find_book(library, book_ref)
    out = _book_summary(book)
    out["file"] = book.file
    for key, value in book.extra.items():
        if key not in out:
            out[key] = value
    if "replaced" in out:
        out["replaced_note"] = ("Kindle wrote these highlights again when they were changed or merged; "
                                "only the latest version of each is listed")
    items = [i for i in book.items if _kind_ok(i, kind)]
    out["items"] = [_item(i) for i in items[offset:offset + limit]]
    _paged(out, len(items), offset, limit)
    return _warnings(out, library)
