"""Open Library and Project Gutenberg (Gutendex) lookups for the book-scout plugin.

Open Library uses the keyless public APIs: search at
``https://openlibrary.org/search.json``, works/editions at
``https://openlibrary.org{key}.json`` and ``.../editions.json``, authors at
``https://openlibrary.org/authors/{id}.json`` plus author search at
``https://openlibrary.org/search/authors.json``. Covers are image URLs on
``covers.openlibrary.org``.

Gutendex is a third-party JSON API over the Project Gutenberg catalogue:
``https://gutendex.com/books/`` (search, 32 results per page) and
``https://gutendex.com/books/{id}/`` (one book). The canonical Gutendex paths
carry a trailing slash; ``/books`` answered HTTP 301 to ``/books/`` when probed
live on 2027-01-02.

Live probes on 2027-01-02 confirmed the shapes used here:

* Open Library search: ``{numFound, docs: [...]}`` where each doc carries
  ``key, title, author_name, first_publish_year, isbn, cover_i, publisher,
  subject, language, edition_count, ia`` for the selected ``fields``.
* Open Library work: ``{key, title, description, authors: [{author: {key}}],
  subjects, covers, links, ...}``; editions: ``{entries: [...], size, links}``;
  author: ``{key, name, bio, birth_date, death_date, photos, ...}``; author
  search: ``{numFound, docs: [{key, name, top_subjects, top_work, work_count}]}``.
* Gutendex search: ``{count, next, previous, results: [...]}``; one book:
  ``{id, title, authors: [{name, birth_year, death_year}], summaries, subjects,
  bookshelves, languages, copyright, media_type, formats, download_count}``.

Production transport is stdlib ``urllib`` only: HTTPS, a per-request timeout, a
descriptive User-Agent and a response size cap. Tests inject a ``fetcher(url,
headers)`` returning decoded JSON or monkeypatch ``urllib.request.urlopen`` so
no test touches the network.

Open Library is a community-edited catalogue: records can be incomplete,
duplicated or wrong, and Open Library asks API clients to identify themselves
with a descriptive User-Agent and keep request rates modest. Project Gutenberg
ebooks are generally public domain in the United States only; copyright varies
by country.
"""
from __future__ import annotations

import gzip
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "Eva Book Scout/0.1 (contact@example.invalid)"

OL_BASE = "https://openlibrary.org"
OL_SEARCH_URL = "https://openlibrary.org/search.json"
OL_AUTHORS_SEARCH_URL = "https://openlibrary.org/search/authors.json"
COVERS_ID_BASE = "https://covers.openlibrary.org/b/id/"
COVERS_AUTHOR_BASE = "https://covers.openlibrary.org/a/olid/"
GUTENDEX_BOOKS_URL = "https://gutendex.com/books/"
GUTENBERG_EBOOK_BASE = "https://www.gutenberg.org/ebooks/"
ARCHIVE_DETAILS_BASE = "https://archive.org/details/"

MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_LIMIT = 25
DEFAULT_LIMIT = 10
MAX_QUERY_CHARS = 256

# Projection accepted by Open Library search.json (verified live 2027-01-02).
OL_SEARCH_FIELDS = (
    "key",
    "title",
    "author_name",
    "first_publish_year",
    "isbn",
    "cover_i",
    "publisher",
    "subject",
    "language",
    "edition_count",
    "ia",
)

SEARCH_ISBN_MAX = 5
SEARCH_SUBJECTS_MAX = 5
DETAIL_SUBJECTS_MAX = 15
DETAIL_ISBN_MAX = 10
DETAIL_LINKS_MAX = 5
DETAIL_EDITIONS_FETCH = 10
DETAIL_EDITIONS_MAX = 5
AUTHOR_RESOLVE_MAX = 3
AUTHOR_ALT_NAMES_MAX = 10
AUTHOR_SUBJECTS_MAX = 5
AUTHOR_WORKS_MAX = 10
DESCRIPTION_MAX_CHARS = 1200
BIO_MAX_CHARS = 1200
GUTENDEX_PAGE_SIZE = 32

SOURCES = ("all", "openlibrary", "gutenberg")

OL_ATTRIBUTION = (
    "Open Library — https://openlibrary.org (community-edited catalogue; see "
    "https://openlibrary.org/developers/api for API usage notes)"
)
GUTENBERG_ATTRIBUTION = (
    "Project Gutenberg — https://www.gutenberg.org (public domain in the United "
    "States; copyright laws vary by country — check the ebook page before reuse)"
)

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 15,
    "default_search_limit": DEFAULT_LIMIT,
}

# Open Library identifiers.
WORK_ID_RE = re.compile(r"^OL[0-9]+W$")
AUTHOR_ID_RE = re.compile(r"^OL[0-9]+A$")
# Project Gutenberg numeric ebook ids (1-7 digits, no leading zero).
GUTENBERG_ID_RE = re.compile(r"^[1-9][0-9]{0,6}$")
YEAR_RE = re.compile(r"(?<![0-9])(1[0-9]{3}|20[0-9]{2})(?![0-9])")

Fetcher = Callable[[str, dict[str, str]], Any]


class BookError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


# -- small normalizers -------------------------------------------------------


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _clean_text(value: Any) -> str | None:
    """Normalize prose while keeping paragraph breaks (descriptions, bios)."""
    if value is None:
        return None
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    lines = [" ".join(line.split()) for line in text.split("\n")]
    text = "\n".join(lines).strip()
    return text or None


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _int_or_none(value: Any) -> int | None:
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _string_list(value: Any, cap: int | None = None) -> list[str]:
    """Normalize a list of strings (optionally capped), de-duplicated in order."""
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else [value]
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = _clean(item)
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
        if cap is not None and len(out) >= cap:
            break
    return out


def _shorten(value: Any, limit: int) -> tuple[str | None, bool, int]:
    # Open Library sometimes wraps prose as {type: "/type/text", value: "..."}.
    if isinstance(value, dict):
        value = value.get("value")
    text = _clean_text(value)
    if not text:
        return None, False, 0
    total = len(text)
    if total <= limit:
        return text, False, total
    return text[: limit - 1].rstrip() + "…", True, total


def _https_url(value: Any) -> str | None:
    """Return an https URL (upgrading protocol-relative URLs), else None."""
    text = _clean(value)
    if not text:
        return None
    if text.startswith("//"):
        text = "https:" + text
    if text.lower().startswith("https://"):
        return text
    return None


def _web_url(value: Any) -> str | None:
    """Return an http(s) link for data fields, else None."""
    text = _clean(value)
    if not text:
        return None
    if text.startswith("//"):
        return "https:" + text
    if text.lower().startswith(("https://", "http://")):
        return text
    return None


# -- identifier validation ---------------------------------------------------


def normalize_work_key(raw: Any) -> str:
    """Validate an Open Library work key and return ``/works/OL…W``."""
    text = "" if raw is None else str(raw).strip()
    if text.lower().startswith(OL_BASE + "/"):
        text = text[len(OL_BASE):]
    if text.startswith("/"):
        text = text[1:]
    if text.startswith("works/"):
        text = text[len("works/"):]
    if not WORK_ID_RE.match(text):
        raise BookError(
            "id must be an Open Library work key like /works/OL893414W "
            "(or OL893414W).",
            reason="invalid_id",
        )
    return "/works/" + text


def normalize_author_key(raw: Any) -> str:
    """Validate an Open Library author key and return ``/authors/OL…A``."""
    text = "" if raw is None else str(raw).strip()
    if text.lower().startswith(OL_BASE + "/"):
        text = text[len(OL_BASE):]
    if text.startswith("/"):
        text = text[1:]
    if text.startswith("authors/"):
        text = text[len("authors/"):]
    if not AUTHOR_ID_RE.match(text):
        raise BookError(
            "author_id must be an Open Library author key like /authors/OL79034A "
            "(or OL79034A).",
            reason="invalid_id",
        )
    return "/authors/" + text


def normalize_gutenberg_id(raw: Any) -> str:
    """Validate a Project Gutenberg ebook number (digits only)."""
    text = "" if raw is None else str(raw).strip()
    if not GUTENBERG_ID_RE.match(text):
        raise BookError(
            "id must be a Project Gutenberg ebook number (digits only, e.g. 1342).",
            reason="invalid_id",
        )
    return text


# -- Open Library normalization ----------------------------------------------


def _pick_ia(values: list[str]) -> str | None:
    """Prefer a real Internet Archive scan over an ``isbn_…`` placeholder."""
    for item in values:
        if not item.lower().startswith("isbn_"):
            return item
    return values[0] if values else None


def normalize_ol_hit(doc: Any) -> dict[str, Any]:
    """Normalize one Open Library search hit."""
    key = _clean(_as_dict(doc).get("key"))
    isbns = _string_list(_as_dict(doc).get("isbn"))
    subjects = _string_list(_as_dict(doc).get("subject"))
    languages = _string_list(_as_dict(doc).get("language"))
    ia = _string_list(_as_dict(doc).get("ia"))
    cover_id = _int_or_none(_as_dict(doc).get("cover_i"))
    archive_id = _pick_ia(ia)
    return {
        "source": "openlibrary",
        "id": key,
        "key": key,
        "title": _clean(_as_dict(doc).get("title")),
        "authors": _string_list(_as_dict(doc).get("author_name")),
        "year": _int_or_none(_as_dict(doc).get("first_publish_year")),
        "isbn": isbns[:SEARCH_ISBN_MAX],
        "isbn_total": len(isbns),
        "subjects": subjects[:SEARCH_SUBJECTS_MAX],
        "subjects_total": len(subjects),
        "language": languages[0] if languages else None,
        "languages": languages,
        "cover_url": f"{COVERS_ID_BASE}{cover_id}-M.jpg" if cover_id else None,
        "read_url": f"{ARCHIVE_DETAILS_BASE}{archive_id}" if archive_id else None,
        "editions": _int_or_none(_as_dict(doc).get("edition_count")),
        "source_url": f"{OL_BASE}{key}" if key else None,
    }


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _edition_language(entry: dict[str, Any]) -> list[str]:
    langs = entry.get("languages")
    if not isinstance(langs, list):
        return []
    out: list[str] = []
    for item in langs:
        if isinstance(item, dict):
            code = _clean(item.get("key"))
            if code:
                out.append(code.rsplit("/", 1)[-1])
        else:
            code = _clean(item)
            if code:
                out.append(code)
    return _string_list(out)


def normalize_ol_edition(entry: Any) -> dict[str, Any] | None:
    """Normalize one edition entry from ``/works/{key}/editions.json``."""
    item = _as_dict(entry)
    key = _clean(item.get("key"))
    if not key:
        return None
    isbns = _string_list(item.get("isbn_13")) + _string_list(item.get("isbn_10"))
    covers = item.get("covers") if isinstance(item.get("covers"), list) else []
    cover_id = next(
        (cid for cid in (_int_or_none(value) for value in covers) if cid), None
    )
    languages = _edition_language(item)
    return {
        "key": key,
        "title": _clean(item.get("title")),
        "publishers": _string_list(item.get("publishers"), 3),
        "publish_date": _clean(item.get("publish_date")),
        "number_of_pages": _int_or_none(item.get("number_of_pages")),
        "isbn": isbns[:3],
        "cover_url": f"{COVERS_ID_BASE}{cover_id}-M.jpg" if cover_id else None,
        "language": languages[0] if languages else None,
    }


def _first_publish_year(work: dict[str, Any], editions: list[dict[str, Any]]) -> int | None:
    """Work-level year if present, else the earliest year in sampled editions.

    Open Library work records sampled live on 2027-01-02 carried no
    ``first_publish_year`` field (search hits do), so this falls back to the
    earliest 4-digit year found in the sampled edition ``publish_date`` values.
    Showing an edition-derived year is therefore a lower bound over that sample,
    not a guaranteed first edition.
    """
    explicit = _int_or_none(work.get("first_publish_year"))
    if explicit is not None:
        return explicit
    years: list[int] = []
    for edition in editions:
        text = _clean(_as_dict(edition).get("publish_date"))
        if not text:
            continue
        for match in YEAR_RE.findall(text):
            years.append(int(match))
    return min(years) if years else None


def normalize_ol_work(
    work: Any,
    edition_entries: list[Any],
    edition_count: int | None,
    authors_detail: list[dict[str, Any]],
    author_count: int,
) -> dict[str, Any]:
    """Normalize an Open Library work plus its sampled editions and authors."""
    record = _as_dict(work)
    key = _clean(record.get("key"))
    description, cut, chars = _shorten(record.get("description"), DESCRIPTION_MAX_CHARS)
    subjects = _string_list(record.get("subjects"))
    covers = record.get("covers") if isinstance(record.get("covers"), list) else []
    cover_id = next(
        (cid for cid in (_int_or_none(value) for value in covers) if cid), None
    )
    publishers: list[str] = []
    isbns: list[str] = []
    languages: list[str] = []
    for entry in edition_entries:
        item = _as_dict(entry)
        publishers.extend(_string_list(item.get("publishers")))
        isbns.extend(_string_list(item.get("isbn_13")))
        isbns.extend(_string_list(item.get("isbn_10")))
        languages.extend(_edition_language(item))
    publishers = _string_list(publishers)
    isbns = _string_list(isbns)
    languages = _string_list(languages)
    editions = [
        edition
        for edition in (normalize_ol_edition(entry) for entry in edition_entries)
        if edition
    ][:DETAIL_EDITIONS_MAX]
    links = [
        {"title": _clean(_as_dict(item).get("title")), "url": _web_url(_as_dict(item).get("url"))}
        for item in (record.get("links") if isinstance(record.get("links"), list) else [])
        if isinstance(item, dict)
    ]
    links = [link for link in links if link["url"]][:DETAIL_LINKS_MAX]
    all_links = record.get("links") if isinstance(record.get("links"), list) else []
    author_names = [row["name"] for row in authors_detail if row.get("name")]
    return {
        "source": "openlibrary",
        "id": key,
        "key": key,
        "title": _clean(record.get("title")),
        "authors": author_names,
        "authors_detail": authors_detail,
        "authors_total": author_count,
        "first_publish_year": _first_publish_year(record, edition_entries),
        "description": description,
        "description_truncated": cut,
        "description_chars": chars,
        "subjects": subjects[:DETAIL_SUBJECTS_MAX],
        "subjects_total": len(subjects),
        "publishers": publishers[:5],
        "publishers_total": len(publishers),
        "isbn": isbns[:DETAIL_ISBN_MAX],
        "isbn_total": len(isbns),
        "edition_count": edition_count,
        "editions": editions,
        "language": languages[0] if languages else None,
        "languages": languages[:5],
        "cover_url": f"{COVERS_ID_BASE}{cover_id}-M.jpg" if cover_id else None,
        "read_url": None,
        "links": links,
        "links_total": len(all_links),
        "source_url": f"{OL_BASE}{key}" if key else None,
        "attribution": OL_ATTRIBUTION,
    }


def normalize_author_hit(doc: Any) -> dict[str, Any] | None:
    """Normalize one ``/search/authors.json`` hit."""
    item = _as_dict(doc)
    raw_key = _clean(item.get("key")) or _clean(item.get("_root_"))
    if not raw_key:
        return None
    bare = raw_key.rsplit("/", 1)[-1]
    if not AUTHOR_ID_RE.match(bare):
        return None
    key = "/authors/" + bare
    photos = item.get("photos") if isinstance(item.get("photos"), list) else []
    has_photo = any((_int_or_none(value) or 0) > 0 for value in photos)
    return {
        "source": "openlibrary",
        "id": key,
        "key": key,
        "name": _clean(item.get("name")),
        "birth_date": _clean(item.get("birth_date")),
        "death_date": _clean(item.get("death_date")),
        "top_subjects": _string_list(item.get("top_subjects"), AUTHOR_SUBJECTS_MAX),
        "top_work": _clean(item.get("top_work")),
        "work_count": _int_or_none(item.get("work_count")),
        "photo_url": f"{COVERS_AUTHOR_BASE}{bare}-M.jpg" if has_photo else None,
        "source_url": f"{OL_BASE}{key}",
    }


def normalize_ol_author(
    author: Any,
    works_payload: Any,
    include_works: bool,
    *,
    works_cap: int = AUTHOR_WORKS_MAX,
) -> dict[str, Any]:
    """Normalize an Open Library author record plus sampled works."""
    record = _as_dict(author)
    bare = _clean(record.get("key")) or _clean(record.get("_root_")) or ""
    bare = bare.rsplit("/", 1)[-1]
    key = "/authors/" + bare if bare else None
    bio, bio_cut, bio_chars = _shorten(record.get("bio"), BIO_MAX_CHARS)
    photos = record.get("photos") if isinstance(record.get("photos"), list) else []
    has_photo = any((_int_or_none(value) or 0) > 0 for value in photos)
    links = [
        {"title": _clean(_as_dict(item).get("title")), "url": _web_url(_as_dict(item).get("url"))}
        for item in (record.get("links") if isinstance(record.get("links"), list) else [])
        if isinstance(item, dict)
    ]
    links = [link for link in links if link["url"]][:DETAIL_LINKS_MAX]
    all_links = record.get("links") if isinstance(record.get("links"), list) else []
    all_alt_names = (
        record.get("alternate_names")
        if isinstance(record.get("alternate_names"), list)
        else []
    )
    works: list[dict[str, Any]] = []
    works_total: int | None = None
    if include_works:
        payload = _as_dict(works_payload)
        entries = payload.get("entries") if isinstance(payload.get("entries"), list) else []
        works_total = _int_or_none(payload.get("size"))
        for entry in entries[:works_cap]:
            item = _as_dict(entry)
            work_key = _clean(item.get("key"))
            if not work_key:
                continue
            works.append(
                {
                    "key": work_key,
                    "id": work_key,
                    "title": _clean(item.get("title")),
                }
            )
    return {
        "source": "openlibrary",
        "id": key,
        "key": key,
        "name": _clean(record.get("name")),
        "personal_name": _clean(record.get("personal_name")),
        "role": _clean(record.get("title")),
        "bio": bio,
        "bio_truncated": bio_cut,
        "bio_chars": bio_chars,
        "birth_date": _clean(record.get("birth_date")),
        "death_date": _clean(record.get("death_date")),
        "alternate_names": _string_list(record.get("alternate_names"), AUTHOR_ALT_NAMES_MAX),
        "alternate_names_total": len(all_alt_names),
        "photo_url": f"{COVERS_AUTHOR_BASE}{bare}-M.jpg" if has_photo and bare else None,
        "links": links,
        "links_total": len(all_links),
        "work_count": works_total,
        "works_top": works,
        "source_url": f"{OL_BASE}{key}" if key else None,
        "attribution": OL_ATTRIBUTION,
    }


# -- Gutendex normalization --------------------------------------------------


def _pick_read_url(formats: dict[str, Any]) -> str | None:
    """Prefer HTML, then EPUB, then plain text from a Gutendex formats map."""
    for mime in ("text/html", "application/epub+zip", "text/plain; charset=utf-8"):
        value = _https_url(formats.get(mime))
        if value:
            return value
    # Fall back to prefix matches (e.g. "text/html; charset=utf-8").
    for prefix in ("text/html", "application/epub+zip", "text/plain"):
        for mime in sorted(formats):
            if isinstance(mime, str) and mime.startswith(prefix):
                value = _https_url(formats.get(mime))
                if value:
                    return value
    return None


def normalize_gutendex_book(book: Any, *, detail: bool = False) -> dict[str, Any]:
    """Normalize one Gutendex book (search hit or detail)."""
    record = _as_dict(book)
    raw_id = _int_or_none(record.get("id"))
    gid = str(raw_id) if raw_id is not None else None
    authors = _string_list(
        [
            _as_dict(item).get("name")
            for item in (record.get("authors") if isinstance(record.get("authors"), list) else [])
        ]
    )
    languages = _string_list(record.get("languages"))
    subjects = _string_list(record.get("subjects"))
    formats = {
        mime: url
        for mime, url in (
            (str(key), _https_url(value))
            for key, value in _as_dict(record.get("formats")).items()
        )
        if url
    }
    result: dict[str, Any] = {
        "source": "gutenberg",
        "id": gid,
        "key": gid,
        "title": _clean(record.get("title")),
        "authors": authors,
        "year": None,
        "isbn": [],
        "isbn_total": 0,
        "subjects": subjects[:SEARCH_SUBJECTS_MAX],
        "subjects_total": len(subjects),
        "language": languages[0] if languages else None,
        "languages": languages,
        "cover_url": _https_url(_as_dict(record.get("formats")).get("image/jpeg")),
        "read_url": _pick_read_url(formats),
        "editions": None,
        "source_url": f"{GUTENBERG_EBOOK_BASE}{gid}" if gid else None,
    }
    if not detail:
        return result

    summaries = _string_list(record.get("summaries"))
    description, cut, chars = _shorten(
        summaries[0] if summaries else None, DESCRIPTION_MAX_CHARS
    )
    bookshelves = _string_list(record.get("bookshelves"))
    translators = _string_list(
        [
            _as_dict(item).get("name")
            for item in (record.get("translators") if isinstance(record.get("translators"), list) else [])
        ]
    )
    authors_detail = [
        {
            "name": _clean(_as_dict(item).get("name")),
            "birth_year": _int_or_none(_as_dict(item).get("birth_year")),
            "death_year": _int_or_none(_as_dict(item).get("death_year")),
        }
        for item in (record.get("authors") if isinstance(record.get("authors"), list) else [])
        if isinstance(item, dict)
    ]
    copyright_value = record.get("copyright")
    result.update(
        {
            "authors": _clean_author_names(authors_detail),
            "authors_detail": authors_detail,
            "description": description,
            "description_truncated": cut,
            "description_chars": chars,
            "summaries_total": len(summaries),
            "bookshelves": bookshelves[:10],
            "bookshelves_total": len(bookshelves),
            "translators": translators,
            "formats": formats,
            "copyright": copyright_value if isinstance(copyright_value, bool) else None,
            "media_type": _clean(record.get("media_type")),
            "download_count": _int_or_none(record.get("download_count")),
            "attribution": GUTENBERG_ATTRIBUTION,
        }
    )
    return result


def _clean_author_names(rows: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for row in rows:
        name = row.get("name")
        if name and name not in out:
            out.append(name)
    return out


# -- HTTP store --------------------------------------------------------------


def _decode_json(body: bytes) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise BookError(
                "Upstream sent an unreadable gzip response.",
                reason="bad_upstream_response",
            ) from exc
    if len(body) > MAX_BODY_BYTES:
        raise BookError("Response too large.", reason="too_large")
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise BookError(
            "Upstream response was not valid JSON.", reason="bad_upstream_response"
        ) from exc


class BookStore:
    def __init__(self, services: Any, *, fetcher: Fetcher | None = None) -> None:
        self._services = services
        self._fetcher = fetcher
        self._settings = self._read_settings()

    # -- settings -------------------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULTS.items():
            try:
                value = settings.get(key, default)
            except Exception:
                continue
            if value is not None:
                out[key] = value
        return out

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw = _num(self._settings.get(key))
        if raw is None or not float(raw).is_integer():
            return default
        return max(low, min(high, int(raw)))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 15, 1, 120))

    def _default_search_limit(self) -> int:
        return self._int_setting("default_search_limit", DEFAULT_LIMIT, 1, MAX_LIMIT)

    # -- HTTP -----------------------------------------------------------------

    def _fetch_json(self, source: str, url: str) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                return self._fetcher(url, dict(headers))
            except BookError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise BookError(
                    f"{source}: request failed ({type(exc).__name__})",
                    reason="network",
                ) from exc
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise BookError(f"{source}: response too large", reason="too_large")
                return _decode_json(body)
        except BookError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            if code == 404:
                raise BookError(f"{source}: not found (HTTP 404)", reason="not_found") from exc
            raise BookError(f"{source}: HTTP {code}", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise BookError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise BookError(
                f"{source}: response was not valid JSON",
                reason="bad_upstream_response",
            ) from exc

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "book-scout",
            "version": VERSION,
            "keyless": True,
            "sources": {
                "openlibrary_search": {
                    "name": "Open Library Search API",
                    "endpoint": OL_SEARCH_URL,
                    "method": "GET",
                    "params": ["q", "limit", "fields"],
                    "fields": list(OL_SEARCH_FIELDS),
                },
                "openlibrary_work": {
                    "name": "Open Library Work API",
                    "endpoint": f"{OL_BASE}{{key}}.json",
                    "method": "GET",
                },
                "openlibrary_editions": {
                    "name": "Open Library Editions API",
                    "endpoint": f"{OL_BASE}{{key}}/editions.json",
                    "method": "GET",
                    "params": ["limit"],
                },
                "openlibrary_author": {
                    "name": "Open Library Author API",
                    "endpoint": f"{OL_BASE}/authors/{{author_id}}.json",
                    "method": "GET",
                },
                "openlibrary_author_search": {
                    "name": "Open Library Author Search",
                    "endpoint": OL_AUTHORS_SEARCH_URL,
                    "method": "GET",
                    "params": ["q", "limit"],
                },
                "openlibrary_author_works": {
                    "name": "Open Library Author Works",
                    "endpoint": f"{OL_BASE}/authors/{{author_id}}/works.json",
                    "method": "GET",
                    "params": ["limit"],
                },
                "openlibrary_covers": {
                    "by_id": f"{COVERS_ID_BASE}{{cover_id}}-M.jpg",
                    "by_author": f"{COVERS_AUTHOR_BASE}{{author_id}}-M.jpg",
                },
                "gutenberg_search": {
                    "name": "Gutendex — Project Gutenberg catalogue API",
                    "endpoint": GUTENDEX_BOOKS_URL,
                    "method": "GET",
                    "params": ["search", "languages", "page"],
                },
                "gutenberg_book": {
                    "name": "Gutendex single book",
                    "endpoint": f"{GUTENDEX_BOOKS_URL}{{id}}/",
                    "method": "GET",
                },
                "gutenberg_page": f"{GUTENBERG_EBOOK_BASE}{{id}}",
            },
            "limits": {
                "search_limit_max": MAX_LIMIT,
                "default_search_limit": self._default_search_limit(),
                "query_max_chars": MAX_QUERY_CHARS,
                "response_bytes_max": MAX_BODY_BYTES,
                "search_isbn_max": SEARCH_ISBN_MAX,
                "search_subjects_max": SEARCH_SUBJECTS_MAX,
                "detail_subjects_max": DETAIL_SUBJECTS_MAX,
                "detail_isbn_max": DETAIL_ISBN_MAX,
                "detail_editions_fetch": DETAIL_EDITIONS_FETCH,
                "detail_editions_max": DETAIL_EDITIONS_MAX,
                "detail_links_max": DETAIL_LINKS_MAX,
                "author_resolve_max": AUTHOR_RESOLVE_MAX,
                "author_alt_names_max": AUTHOR_ALT_NAMES_MAX,
                "author_subjects_max": AUTHOR_SUBJECTS_MAX,
                "author_works_max": AUTHOR_WORKS_MAX,
                "description_max_chars": DESCRIPTION_MAX_CHARS,
                "bio_max_chars": BIO_MAX_CHARS,
                "gutenberg_page_size": GUTENDEX_PAGE_SIZE,
                "gutenberg_language_filter": "en",
            },
            "settings": {
                "request_timeout_seconds": self._timeout(),
                "default_search_limit": self._default_search_limit(),
            },
            "timeout_seconds": self._timeout(),
            "attribution": {
                "openlibrary": OL_ATTRIBUTION,
                "gutenberg": GUTENBERG_ATTRIBUTION,
            },
            "caveats": [
                "Open Library is a community-edited catalogue: titles, authors, subjects, covers, ISBNs and descriptions can be incomplete, duplicated or wrong.",
                "Open Library search totals are estimates from its search engine and can change between queries.",
                "Gutendex is a third-party JSON API over Project Gutenberg, not an official Project Gutenberg service; its availability and latency vary and uncached requests were very slow when probed live on 2027-01-02, so calls can time out.",
                "Gutendex queries are filtered to English (languages=en); non-English Project Gutenberg ebooks are not returned.",
                "Gutendex book records carry no publish year, ISBN, publisher or edition count; use source=openlibrary for those fields.",
                "Project Gutenberg ebooks are generally public domain in the United States only; copyright laws differ by country — check the ebook page before redistributing or reusing text.",
                "Cover and read URLs are third-party links (covers.openlibrary.org, archive.org, gutenberg.org) that the plugin returns but never fetches or validates during a call.",
                "Open Library asks API clients to identify themselves with a descriptive User-Agent and keep request rates modest (about 1 request/second unidentified, 3/second with a contact email); this plugin caches nothing and makes one request per source per call.",
            ],
            "notes": [
                "Live probe 2027-01-02: GET https://openlibrary.org/search.json?q=dune&fields=... returned {numFound, docs[]} with key, title, author_name, first_publish_year, isbn, cover_i, publisher, subject, language, edition_count, ia.",
                "Live probe 2027-01-02: GET https://openlibrary.org/works/OL893414W.json returned {key, title, authors: [{author: {key}}], description, subjects, covers, links, ...}; /works/OL893414W/editions.json returned {entries: [...], size, links}.",
                "Live probe 2027-01-02: GET https://openlibrary.org/authors/OL79034A.json returned {key, name, bio, birth_date, death_date, photos, ...}; /search/authors.json returned {numFound, docs: [{key, name, work_count, top_work, top_subjects}]}.",
                "Live probe 2027-01-02: GET https://gutendex.com/books/?search=pride&languages=en&page=1 returned {count, next, previous, results: [{id, title, authors, summaries, subjects, bookshelves, languages, copyright, media_type, formats, download_count}]}; /books/1342/ returned a single book object of the same shape.",
                "Gutendex canonical URLs use a trailing slash (/books/, /books/{id}/); /books answered HTTP 301 to /books/ when probed.",
                "No API key, account, telemetry, subprocesses or local files; calls contact only openlibrary.org, covers.openlibrary.org, archive.org and gutendex.com over HTTPS.",
            ],
        }

    # -- search ---------------------------------------------------------------

    def _search_openlibrary(self, text: str, limit: int) -> tuple[list[dict[str, Any]], int]:
        params = {"q": text, "limit": limit, "fields": ",".join(OL_SEARCH_FIELDS)}
        url = f"{OL_SEARCH_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("openlibrary search", url)
        if not isinstance(payload, dict):
            raise BookError(
                "openlibrary search: unexpected response format",
                reason="bad_upstream_response",
            )
        docs = payload.get("docs")
        if not isinstance(docs, list):
            raise BookError(
                "openlibrary search: response did not include a docs list",
                reason="bad_upstream_response",
            )
        results = [normalize_ol_hit(doc) for doc in docs if isinstance(doc, dict)]
        total = _int_or_none(payload.get("numFound"))
        if total is None:
            total = _int_or_none(payload.get("num_found"))
        return results[:limit], total if total is not None else len(results)

    def _search_gutenberg(self, text: str, limit: int) -> tuple[list[dict[str, Any]], int]:
        params = {"search": text, "languages": "en", "page": 1}
        url = f"{GUTENDEX_BOOKS_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("gutenberg search", url)
        if not isinstance(payload, dict):
            raise BookError(
                "gutenberg search: unexpected response format",
                reason="bad_upstream_response",
            )
        books = payload.get("results")
        if not isinstance(books, list):
            raise BookError(
                "gutenberg search: response did not include a results list",
                reason="bad_upstream_response",
            )
        results = [normalize_gutendex_book(book) for book in books if isinstance(book, dict)]
        total = _int_or_none(payload.get("count"))
        return results[:limit], total if total is not None else len(results)

    def search(
        self, query: Any, *, limit: Any = None, source: Any = "all"
    ) -> dict[str, Any]:
        text = _clean(query)
        if not text:
            raise BookError("Search query must not be empty.", reason="invalid_query")
        if len(text) > MAX_QUERY_CHARS:
            raise BookError(
                f"Search query is too long (max {MAX_QUERY_CHARS} characters).",
                reason="invalid_query",
            )
        which = (_clean(source) or "all").lower()
        if which not in SOURCES:
            raise BookError(
                f"source must be one of {', '.join(SOURCES)}.", reason="invalid_source"
            )
        if limit is None:
            page_size = self._default_search_limit()
        else:
            size_num = _int_or_none(limit)
            page_size = (
                self._default_search_limit()
                if size_num is None
                else max(1, min(MAX_LIMIT, size_num))
            )

        counts: dict[str, int] = {}
        errors: list[dict[str, str]] = []
        groups: list[list[dict[str, Any]]] = []
        first_error: BookError | None = None

        if which == "openlibrary":
            rows, total = self._search_openlibrary(text, page_size)
            counts["openlibrary"] = total
            results = rows[:page_size]
        elif which == "gutenberg":
            rows, total = self._search_gutenberg(text, page_size)
            counts["gutenberg"] = total
            results = rows[:page_size]
        else:
            for name in ("openlibrary", "gutenberg"):
                try:
                    if name == "openlibrary":
                        rows, total = self._search_openlibrary(text, page_size)
                    else:
                        rows, total = self._search_gutenberg(text, page_size)
                except BookError as exc:
                    errors.append(
                        {"source": name, "reason": exc.reason, "message": str(exc)}
                    )
                    if first_error is None:
                        first_error = exc
                    continue
                counts[name] = total
                groups.append(rows)
            if not groups and first_error is not None:
                raise first_error
            results = _merge_round_robin(groups)[:page_size]

        attribution = "; ".join(
            note
            for name, note in (
                ("openlibrary", OL_ATTRIBUTION),
                ("gutenberg", GUTENBERG_ATTRIBUTION),
            )
            if name in counts or which == name
        )
        return {
            "ok": True,
            "query": text,
            "source": which,
            "limit": page_size,
            "count": sum(counts.values()),
            "counts": counts,
            "returned": len(results),
            "results": results,
            "partial": bool(errors),
            "errors": errors,
            "attribution": attribution,
        }

    # -- detail ---------------------------------------------------------------

    def _detail_openlibrary(self, key: str) -> dict[str, Any]:
        try:
            work = self._fetch_json("openlibrary work", f"{OL_BASE}{key}.json")
        except BookError as exc:
            if exc.reason == "not_found":
                raise BookError(
                    f"Open Library work {key} was not found.", reason="not_found"
                ) from exc
            raise
        if not isinstance(work, dict):
            raise BookError(
                "openlibrary work: unexpected response format",
                reason="bad_upstream_response",
            )
        if not _clean(work.get("key")):
            raise BookError(
                "openlibrary work: response was missing a work key",
                reason="bad_upstream_response",
            )
        editions_url = f"{OL_BASE}{key}/editions.json?{urllib.parse.urlencode({'limit': DETAIL_EDITIONS_FETCH})}"
        editions_payload = self._fetch_json("openlibrary editions", editions_url)
        if not isinstance(editions_payload, dict):
            raise BookError(
                "openlibrary editions: unexpected response format",
                reason="bad_upstream_response",
            )
        entries = editions_payload.get("entries")
        if not isinstance(entries, list):
            raise BookError(
                "openlibrary editions: response did not include an entries list",
                reason="bad_upstream_response",
            )
        edition_count = _int_or_none(editions_payload.get("size"))
        authors_detail, author_count = self._resolve_ol_authors(work)
        return normalize_ol_work(work, entries, edition_count, authors_detail, author_count)

    def _resolve_ol_authors(
        self, work: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], int]:
        refs = work.get("authors")
        keys: list[str] = []
        if isinstance(refs, list):
            for ref in refs:
                item = _as_dict(ref)
                author = item.get("author") if isinstance(item.get("author"), dict) else None
                key = _clean((author or {}).get("key")) or _clean(item.get("key"))
                if key and key not in keys:
                    keys.append(key)
        rows: list[dict[str, Any]] = []
        for key in keys[:AUTHOR_RESOLVE_MAX]:
            row: dict[str, Any] = {
                "key": key,
                "name": None,
                "birth_date": None,
                "death_date": None,
            }
            try:
                author = self._fetch_json("openlibrary author", f"{OL_BASE}{key}.json")
                if isinstance(author, dict):
                    row["name"] = _clean(author.get("name"))
                    row["birth_date"] = _clean(author.get("birth_date"))
                    row["death_date"] = _clean(author.get("death_date"))
            except BookError:
                pass  # author enrichment is best-effort; keep the key
            rows.append(row)
        return rows, len(keys)

    def _detail_gutenberg(self, gid: str) -> dict[str, Any]:
        try:
            book = self._fetch_json("gutenberg book", f"{GUTENDEX_BOOKS_URL}{gid}/")
        except BookError as exc:
            if exc.reason == "not_found":
                raise BookError(
                    f"Project Gutenberg ebook {gid} was not found.", reason="not_found"
                ) from exc
            raise
        if not isinstance(book, dict):
            raise BookError(
                "gutenberg book: unexpected response format",
                reason="bad_upstream_response",
            )
        if _int_or_none(book.get("id")) is None:
            raise BookError(
                "gutenberg book: response was missing an id",
                reason="bad_upstream_response",
            )
        return normalize_gutendex_book(book, detail=True)

    def detail(self, raw_id: Any, *, source: Any = None) -> dict[str, Any]:
        text = "" if raw_id is None else str(raw_id).strip()
        hint = _clean(source)
        if hint is not None:
            hint = hint.lower()
            if hint not in ("openlibrary", "gutenberg"):
                raise BookError(
                    "source must be openlibrary or gutenberg.", reason="invalid_source"
                )
        if hint is None:
            hint = _detect_source(text)
        if hint == "openlibrary":
            return self._detail_openlibrary(normalize_work_key(text))
        return self._detail_gutenberg(normalize_gutenberg_id(text))

    # -- author ---------------------------------------------------------------

    def author(
        self,
        author_id: Any = None,
        *,
        query: Any = None,
        limit: Any = None,
        include_works: bool = True,
    ) -> dict[str, Any]:
        has_id = _clean(author_id) is not None
        has_query = _clean(query) is not None
        if has_id == has_query:
            raise BookError(
                "Provide exactly one of author_id or query.", reason="invalid_request"
            )
        if has_id:
            key = normalize_author_key(author_id)
            try:
                author = self._fetch_json("openlibrary author", f"{OL_BASE}{key}.json")
            except BookError as exc:
                if exc.reason == "not_found":
                    raise BookError(
                        f"Open Library author {key} was not found.", reason="not_found"
                    ) from exc
                raise
            if not isinstance(author, dict):
                raise BookError(
                    "openlibrary author: unexpected response format",
                    reason="bad_upstream_response",
                )
            works_payload: Any = None
            works_limit = AUTHOR_WORKS_MAX
            if include_works:
                if limit is None:
                    works_limit = AUTHOR_WORKS_MAX
                else:
                    size_num = _int_or_none(limit)
                    works_limit = (
                        AUTHOR_WORKS_MAX
                        if size_num is None
                        else max(1, min(MAX_LIMIT, size_num))
                    )
                works_url = f"{OL_BASE}{key}/works.json?{urllib.parse.urlencode({'limit': works_limit})}"
                works_payload = self._fetch_json("openlibrary author works", works_url)
            return normalize_ol_author(
                author, works_payload, include_works, works_cap=works_limit
            )

        text = _clean(query)
        if len(text) > MAX_QUERY_CHARS:
            raise BookError(
                f"Author query is too long (max {MAX_QUERY_CHARS} characters).",
                reason="invalid_query",
            )
        if limit is None:
            page_size = self._default_search_limit()
        else:
            size_num = _int_or_none(limit)
            page_size = (
                self._default_search_limit()
                if size_num is None
                else max(1, min(MAX_LIMIT, size_num))
            )
        url = f"{OL_AUTHORS_SEARCH_URL}?{urllib.parse.urlencode({'q': text, 'limit': page_size})}"
        payload = self._fetch_json("openlibrary author search", url)
        if not isinstance(payload, dict):
            raise BookError(
                "openlibrary author search: unexpected response format",
                reason="bad_upstream_response",
            )
        docs = payload.get("docs")
        if not isinstance(docs, list):
            raise BookError(
                "openlibrary author search: response did not include a docs list",
                reason="bad_upstream_response",
            )
        results = [
            row
            for row in (normalize_author_hit(doc) for doc in docs if isinstance(doc, dict))
            if row
        ]
        total = _int_or_none(payload.get("numFound"))
        return {
            "ok": True,
            "query": text,
            "limit": page_size,
            "count": total if total is not None else len(results),
            "returned": len(results),
            "results": results,
            "attribution": OL_ATTRIBUTION,
        }


def _detect_source(text: str) -> str:
    """Infer the source from a bare id: work key or Gutenberg number."""
    candidate = text
    if candidate.lower().startswith(OL_BASE + "/"):
        candidate = candidate[len(OL_BASE):]
    stripped = candidate.strip("/")
    if stripped.startswith("works/") or WORK_ID_RE.match(stripped):
        return "openlibrary"
    if GUTENBERG_ID_RE.match(stripped):
        return "gutenberg"
    raise BookError(
        "id must be an Open Library work key (/works/OL…W) or a Project Gutenberg "
        "ebook number (e.g. 1342).",
        reason="invalid_id",
    )


def _merge_round_robin(groups: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Interleave results from several sources so no single source dominates."""
    out: list[dict[str, Any]] = []
    index = 0
    while True:
        added = False
        for group in groups:
            if index < len(group):
                out.append(group[index])
                added = True
        if not added:
            return out
        index += 1
