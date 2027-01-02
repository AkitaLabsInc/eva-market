"""Reading calibre libraries from their ``metadata.db`` files.

A library folder holds one SQLite database plus a folder per book containing
that book's files.  This module loads the relevant tables for a call into
plain dictionaries, applies the search/filter/sort rules in Python, and
resolves book files only when they stay inside the library folder.  Every
open goes through an optional caller-supplied guard first, the database is
opened read-only, and connections are closed before the call returns.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from . import extractor

Guard = Callable[[Any], "str | None"]

DEFAULT_CHAR_BUDGET = 12_000
CHAR_BUDGET_CEILING = 100_000
TEXT_FORMATS = ("EPUB", "TXT")  # in preference order when none is requested
SORT_ORDERS = ("relevance", "title", "added", "published")

_ID_CLEANUP = re.compile(r"[^A-Za-z0-9._-]+")
_DATE_PREFIX = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
# Tables without which a database is not treated as a calibre library at all.
_ESSENTIAL_TABLES = frozenset({"books", "authors", "books_authors_link", "data"})
_SQLITE_MAGIC = b"SQLite format 3\x00"


class BadSettings(ValueError):
    """The configured plugin settings cannot be used as written."""


class NotFound(ValueError):
    """The requested library, book or format does not exist or cannot be read."""


# ---------------------------------------------------------------------------
# Settings and library discovery
# ---------------------------------------------------------------------------

def parse_paths_setting(value: Any) -> list[Path]:
    """Normalise the ``paths`` setting into library folder paths."""
    if value in (None, ""):
        return []
    entries = [value] if isinstance(value, str) else value
    if not isinstance(entries, list) or not all(
        isinstance(entry, str) and entry.strip() for entry in entries
    ):
        raise BadSettings("settings.paths must be a list of calibre library folders")
    return [Path(entry.strip()).expanduser() for entry in entries]


def parse_char_budget(value: Any) -> int:
    """Normalise the ``max_chars`` setting, applying its documented bounds."""
    if value in (None, ""):
        return DEFAULT_CHAR_BUDGET
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or not 1_000 <= value <= CHAR_BUDGET_CEILING
    ):
        raise BadSettings(
            f"settings.max_chars must be an integer from 1000 to {CHAR_BUDGET_CEILING}"
        )
    return value


def index_libraries(paths: list[Path]) -> tuple[dict[str, Path], list[str]]:
    """Map each usable folder to a library id; collect problems for the rest.

    A library id comes from the folder name with runs of characters outside
    ``[A-Za-z0-9._-]`` collapsed to underscores.
    """
    libraries: dict[str, Path] = {}
    problems: list[str] = []
    for path in paths:
        if not (path / "metadata.db").is_file():
            problems.append(f"{path}: not a calibre library (no metadata.db in this folder)")
            continue
        library_id = _ID_CLEANUP.sub("_", path.resolve().name).strip("_") or "library"
        if library_id in libraries:
            problems.append(
                f"{path}: skipped, library id {library_id!r} is already {libraries[library_id]}"
            )
            continue
        libraries[library_id] = path
    return libraries, problems


# ---------------------------------------------------------------------------
# Small value helpers
# ---------------------------------------------------------------------------

def fold_text(value: Any) -> str:
    """Fold text for case- and accent-insensitive comparison."""
    decomposed = unicodedata.normalize("NFKD", str(value or ""))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


def _date_only(value: Any) -> str | None:
    """The ``YYYY-MM-DD`` part of a calibre timestamp, or None for 'no date'."""
    text = str(value or "")
    match = _DATE_PREFIX.match(text)
    if match is None or int(match.group(1)) <= 101:
        return None
    return text[:10]


def _as_number(value: Any) -> float | int | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if number.is_integer() else number


# ---------------------------------------------------------------------------
# Opening the database read-only
# ---------------------------------------------------------------------------

def _open_readonly(folder: Path, guard: Guard | None = None) -> sqlite3.Connection:
    """Open ``folder/metadata.db`` without writing anything to disk.

    The guard (when supplied) is consulted for the folder and for the
    database file before either is touched.  Databases in WAL mode are
    opened immutably, and refused while a write-ahead log with pending
    changes sits beside them, because a read-only WAL open would otherwise
    need to create shared-memory files.
    """
    if guard is not None:
        refusal = guard(folder)
        if refusal:
            raise NotFound(refusal)
    database = folder / "metadata.db"
    if guard is not None:
        refusal = guard(database)
        if refusal:
            raise NotFound(refusal)

    with open(database, "rb") as handle:
        header = handle.read(100)
    if len(header) < 100 or not header.startswith(_SQLITE_MAGIC):
        raise NotFound(f"{folder}: metadata.db is not a SQLite database")

    uri = database.resolve().as_uri() + "?mode=ro"
    if header[18] == 2:  # write-version byte 2 marks WAL databases
        wal_file = folder / "metadata.db-wal"
        if wal_file.is_file() and wal_file.stat().st_size > 0:
            raise NotFound(
                f"{folder}: metadata.db has unsaved changes in metadata.db-wal "
                "(is calibre writing it?); try again once it is closed"
            )
        uri += "&immutable=1"

    connection = sqlite3.connect(uri, uri=True, timeout=5)
    try:
        present = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if not _ESSENTIAL_TABLES <= present:
            raise NotFound(f"{folder}: metadata.db is not a calibre library database")
    except BaseException:
        connection.close()
        raise
    return connection


# ---------------------------------------------------------------------------
# Loading catalogue rows
# ---------------------------------------------------------------------------

def _group_rows(connection, sql: str, present: set[str], table: str) -> dict[int, list]:
    """Rows grouped by book id, empty when an optional table is absent."""
    if table not in present:
        return {}
    grouped: dict[int, list] = {}
    for book_id, value in connection.execute(sql):
        grouped.setdefault(book_id, []).append(value)
    return grouped


def _load_records(connection) -> dict[int, dict[str, Any]]:
    """Load every book and its linked rows into one record per book."""
    present = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }

    authors = _group_rows(
        connection,
        "SELECT l.book, a.name FROM books_authors_link l "
        "JOIN authors a ON a.id = l.author ORDER BY l.book, l.id",
        present, "authors",
    )
    series = _group_rows(
        connection,
        "SELECT l.book, s.name FROM books_series_link l "
        "JOIN series s ON s.id = l.series ORDER BY l.book, l.id",
        present, "series",
    )
    tags = _group_rows(
        connection,
        "SELECT l.book, t.name FROM books_tags_link l "
        "JOIN tags t ON t.id = l.tag ORDER BY l.book, t.name COLLATE NOCASE",
        present, "tags",
    )
    publishers = _group_rows(
        connection,
        "SELECT l.book, p.name FROM books_publishers_link l "
        "JOIN publishers p ON p.id = l.publisher ORDER BY l.book, l.id",
        present, "publishers",
    )
    languages = _group_rows(
        connection,
        "SELECT l.book, g.lang_code FROM books_languages_link l "
        "JOIN languages g ON g.id = l.lang_code ORDER BY l.book, l.item_order, l.id",
        present, "languages",
    )
    ratings = _group_rows(
        connection,
        "SELECT l.book, r.rating FROM books_ratings_link l "
        "JOIN ratings r ON r.id = l.rating ORDER BY l.book, l.id",
        present, "ratings",
    )

    identifiers: dict[int, dict[str, Any]] = {}
    if "identifiers" in present:
        for book_id, kind, value in connection.execute(
            "SELECT book, type, val FROM identifiers ORDER BY book, type"
        ):
            identifiers.setdefault(book_id, {})[kind] = value

    comments: dict[int, Any] = {}
    if "comments" in present:
        for book_id, text in connection.execute(
            "SELECT book, text FROM comments ORDER BY book, id"
        ):
            comments.setdefault(book_id, text)

    files: dict[int, list[tuple[Any, Any, Any]]] = {}
    for book_id, fmt, size, name in connection.execute(
        "SELECT book, format, uncompressed_size, name FROM data ORDER BY book, format"
    ):
        files.setdefault(book_id, []).append((fmt, size, name))

    records: dict[int, dict[str, Any]] = {}
    for row in connection.execute(
        "SELECT id, title, sort, timestamp, pubdate, series_index, path, has_cover FROM books"
    ):
        book_id, title, sort_title, timestamp, pubdate, series_index, folder, has_cover = row
        records[book_id] = {
            "id": book_id,
            "title": title,
            "sort_title": sort_title,
            "timestamp": timestamp,
            "pubdate": pubdate,
            "series_index": series_index,
            "folder": folder,
            "has_cover": has_cover,
            "authors": authors.get(book_id, []),
            "series": (series.get(book_id) or [None])[0],
            "tags": tags.get(book_id, []),
            "publisher": (publishers.get(book_id) or [None])[0],
            "languages": languages.get(book_id, []),
            "rating_value": (ratings.get(book_id) or [None])[0],
            "identifiers": identifiers.get(book_id, {}),
            "comment": comments.get(book_id),
            "files": files.get(book_id, []),
        }
    return records


def _summarise(record: dict[str, Any], library_name: str) -> dict[str, Any]:
    """The compact result shape shared by search and by book details."""
    entry: dict[str, Any] = {
        "library": library_name,
        "book_id": record["id"],
        "title": record["title"],
        "authors": list(record["authors"]),
    }
    if record["series"]:
        entry["series"] = record["series"]
        number = _as_number(record["series_index"])
        if number is not None:
            entry["series_index"] = number
    if record["tags"]:
        entry["tags"] = list(record["tags"])
    entry["formats"] = [fmt for fmt, _size, _name in record["files"]]
    if record["languages"]:
        entry["languages"] = list(record["languages"])
    published = _date_only(record["pubdate"])
    if published:
        entry["published"] = published
    if record["rating_value"]:
        # Calibre stores ratings from 0 to 10 in half-star steps.
        entry["rating"] = _as_number(record["rating_value"] / 2)
    return entry


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

def _word_found(record: dict[str, Any], folded_word: str) -> bool:
    fields = [record["title"], record["series"] or "", record["publisher"] or ""]
    fields.extend(record["authors"])
    fields.extend(record["tags"])
    fields.extend(str(v) for v in record["identifiers"].values())
    return any(folded_word in fold_text(field) for field in fields)


def _passes_filters(record: dict[str, Any], filters: dict[str, str | None]) -> bool:
    author = filters.get("author")
    if author and not any(fold_text(author) in fold_text(name) for name in record["authors"]):
        return False
    series = filters.get("series")
    if series and fold_text(series) not in fold_text(record["series"]):
        return False
    tag = filters.get("tag")
    if tag and not any(fold_text(item) == fold_text(tag) for item in record["tags"]):
        return False
    fmt = filters.get("format")
    if fmt and not any(str(item).casefold() == fmt.casefold()
                       for item, _s, _n in record["files"]):
        return False
    language = filters.get("language")
    if language and not any(str(item).casefold() == language.casefold()
                            for item in record["languages"]):
        return False
    return True


def _order_records(records: list[dict[str, Any]], query: str, sort: str) -> list[dict[str, Any]]:
    if sort in ("added", "published"):
        column = "timestamp" if sort == "added" else "pubdate"
        return sorted(
            records,
            key=lambda r: (str(r[column] or ""), r["id"]),
            reverse=True,
        )
    if sort == "title":
        return sorted(records, key=lambda r: (fold_text(r["sort_title"]), r["id"]))
    folded_query = fold_text(query)

    def relevance(record):
        folded_title = fold_text(record["title"])
        if folded_query and folded_title.startswith(folded_query):
            rank = 0
        elif folded_query and folded_query in folded_title:
            rank = 1
        else:
            rank = 2
        return (rank, fold_text(record["sort_title"]), record["id"])

    return sorted(records, key=relevance)


def _search_library(
    folder: Path, query: str, filters: dict[str, str | None],
    sort: str, limit: int, guard: Guard | None,
) -> tuple[list[dict[str, Any]], int]:
    """One library's matches: its top ``limit`` summaries and the full count."""
    with closing(_open_readonly(folder, guard)) as connection:
        records = list(_load_records(connection).values())
    words = [fold_text(word) for word in query.split()]
    matched = [
        record for record in records
        if _passes_filters(record, filters)
        and all(_word_found(record, word) for word in words)
    ]
    total = len(matched)
    ordered = _order_records(matched, query, sort)[:limit]
    return ordered, total


def search_catalog(
    libraries: dict[str, Path], problems: list[str], query: str,
    filters: dict[str, str | None], library: str | None,
    sort: str, limit: int, guard: Guard | None = None,
) -> dict[str, Any]:
    """Search every configured library (or one named library) for books."""
    if library is not None and library not in libraries:
        raise NotFound(
            f"no library {library!r}; configured: {', '.join(libraries) or 'none'}"
        )
    targets = (
        {library: libraries[library]} if library is not None else dict(libraries)
    )

    unavailable = list(problems)
    counts: dict[str, int] = {}
    per_library: list[list[dict[str, Any]]] = []
    for name, folder in targets.items():
        try:
            ordered, total = _search_library(folder, query, filters, sort, limit, guard)
        except (NotFound, sqlite3.Error, OSError) as exc:
            unavailable.append(str(exc) if isinstance(exc, NotFound) else f"{folder}: {exc}")
            continue
        counts[name] = total
        per_library.append([_summarise(record, name) for record in ordered])

    # Interleave libraries round-robin so the first library cannot fill the
    # whole result list on its own.
    results: list[dict[str, Any]] = []
    rank = 0
    while len(results) < limit and any(rank < len(books) for books in per_library):
        for books in per_library:
            if rank < len(books) and len(results) < limit:
                results.append(books[rank])
        rank += 1

    payload: dict[str, Any] = {"results": results, "matches": counts}
    if unavailable:
        payload["unavailable"] = unavailable
    return payload


# ---------------------------------------------------------------------------
# One book: details and text
# ---------------------------------------------------------------------------

def _choose_library(
    libraries: dict[str, Path], library: str | None
) -> tuple[str, Path]:
    if library is None:
        if len(libraries) == 1:
            return next(iter(libraries.items()))
        raise NotFound(
            f"library is required when several are configured: "
            f"{', '.join(libraries) or 'none'}"
        )
    if library not in libraries:
        raise NotFound(
            f"no library {library!r}; configured: {', '.join(libraries) or 'none'}"
        )
    return library, libraries[library]


def _load_one(folder: Path, book_id: int, guard: Guard | None) -> dict[str, Any]:
    with closing(_open_readonly(folder, guard)) as connection:
        records = _load_records(connection)
    record = records.get(book_id)
    if record is None:
        raise NotFound(f"no book {book_id} in this library; use calibre_search to find one")
    return record


def _resolve_book_file(
    folder: Path, book_folder: str, stem: str, fmt: str, guard: Guard | None = None
) -> Path:
    """The path of one book file, refusing anything outside the library."""
    root = folder.resolve()
    candidate = (root / book_folder / f"{stem}.{fmt.lower()}").resolve()
    if not candidate.is_relative_to(root):
        raise NotFound(f"the {fmt} file of this book points outside the library")
    if guard is not None:
        refusal = guard(candidate)
        if refusal:
            raise NotFound(refusal)
    return candidate


def describe_book(
    libraries: dict[str, Path], library: str | None, book_id: int,
    guard: Guard | None = None,
) -> dict[str, Any]:
    """Everything recorded about one book, including each file's status."""
    name, folder = _choose_library(libraries, library)
    record = _load_one(folder, book_id, guard)
    entry = _summarise(record, name)
    if record["publisher"]:
        entry["publisher"] = record["publisher"]
    if record["identifiers"]:
        entry["identifiers"] = dict(record["identifiers"])
    added = _date_only(record["timestamp"])
    if added:
        entry["added"] = added
    if record["comment"]:
        entry["description"] = extractor.html_as_text(record["comment"])[0]
    file_entries: list[dict[str, Any]] = []
    for fmt, size, stem in record["files"]:
        item: dict[str, Any] = {
            "format": fmt,
            "size": size,
            "readable": str(fmt).upper() in TEXT_FORMATS,
        }
        try:
            path = _resolve_book_file(folder, record["folder"], stem, fmt, guard)
        except NotFound as exc:
            item["problem"] = str(exc)
        else:
            item["file"] = path.relative_to(folder.resolve()).as_posix()
            item["present"] = path.is_file()
        file_entries.append(item)
    entry["files"] = file_entries
    entry["has_cover"] = bool(record["has_cover"])
    return entry


def read_book_text(
    libraries: dict[str, Path], library: str | None, book_id: int,
    fmt: str | None, offset: int, char_budget: int,
    guard: Guard | None = None,
) -> dict[str, Any]:
    """One slice of a book's text, at most ``char_budget`` characters long."""
    name, folder = _choose_library(libraries, library)
    record = _load_one(folder, book_id, guard)
    available = {str(f).upper(): stem for f, _size, stem in record["files"]}
    listing = ", ".join(sorted(available)) or "no files"

    if fmt is not None:
        wanted = fmt.upper()
        if wanted not in available:
            raise NotFound(f"book {book_id} has no {wanted} file; it has {listing}")
        if wanted not in TEXT_FORMATS:
            raise NotFound(
                f"{wanted} cannot be read as text; readable formats are "
                f"{', '.join(TEXT_FORMATS)}"
            )
    else:
        wanted = next((f for f in TEXT_FORMATS if f in available), None)
        if wanted is None:
            raise NotFound(
                f"book {book_id} has no EPUB or TXT file to read (it has {listing})"
            )

    path = _resolve_book_file(folder, record["folder"], available[wanted], wanted, guard)
    if not path.is_file():
        raise NotFound(f"the {wanted} file of book {book_id} is missing from the library folder")

    extras: dict[str, Any] = {}
    chapters: list[dict] = []
    try:
        if wanted == "EPUB":
            text, chapters, skipped = extractor.epub_as_text(path)
            if skipped:
                extras["skipped_documents"] = skipped
        else:
            text, encoding = extractor.txt_as_text(path)
            extras["encoding"] = encoding
    except extractor.UnreadableBook as exc:
        raise NotFound(f"book {book_id} ({wanted}): {exc}") from None

    piece = text[offset:offset + char_budget]
    end = offset + len(piece)
    payload: dict[str, Any] = {
        "library": name,
        "book_id": book_id,
        "title": record["title"],
        "format": wanted,
        "text": piece,
        "offset": offset,
        "total_chars": len(text),
        "next_offset": end if end < len(text) else None,
        **extras,
    }
    if offset == 0 and chapters:
        payload["chapters"] = chapters
    return payload
