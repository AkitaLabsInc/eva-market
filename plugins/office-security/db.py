"""SQLite storage for the office-security plugin.

One database file lives under ``services.data_dir``. The ``events`` table is a strictly
append-only journal: SQLite triggers refuse every UPDATE and DELETE, so the audit trail
cannot be rewritten through the plugin.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .util import OfficeError, dumps, iso, loads, parse_now

DB_FILENAME = "office-security.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS badges (
    id TEXT PRIMARY KEY,
    holder TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'employee',
    groups TEXT NOT NULL DEFAULT '[]',
    clearance INTEGER NOT NULL DEFAULT 0,
    expires TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    escort TEXT,
    source TEXT NOT NULL DEFAULT 'config',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS badge_overrides (
    badge_id TEXT PRIMARY KEY REFERENCES badges(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    note TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS visitors (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    company TEXT,
    host TEXT,
    escort TEXT,
    purpose TEXT,
    nda_signed INTEGER NOT NULL DEFAULT 0,
    nda_at TEXT,
    expected_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'expected',
    badge TEXT,
    checked_in_at TEXT,
    checked_out_at TEXT,
    created_at TEXT NOT NULL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS presence (
    person_key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    role TEXT,
    door_id TEXT,
    since TEXT NOT NULL,
    source TEXT NOT NULL,
    visitor_id TEXT
);

CREATE TABLE IF NOT EXISTS last_direction (
    badge_id TEXT NOT NULL,
    door_id TEXT NOT NULL,
    direction TEXT NOT NULL,
    at TEXT NOT NULL,
    PRIMARY KEY (badge_id, door_id)
);

CREATE TABLE IF NOT EXISTS door_state (
    door_id TEXT PRIMARY KEY,
    lock_state TEXT NOT NULL DEFAULT 'locked',
    unlock_until TEXT,
    held_since TEXT,
    sensor_online INTEGER NOT NULL DEFAULT 1,
    last_event_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    door_id TEXT,
    badge_id TEXT,
    actor TEXT,
    detail TEXT
);

CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS events_kind ON events(kind);

CREATE TRIGGER IF NOT EXISTS events_no_update
BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are append-only');
END;

CREATE TRIGGER IF NOT EXISTS events_no_delete
BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are append-only');
END;

CREATE TABLE IF NOT EXISTS alarms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    door_id TEXT,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL,
    message TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    cleared_at TEXT,
    incident_id TEXT
);

CREATE TABLE IF NOT EXISTS rule_fires (
    rule_id TEXT NOT NULL,
    door_id TEXT NOT NULL,
    last_fired REAL NOT NULL,
    PRIMARY KEY (rule_id, door_id)
);

CREATE TABLE IF NOT EXISTS device_commands (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    door_id TEXT NOT NULL,
    command TEXT NOT NULL,
    driver TEXT NOT NULL,
    ok INTEGER NOT NULL,
    status INTEGER,
    detail TEXT
);

CREATE TABLE IF NOT EXISTS incidents (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    severity TEXT NOT NULL,
    status TEXT NOT NULL,
    location TEXT,
    description TEXT,
    reported_by TEXT,
    opened_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    closed_at TEXT,
    resolution TEXT,
    closed_by TEXT
);

CREATE TABLE IF NOT EXISTS incident_timeline (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id TEXT NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
    ts TEXT NOT NULL,
    actor TEXT,
    kind TEXT NOT NULL,
    text TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence (
    id TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
    description TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'other',
    path TEXT,
    sha256 TEXT,
    size_bytes INTEGER,
    collected_by TEXT,
    collected_at TEXT NOT NULL,
    location TEXT,
    custody TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS pending_calls (
    token TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    expires_at REAL NOT NULL,
    used_at TEXT,
    confirmed_by TEXT,
    incident_id TEXT,
    number TEXT NOT NULL,
    service TEXT NOT NULL,
    purpose TEXT NOT NULL,
    script TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS musters (
    id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    point TEXT,
    started_by TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    closed_at TEXT,
    expected TEXT NOT NULL,
    extras TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS muster_marks (
    muster_id TEXT NOT NULL REFERENCES musters(id) ON DELETE CASCADE,
    person_key TEXT NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    at TEXT NOT NULL,
    point TEXT,
    by TEXT,
    PRIMARY KEY (muster_id, person_key)
);
"""


def db_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / DB_FILENAME


def connect(data_dir: str | Path) -> sqlite3.Connection:
    """Open (creating if needed) the plugin database.

    WAL + synchronous=NORMAL keeps the many small audit commits fast on slow disks while
    staying crash-safe; the schema is created once inside a single transaction (an
    unwrapped ``executescript`` commits every CREATE and costs seconds on this host).
    """
    target = Path(data_dir)
    target.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target / DB_FILENAME), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA foreign_keys = ON")
    if str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() != "wal":
        conn.execute("PRAGMA journal_mode = WAL")
    present = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'"
    ).fetchone()
    if present is None:
        conn.executescript("BEGIN;\n" + SCHEMA + "\nCOMMIT;")
    return conn


@contextmanager
def session(data_dir: str | Path) -> Iterator[sqlite3.Connection]:
    """Yield a connection; commit on success, roll back on error, always close.

    An ``OfficeError(commit=True)`` raised inside the block keeps its partial writes (an
    expiry marked, a failure event logged) and still propagates.
    """
    conn = connect(data_dir)
    try:
        yield conn
        conn.commit()
    except Exception as exc:
        if getattr(exc, "commit", False):
            conn.commit()
        else:
            conn.rollback()
        raise
    finally:
        conn.close()


# ── meta key/value ───────────────────────────────────────────────────────────


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return default if row is None else str(row["value"])


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def get_json_meta(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    raw = get_meta(conn, key)
    if raw is None:
        return default
    value = loads(raw, default)
    return default if value is None else value


def set_json_meta(conn: sqlite3.Connection, key: str, value: Any) -> None:
    set_meta(conn, key, dumps(value))


def next_seq(conn: sqlite3.Connection, name: str) -> int:
    """Increment and return a persistent counter (e.g. ``visitor`` -> 1, 2, 3...)."""
    key = f"seq:{name}"
    current = int(get_meta(conn, key, "0") or "0")
    current += 1
    set_meta(conn, key, str(current))
    return current


# ── config & mode ────────────────────────────────────────────────────────────


def get_config(conn: sqlite3.Connection) -> dict[str, Any] | None:
    config = get_json_meta(conn, "config")
    return config if isinstance(config, dict) else None


def require_config(conn: sqlite3.Connection) -> dict[str, Any]:
    config = get_config(conn)
    if config is None:
        raise OfficeError(
            "No site configuration has been imported yet. Import one with office_import "
            "(or `eva officesec import PATH`).",
            "not_configured",
        )
    return config


def get_mode(conn: sqlite3.Connection) -> dict[str, Any]:
    return {
        "name": get_meta(conn, "mode", "normal") or "normal",
        "since": get_meta(conn, "mode_since"),
        "by": get_meta(conn, "mode_by"),
        "note": get_meta(conn, "mode_note"),
    }


def set_mode_meta(conn: sqlite3.Connection, name: str, at: str, by: str | None, note: str | None) -> None:
    set_meta(conn, "mode", name)
    set_meta(conn, "mode_since", at)
    set_meta(conn, "mode_by", by or "")
    set_meta(conn, "mode_note", note or "")


# ── append-only event journal ────────────────────────────────────────────────


def add_event(
    conn: sqlite3.Connection,
    ts: str,
    kind: str,
    *,
    door_id: str | None = None,
    badge_id: str | None = None,
    actor: str | None = None,
    detail: dict[str, Any] | None = None,
) -> int:
    cursor = conn.execute(
        "INSERT INTO events (ts, kind, door_id, badge_id, actor, detail) VALUES (?, ?, ?, ?, ?, ?)",
        (ts, kind, door_id, badge_id, actor, dumps(detail) if detail is not None else None),
    )
    return int(cursor.lastrowid)


def _event_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "seq": int(row["seq"]),
        "ts": row["ts"],
        "kind": row["kind"],
        "door_id": row["door_id"],
        "badge_id": row["badge_id"],
        "actor": row["actor"],
        "detail": loads(row["detail"], {}) or {},
    }


def query_events(
    conn: sqlite3.Connection,
    *,
    since: str | None = None,
    until: str | None = None,
    kind: str | None = None,
    door: str | None = None,
    badge: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Return the most recent matching events, oldest first."""
    clauses: list[str] = []
    params: list[Any] = []
    if since:
        clauses.append("ts >= ?")
        params.append(since)
    if until:
        clauses.append("ts <= ?")
        params.append(until)
    if kind:
        clauses.append("kind = ?")
        params.append(kind)
    if door:
        clauses.append("door_id = ?")
        params.append(door)
    if badge:
        clauses.append("badge_id = ?")
        params.append(badge)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"SELECT seq, ts, kind, door_id, badge_id, actor, detail FROM events{where} ORDER BY seq DESC LIMIT ?",
        (*params, int(limit)),
    ).fetchall()
    return [_event_row(row) for row in reversed(rows)]


def count_events(
    conn: sqlite3.Connection,
    *,
    since: str | None = None,
    until: str | None = None,
    kind: str | None = None,
) -> int:
    clauses: list[str] = []
    params: list[Any] = []
    if since:
        clauses.append("ts >= ?")
        params.append(since)
    if until:
        clauses.append("ts <= ?")
        params.append(until)
    if kind:
        clauses.append("kind = ?")
        params.append(kind)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    row = conn.execute(f"SELECT COUNT(*) AS n FROM events{where}", params).fetchone()
    return int(row["n"]) if row else 0


def events_between(conn: sqlite3.Connection, since: str, until: str) -> list[dict[str, Any]]:
    """Every event in an audit window, oldest first."""
    rows = conn.execute(
        "SELECT seq, ts, kind, door_id, badge_id, actor, detail FROM events "
        "WHERE ts >= ? AND ts <= ? ORDER BY seq ASC",
        (since, until),
    ).fetchall()
    return [_event_row(row) for row in rows]


def parse_event_time(value: str | None, *, field: str = "since") -> str | None:
    """Normalise an optional ISO bound to the journal's stored timestamp format."""
    if value is None or not str(value).strip():
        return None
    return iso(parse_now(value, field=field))