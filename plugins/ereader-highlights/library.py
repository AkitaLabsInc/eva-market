"""The configured sources, read into books with their highlights, notes and bookmarks.

A source is a Kindle ``My Clippings.txt`` file, a KOReader sidecar file, or a folder. In a folder
(and its subfolders, not following links, skipping hidden ones) the files named
``My Clippings.txt`` are Kindle clippings and the ``metadata.<ext>.lua`` files are KOReader
sidecars. Nothing is cached: every call reads the files again, and nothing is ever written.
"""
from __future__ import annotations

import hashlib
import os
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from . import kindle, koreader

MAX_DEPTH = 12  # folder levels below a source
MAX_ENTRIES = 200_000  # files and folders looked at per source
MAX_CLIPPINGS_BYTES = 64_000_000
MAX_LIMIT = 200
MAX_TEXT = 4000  # characters of one highlight or note in a result
KINDS = ("highlight", "note", "bookmark")


class SettingsError(Exception):
    pass


class LookupFailed(Exception):
    pass


@dataclass
class Item:
    kind: str  # highlight, note (on its own) or bookmark
    text: str | None
    note: str | None
    chapter: str | None = None
    page: str | None = None
    location: str | None = None  # Kindle location, "170-172"
    created: str | None = None
    updated: str | None = None
    style: str | None = None
    color: str | None = None
    notice: str | None = None  # Kindle's message in place of the text ("clipping limit")
    position: int = 0  # reading order within the book


@dataclass
class Book:
    id: str
    source: str  # "kindle" or "koreader"
    file: str  # the clippings file or the sidecar that was read
    title: str
    authors: list
    items: list = field(default_factory=list)
    extra: dict = field(default_factory=dict)  # KOReader: status, rating, review, progress, ...

    def counts(self) -> dict:
        out = {"highlights": 0, "notes": 0, "bookmarks": 0}
        for item in self.items:
            if item.kind == "highlight":
                out["highlights"] += 1
            elif item.kind == "bookmark":
                out["bookmarks"] += 1
            if item.note:
                out["notes"] += 1
        return out

    def last_added(self):
        dates = [d for i in self.items for d in (i.created, i.updated) if d]
        return max(dates) if dates else None


def configured_paths(value) -> list[Path]:
    if value in (None, "", []):
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise SettingsError("sources must be a list of files or folders")
    return [Path(v.strip()).expanduser() for v in value]


def fold(text: str) -> str:
    """Case- and accent-insensitive form for matching."""
    text = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in text if not unicodedata.combining(c))


def _is_clippings_name(name: str) -> bool:
    return name.casefold() == "my clippings.txt"


def _walk(root: Path, warnings: list):
    """(clippings files, {folder: [sidecar files]}) under root."""
    clippings, sidecars = [], {}
    seen = 0
    stack = [(str(root), 0)]
    while stack:
        folder, depth = stack.pop()
        try:
            with os.scandir(folder) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            warnings.append(f"{folder}: not readable ({exc.strerror or exc})")
            continue
        subfolders = []
        for entry in entries:
            seen += 1
            if seen > MAX_ENTRIES:
                warnings.append(f"{root}: more than {MAX_ENTRIES} files and folders; the rest were not read")
                return clippings, sidecars
            if entry.name.startswith("."):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    if depth < MAX_DEPTH:
                        subfolders.append(entry.path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if _is_clippings_name(entry.name):
                clippings.append(entry.path)
            elif koreader.is_sidecar_name(entry.name):
                sidecars.setdefault(folder, []).append(entry.path)
        stack.extend((s, depth + 1) for s in reversed(subfolders))
    return clippings, sidecars


def _book_id(source: str, *parts: str) -> str:
    digest = hashlib.sha256("\0".join((source,) + parts).encode("utf-8", "surrogatepass")).hexdigest()
    return f"{'k' if source == 'kindle' else 'ko'}-{digest[:10]}"


def _kindle_books(path: str, warnings: list) -> list:
    try:
        size = os.path.getsize(path)
        if size > MAX_CLIPPINGS_BYTES:
            warnings.append(f"{path}: larger than {MAX_CLIPPINGS_BYTES // 1_000_000} MB; skipped")
            return []
        with open(path, "rb") as f:
            data = f.read(MAX_CLIPPINGS_BYTES + 1)
    except OSError as exc:
        warnings.append(f"{path}: not readable ({exc.strerror or exc})")
        return []
    clippings, problems = kindle.parse(data)
    warnings.extend(f"{path}: {p}" for p in problems)
    out = []
    for kb in kindle.books(clippings):
        items = []
        for n, c in enumerate(kb.annotations):
            if c.kind == "note":
                kind, text, note = "note", None, c.text
            else:
                kind = "bookmark" if c.kind == "bookmark" else "highlight"
                text, note = (c.text if kind == "highlight" else None), c.note
            location = None
            if c.location:
                start, end = c.location
                location = f"{start}-{end}" if end != start else str(start)
            items.append(Item(kind=kind, text=text, note=note, page=c.page, location=location,
                              created=c.created, notice=c.notice, position=n))
        book = Book(id=_book_id("kindle", path, kb.title_line), source="kindle", file=path, title=kb.title,
                    authors=kb.authors, items=items)
        if kb.replaced:
            book.extra["replaced"] = kb.replaced
        if kb.unresolved:
            warnings.append(f"{path}: {kb.title}: too many overlapping highlights to tell which ones Kindle "
                            "replaced; the rest are all listed")
        out.append(book)
    return out


def _koreader_books(sidecar_folders: dict, warnings: list) -> list:
    # One choice per sidecar folder, then one per document: the same book can have folders beside
    # the book, in docsettings and in hashdocsettings.
    chosen = {}
    for folder, files in sidecar_folders.items():
        path, data = koreader.pick(files, warnings)
        if path is None:
            continue
        key = koreader.doc_key(data) or folder
        chosen.setdefault(key, []).extend(files)
    out = []
    for key, files in chosen.items():
        path, data = koreader.pick(files, warnings)
        if path is None:
            continue
        custom = koreader.load_file(os.path.join(os.path.dirname(path), "custom_metadata.lua"), warnings) \
            if os.path.isfile(os.path.join(os.path.dirname(path), "custom_metadata.lua")) else None
        kb = koreader.book(path, data, custom)
        items = []
        for n, a in enumerate(kb.annotations):
            items.append(Item(kind=a.kind, text=a.text, note=a.note, chapter=a.chapter, page=a.page,
                              created=a.created, updated=a.updated, style=a.style, color=a.color, position=n))
        extra = {"status": kb.status}
        for name in ("doc_path", "language", "series", "series_index", "pages", "rating", "review", "status_date"):
            value = getattr(kb, name)
            if value not in (None, ""):
                extra[name] = value
        if kb.percent_finished is not None:
            extra["progress"] = round(kb.percent_finished * 100, 1)
        out.append(Book(id=_book_id("koreader", key), source="koreader", file=path, title=kb.title,
                        authors=kb.authors, items=items, extra=extra))
    return out


@dataclass
class Library:
    books: list
    warnings: list


def load(paths: list[Path], check=None) -> Library:
    """Read every source. *check* (optional) is ``check(path) -> refusal | None`` from Eva's
    read policy; a refused source raises :class:`LookupFailed` before anything is opened."""
    warnings: list = []
    clippings_files: list = []
    sidecars: dict = {}
    for root in paths:
        if check is not None:
            refusal = check(root)
            if refusal:
                raise LookupFailed(refusal)
        if root.is_file():
            if koreader.is_sidecar_name(root.name):
                sidecars.setdefault(str(root.parent), []).append(str(root))
                # Its backup (or primary) beside it takes part in the choice, as in KOReader.
                other = str(root)[:-4] if root.name.endswith(".old") else str(root) + ".old"
                if os.path.isfile(other):
                    sidecars[str(root.parent)].append(other)
            else:
                clippings_files.append(str(root))
        elif root.is_dir():
            found_clippings, found_sidecars = _walk(root, warnings)
            if not found_clippings and not found_sidecars:
                warnings.append(f"{root}: no My Clippings.txt and no KOReader sidecars (metadata.*.lua) found")
            clippings_files.extend(found_clippings)
            for folder, files in found_sidecars.items():
                sidecars.setdefault(folder, []).extend(files)
        else:
            warnings.append(f"{root}: not found")
    books: list = []
    for path in dict.fromkeys(clippings_files):
        books.extend(_kindle_books(path, warnings))
    books.extend(_koreader_books({k: list(dict.fromkeys(v)) for k, v in sidecars.items()}, warnings))
    return Library(books, warnings)


def find_book(library: Library, ref: str) -> Book:
    """A book by its id, or by its title (whole, else a part of it; case and accents ignored)."""
    for book in library.books:
        if book.id == ref:
            return book
    want = fold(" ".join(ref.split()))
    exact = [b for b in library.books if fold(" ".join(b.title.split())) == want]
    matches = exact or [b for b in library.books if want in fold(b.title)]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise LookupFailed(f"no book with the id or title {ref!r}; highlights_books lists them")
    listed = "; ".join(f"{b.id} ({b.title}, {b.source})" for b in matches[:10])
    more = f" and {len(matches) - 10} more" if len(matches) > 10 else ""
    raise LookupFailed(f"{len(matches)} books match {ref!r}: {listed}{more}. Give the id.")
