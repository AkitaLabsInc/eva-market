"""SQLite state for finance-news: sources, watchlist, cached items and poll cursor.

Everything lives in one file, ``finance-news.sqlite3``, under ``services.data_dir``
(``services.data_dir`` is created on demand). No other paths are written.

Time columns: ``items.published`` is second-precision UTC ISO 8601, ``items.first_seen``
is microsecond-precision UTC ISO 8601; numeric ``*_ts`` columns hold Unix epoch seconds
so comparisons stay correct regardless of how a cursor was formatted.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator, Sequence
from urllib.parse import urlparse

from . import news

DB_NAME = "finance-news.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL,
    canonical_url TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'user',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    last_polled_at TEXT,
    last_status TEXT,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    title_key TEXT NOT NULL,
    link TEXT NOT NULL DEFAULT '',
    canonical_link TEXT NOT NULL DEFAULT '',
    source_name TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source_id INTEGER,
    published TEXT NOT NULL,
    published_ts REAL NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    first_seen TEXT NOT NULL,
    first_seen_ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_items_title_key ON items(title_key);
CREATE INDEX IF NOT EXISTS idx_items_canonical_link ON items(canonical_link);
CREATE INDEX IF NOT EXISTS idx_items_published ON items(published_ts);
CREATE INDEX IF NOT EXISTS idx_items_first_seen ON items(first_seen_ts);
CREATE TABLE IF NOT EXISTS watch (
    term_key TEXT PRIMARY KEY,
    term TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def _utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


@contextmanager
def open_db(data_dir: object) -> Iterator[sqlite3.Connection]:
    """Open (creating and seeding on first use) the plugin database, commit, close."""
    directory = Path(data_dir)
    directory.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(directory / DB_NAME), timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.executescript(SCHEMA)
        _seed_defaults(conn)
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _seed_defaults(conn: sqlite3.Connection) -> None:
    """Register the curated official feeds once, on a database's very first use."""
    if conn.execute("SELECT 1 FROM meta WHERE key = 'seeded'").fetchone():
        return
    now_iso = news.iso_utc(news.utcnow())
    for entry in news.DEFAULT_SOURCES:
        conn.execute(
            "INSERT OR IGNORE INTO sources "
            "(url, canonical_url, name, kind, enabled, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                entry["url"],
                news.canonical_link(entry["url"]),
                entry["name"],
                entry["kind"],
                1 if entry["enabled"] else 0,
                now_iso,
            ),
        )
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('seeded', '1')")


# ── meta ───────────────────────────────────────────────────────────────────────


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row is not None else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, str(value)))


# ── sources ────────────────────────────────────────────────────────────────────


def _source_row(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "url": row["url"],
        "kind": row["kind"],
        "enabled": bool(row["enabled"]),
        "last_polled_at": row["last_polled_at"],
        "last_status": row["last_status"],
        "last_error": row["last_error"],
    }


def list_sources(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT * FROM sources ORDER BY id").fetchall()
    return [_source_row(row) for row in rows]


def _get_source_row(conn: sqlite3.Connection, ident: object) -> sqlite3.Row | None:
    """Resolve a source by numeric id, canonical URL, exact name, or unique name part."""
    text = str(ident or "").strip()
    if not text:
        return None
    if text.isdigit():
        row = conn.execute("SELECT * FROM sources WHERE id = ?", (int(text),)).fetchone()
        if row is not None:
            return row
    canonical = news.canonical_link(text)
    if canonical:
        row = conn.execute("SELECT * FROM sources WHERE canonical_url = ?", (canonical,)).fetchone()
        if row is not None:
            return row
    row = conn.execute("SELECT * FROM sources WHERE lower(name) = lower(?)", (text,)).fetchone()
    if row is not None:
        return row
    rows = conn.execute(
        "SELECT * FROM sources WHERE lower(name) LIKE lower(?)", (f"%{text}%",)
    ).fetchall()
    if len(rows) == 1:
        return rows[0]
    return None


def find_source(conn: sqlite3.Connection, ident: object) -> dict | None:
    row = _get_source_row(conn, ident)
    return _source_row(row) if row is not None else None


def add_source(
    conn: sqlite3.Connection,
    url: str,
    *,
    name: str | None = None,
    kind: str | None = None,
) -> dict:
    clean_url = news.validate_feed_url(url)
    clean_kind = str(kind or "user").strip().lower()
    if clean_kind not in news.SOURCE_KINDS:
        raise ValueError("kind must be one of: " + ", ".join(news.SOURCE_KINDS) + ".")
    canonical = news.canonical_link(clean_url)
    if conn.execute("SELECT 1 FROM sources WHERE canonical_url = ?", (canonical,)).fetchone():
        raise ValueError("That feed URL is already registered.")
    clean_name = " ".join(str(name or "").split())[:80]
    if not clean_name:
        clean_name = (urlparse(clean_url).hostname or clean_url).lower()
        if clean_name.startswith("www."):
            clean_name = clean_name[4:]
    if conn.execute("SELECT 1 FROM sources WHERE lower(name) = lower(?)", (clean_name,)).fetchone():
        raise ValueError("A source with that name already exists.")
    cursor = conn.execute(
        "INSERT INTO sources (url, canonical_url, name, kind, enabled, created_at) VALUES (?, ?, ?, ?, 1, ?)",
        (clean_url, canonical, clean_name, clean_kind, news.iso_utc(news.utcnow())),
    )
    row = conn.execute("SELECT * FROM sources WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return _source_row(row)


def remove_source(conn: sqlite3.Connection, ident: object) -> dict | None:
    row = _get_source_row(conn, ident)
    if row is None:
        return None
    conn.execute("DELETE FROM sources WHERE id = ?", (row["id"],))
    return _source_row(row)


def set_enabled(conn: sqlite3.Connection, ident: object, enabled: bool) -> dict | None:
    row = _get_source_row(conn, ident)
    if row is None:
        return None
    conn.execute("UPDATE sources SET enabled = ? WHERE id = ?", (1 if enabled else 0, row["id"]))
    row = conn.execute("SELECT * FROM sources WHERE id = ?", (row["id"],)).fetchone()
    return _source_row(row)


def mark_source(
    conn: sqlite3.Connection,
    source_id: int,
    polled_at: str,
    status: str,
    error: str = "",
) -> None:
    conn.execute(
        "UPDATE sources SET last_polled_at = ?, last_status = ?, last_error = ? WHERE id = ?",
        (polled_at, status, (error or "")[:300] or None, source_id),
    )


# ── watchlist ──────────────────────────────────────────────────────────────────


def _clean_term(raw: object) -> str:
    return " ".join(str(raw or "").split())[:64].strip()


def list_watch(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute("SELECT term FROM watch ORDER BY rowid").fetchall()
    return [str(row["term"]) for row in rows]


def add_watch(conn: sqlite3.Connection, terms: Iterable[object]) -> dict:
    existing = {str(row["term_key"]) for row in conn.execute("SELECT term_key FROM watch")}
    added: list[str] = []
    skipped: list[str] = []
    now_iso = news.iso_utc(news.utcnow())
    for raw in terms:
        term = _clean_term(raw)
        if not term:
            continue
        key = term.casefold()
        if key in existing:
            skipped.append(term)
            continue
        conn.execute(
            "INSERT INTO watch (term_key, term, created_at) VALUES (?, ?, ?)",
            (key, term, now_iso),
        )
        existing.add(key)
        added.append(term)
    return {"added": added, "skipped": skipped}


def remove_watch(conn: sqlite3.Connection, terms: Iterable[object]) -> dict:
    removed: list[str] = []
    missing: list[str] = []
    for raw in terms:
        term = _clean_term(raw)
        if not term:
            continue
        key = term.casefold()
        row = conn.execute("SELECT term FROM watch WHERE term_key = ?", (key,)).fetchone()
        if row is None:
            missing.append(term)
            continue
        conn.execute("DELETE FROM watch WHERE term_key = ?", (key,))
        removed.append(str(row["term"]))
    return {"removed": removed, "missing": missing}


# ── items ──────────────────────────────────────────────────────────────────────


def _item_row(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "title": row["title"],
        "link": row["link"],
        "canonical_link": row["canonical_link"],
        "source": row["source_name"],
        "source_kind": row["source_kind"],
        "published": row["published"],
        "published_ts": row["published_ts"],
        "summary": row["summary"],
        "first_seen": row["first_seen"],
        "first_seen_ts": row["first_seen_ts"],
    }


def ingest_entries(
    conn: sqlite3.Connection,
    source: dict,
    entries: Sequence[dict],
    now: datetime | None = None,
) -> int:
    """Insert unseen entries from one source. Returns how many rows were added.

    Dedupe: an entry is skipped when its canonical link or its normalised title is
    already cached from any source. First seen wins; an existing row that had no link
    (feeds with empty ``<link/>``) picks up the link when a later feed supplies one.
    """
    moment = _utc(now or news.utcnow())
    now_iso = news.iso_utc_us(moment)
    now_ts = moment.timestamp()
    inserted = 0
    for entry in entries:
        title = news.strip_html(entry.get("title") or "")
        link = str(entry.get("link") or "").strip()
        if not title and not link:
            continue
        title = title or "(untitled)"
        canonical = news.canonical_link(link)
        title_key = news.normalise_title(title)
        ident = news.item_id(link, title)
        if not ident:
            continue
        published = entry.get("published")
        if not isinstance(published, datetime):
            published = moment
        published = _utc(published)
        published_iso = news.iso_utc(published)
        published_ts = published.timestamp()
        summary = news.strip_html(entry.get("summary") or "")
        existing = None
        if canonical:
            existing = conn.execute(
                "SELECT * FROM items WHERE canonical_link = ?", (canonical,)
            ).fetchone()
        if existing is None and title_key:
            existing = conn.execute(
                "SELECT * FROM items WHERE title_key = ?", (title_key,)
            ).fetchone()
        if existing is not None:
            if link and not existing["link"]:
                conn.execute(
                    "UPDATE items SET link = ?, canonical_link = ? WHERE id = ?",
                    (link, canonical, existing["id"]),
                )
            continue
        conn.execute(
            "INSERT INTO items (id, title, title_key, link, canonical_link, source_name, "
            "source_kind, source_id, published, published_ts, summary, first_seen, first_seen_ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ident,
                title,
                title_key,
                link,
                canonical,
                source["name"],
                source["kind"],
                source["id"],
                published_iso,
                published_ts,
                summary,
                now_iso,
                now_ts,
            ),
        )
        inserted += 1
    return inserted


def _decorated(rows: Iterable[sqlite3.Row], watch_terms: Sequence[str]) -> list[dict]:
    return [news.public_item(_item_row(row), watch_terms) for row in rows]


def latest_items(
    conn: sqlite3.Connection,
    *,
    limit: int = 20,
    source: str | None = None,
    watch_terms: Sequence[str] = (),
) -> list[dict]:
    """Cached items from enabled sources, newest first; *source* limits by id, name or kind."""
    clauses = ["s.enabled = 1"]
    params: list[object] = []
    ident = str(source or "").strip()
    if ident:
        if ident.lower() in news.SOURCE_KINDS:
            clauses.append("s.kind = ?")
            params.append(ident.lower())
        else:
            row = _get_source_row(conn, ident)
            if row is not None:
                clauses.append("s.id = ?")
                params.append(row["id"])
            else:
                clauses.append("lower(s.name) LIKE lower(?)")
                params.append(f"%{ident}%")
    params.append(max(1, int(limit)))
    rows = conn.execute(
        "SELECT i.* FROM items i JOIN sources s ON s.id = i.source_id "
        f"WHERE {' AND '.join(clauses)} "
        "ORDER BY i.published_ts DESC, i.first_seen_ts DESC, i.id ASC LIMIT ?",
        params,
    ).fetchall()
    return _decorated(rows, watch_terms)


def _window_rows(
    conn: sqlite3.Connection, days: int, now: datetime | None = None
) -> list[sqlite3.Row]:
    moment = _utc(now or news.utcnow())
    cutoff = moment.timestamp() - max(1, int(days)) * 86400
    return conn.execute(
        "SELECT * FROM items WHERE published_ts >= ? "
        "ORDER BY published_ts DESC, first_seen_ts DESC, id ASC",
        (cutoff,),
    ).fetchall()


def search_items(
    conn: sqlite3.Connection,
    query: str,
    *,
    days: int = 7,
    limit: int = 20,
    watch_terms: Sequence[str] = (),
    now: datetime | None = None,
) -> list[dict]:
    """Case-insensitive substring search in title+summary over cached items published
    within the last *days* days, newest first."""
    needle = " ".join(str(query or "").split()).casefold()
    if not needle:
        return []
    out: list[sqlite3.Row] = []
    for row in _window_rows(conn, days, now):
        text = f"{row['title']} {row['summary']}".casefold()
        if needle in text:
            out.append(row)
            if len(out) >= max(1, int(limit)):
                break
    return _decorated(out, watch_terms)


def items_matching_terms(
    conn: sqlite3.Connection,
    terms: Sequence[str],
    *,
    days: int = 7,
    limit: int = 20,
    watch_terms: Sequence[str] = (),
    now: datetime | None = None,
) -> list[dict]:
    """Cached items from the last *days* days matching any of *terms* as whole words."""
    if not terms:
        return []
    out: list[sqlite3.Row] = []
    for row in _window_rows(conn, days, now):
        if news.find_terms(f"{row['title']} {row['summary']}", terms):
            out.append(row)
            if len(out) >= max(1, int(limit)):
                break
    return _decorated(out, watch_terms)


def items_since(
    conn: sqlite3.Connection,
    since_ts: float | None,
    watch_terms: Sequence[str] = (),
) -> list[dict]:
    """Cached items first seen after *since_ts* (all items when None), newest first."""
    if since_ts is None:
        rows = conn.execute(
            "SELECT * FROM items ORDER BY published_ts DESC, first_seen_ts DESC, id ASC"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM items WHERE first_seen_ts > ? "
            "ORDER BY published_ts DESC, first_seen_ts DESC, id ASC",
            (float(since_ts),),
        ).fetchall()
    return _decorated(rows, watch_terms)
