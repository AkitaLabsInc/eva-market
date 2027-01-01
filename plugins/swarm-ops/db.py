"""SQLite storage for the swarm-ops plugin.

One database file lives under ``services.data_dir``. Four domain tables (``swarms``,
``tasks``, ``notes``, ``decisions``) sit beside a hash-chained ``events`` journal and a
``meta`` key/value table. The blackboard also gets an FTS5 index when SQLite supplies one;
without FTS5 the search falls back to LIKE and the plugin keeps working.

The schema is created once inside a single transaction (an unwrapped ``executescript``
commits every CREATE and costs seconds on a slow disk), with WAL + synchronous=NORMAL.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .util import SwarmError, dumps, loads, sha256_text

DB_FILENAME = "swarm-ops.sqlite3"
GENESIS = "0" * 64

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS swarms (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    blueprint TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    budget TEXT NOT NULL DEFAULT '{}',
    usage TEXT NOT NULL DEFAULT '{}',
    autopilot TEXT NOT NULL DEFAULT '{}',
    vars TEXT NOT NULL DEFAULT '{}',
    config TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS tasks (
    swarm_id TEXT NOT NULL REFERENCES swarms(id) ON DELETE CASCADE,
    id TEXT NOT NULL,
    ord INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT '',
    depends_on TEXT NOT NULL DEFAULT '[]',
    acceptance TEXT NOT NULL DEFAULT '[]',
    priority TEXT NOT NULL DEFAULT 'medium',
    status TEXT NOT NULL DEFAULT 'pending',
    claimed_by TEXT,
    lease_until TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    summary TEXT,
    artifacts TEXT NOT NULL DEFAULT '[]',
    evidence TEXT NOT NULL DEFAULT '[]',
    verdict TEXT,
    verdict_reason TEXT,
    result TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    PRIMARY KEY (swarm_id, id)
);

CREATE INDEX IF NOT EXISTS tasks_status ON tasks(swarm_id, status);

CREATE TABLE IF NOT EXISTS notes (
    id TEXT PRIMARY KEY,
    swarm_id TEXT NOT NULL REFERENCES swarms(id) ON DELETE CASCADE,
    task_id TEXT,
    key TEXT,
    text TEXT NOT NULL,
    norm_hash TEXT NOT NULL,
    tags TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS notes_dedupe ON notes(swarm_id, norm_hash);
CREATE INDEX IF NOT EXISTS notes_task ON notes(swarm_id, task_id);

CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL REFERENCES swarms(id) ON DELETE CASCADE,
    task_id TEXT,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    actor TEXT,
    verdict TEXT,
    reason TEXT,
    detail TEXT
);

CREATE INDEX IF NOT EXISTS decisions_swarm ON decisions(swarm_id, ts);

CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    actor TEXT,
    task_id TEXT,
    detail TEXT,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS events_swarm ON events(swarm_id, seq);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
"""

NOTES_FTS = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5("
    "note_id UNINDEXED, swarm_id UNINDEXED, text, tags)"
)

# ── connection ───────────────────────────────────────────────────────────────


def db_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / DB_FILENAME


def _ensure_fts(conn: sqlite3.Connection, *, force_probe: bool = False) -> bool:
    """Create the FTS5 blackboard index if SQLite supports it; remember the answer in meta."""
    known = conn.execute("SELECT value FROM meta WHERE key = 'fts5'").fetchone()
    present = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'notes_fts'"
    ).fetchone()
    if known is not None and not force_probe:
        enabled = str(known["value"]) == "1"
        if enabled and present is None:
            try:
                conn.execute(NOTES_FTS)
            except sqlite3.OperationalError:
                conn.execute("UPDATE meta SET value = '0' WHERE key = 'fts5'")
                return False
        return enabled
    if present is None:
        try:
            conn.execute(NOTES_FTS)
        except sqlite3.OperationalError:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES ('fts5', '0') "
                "ON CONFLICT(key) DO UPDATE SET value = '0'"
            )
            return False
    conn.execute(
        "INSERT INTO meta (key, value) VALUES ('fts5', '1') "
        "ON CONFLICT(key) DO UPDATE SET value = '1'"
    )
    return True


def connect(data_dir: str | Path, *, force_fts_probe: bool = False) -> sqlite3.Connection:
    """Open (creating if needed) the plugin database."""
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
        _ensure_fts(conn, force_probe=True)
        conn.commit()
    elif force_fts_probe:
        _ensure_fts(conn, force_probe=True)
        conn.commit()
    return conn


@contextmanager
def session(data_dir: str | Path) -> Iterator[sqlite3.Connection]:
    """Yield a connection; commit on success, roll back on error, always close.

    A ``SwarmError(commit=True)`` raised inside the block keeps its partial writes (a lease
    recycled, a failure event logged) and still propagates.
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


def fts_enabled(conn: sqlite3.Connection) -> bool:
    """Whether the FTS5 blackboard index is usable on this connection."""
    row = conn.execute("SELECT value FROM meta WHERE key = 'fts5'").fetchone()
    if row is None or str(row["value"]) != "1":
        return False
    present = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'notes_fts'"
    ).fetchone()
    return present is not None


def set_fts(conn: sqlite3.Connection, enabled: bool) -> None:
    """Force the FTS5 index on or off (also the switch tests use for the LIKE fallback).

    Turning it back on rebuilds the index from ``notes`` so notes written during the
    fallback are searchable again.
    """
    set_meta(conn, "fts5", "1" if enabled else "0")
    if not enabled:
        return
    if not _ensure_fts(conn, force_probe=True):
        return
    rows = conn.execute("SELECT id, swarm_id, text, tags FROM notes").fetchall()
    conn.execute("DELETE FROM notes_fts")
    for row in rows:
        tags = " ".join(loads(row["tags"], []) or [])
        conn.execute("INSERT INTO notes_fts (note_id, swarm_id, text, tags) VALUES (?, ?, ?, ?)",
                     (row["id"], row["swarm_id"], row["text"], tags))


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
    """Increment and return a persistent counter (e.g. ``note`` -> 1, 2, 3...)."""
    key = f"seq:{name}"
    current = int(get_meta(conn, key, "0") or "0") + 1
    set_meta(conn, key, str(current))
    return current


# ── append-only, hash-chained event journal ──────────────────────────────────


def _event_hash(prev_hash: str, swarm_id: str, ts: str, kind: str, actor: str | None,
                task_id: str | None, detail: dict[str, Any] | None) -> str:
    payload = "|".join((
        prev_hash, swarm_id, ts, kind, actor or "", task_id or "",
        dumps(detail) if detail is not None else "{}",
    ))
    return sha256_text(payload)


def record_event(conn: sqlite3.Connection, swarm_id: str, ts: str, kind: str, *,
                 actor: str | None = None, task_id: str | None = None,
                 detail: dict[str, Any] | None = None) -> dict[str, Any]:
    """Append one event; each row commits to the hash of the row before it."""
    row = conn.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    prev_hash = GENESIS if row is None else str(row["hash"])
    digest = _event_hash(prev_hash, swarm_id, ts, kind, actor, task_id, detail)
    cursor = conn.execute(
        "INSERT INTO events (swarm_id, ts, kind, actor, task_id, detail, prev_hash, hash) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (swarm_id, ts, kind, actor, task_id, dumps(detail) if detail is not None else "{}",
         prev_hash, digest),
    )
    return {"seq": int(cursor.lastrowid), "swarm_id": swarm_id, "ts": ts, "kind": kind,
            "actor": actor, "task_id": task_id, "detail": detail or {}, "hash": digest}


def _event_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "seq": int(row["seq"]),
        "swarm_id": row["swarm_id"],
        "ts": row["ts"],
        "kind": row["kind"],
        "actor": row["actor"],
        "task_id": row["task_id"],
        "detail": loads(row["detail"], {}) or {},
        "hash": row["hash"],
    }


def query_events(conn: sqlite3.Connection, swarm_id: str, *, since: str | None = None,
                 until: str | None = None, kind: str | None = None, limit: int = 20,
                 newest_first: bool = True) -> list[dict[str, Any]]:
    """Return matching events for one swarm (newest first by default)."""
    clauses = ["swarm_id = ?"]
    params: list[Any] = [swarm_id]
    if since:
        clauses.append("ts >= ?")
        params.append(since)
    if until:
        clauses.append("ts <= ?")
        params.append(until)
    if kind:
        clauses.append("kind = ?")
        params.append(kind)
    order = "DESC" if newest_first else "ASC"
    rows = conn.execute(
        f"SELECT seq, swarm_id, ts, kind, actor, task_id, detail, hash FROM events "
        f"WHERE {' AND '.join(clauses)} ORDER BY seq {order} LIMIT ?",
        (*params, int(limit)),
    ).fetchall()
    return [_event_row(row) for row in rows]


def count_events(conn: sqlite3.Connection, swarm_id: str, *, since: str | None = None) -> int:
    clauses = ["swarm_id = ?"]
    params: list[Any] = [swarm_id]
    if since:
        clauses.append("ts >= ?")
        params.append(since)
    row = conn.execute(
        f"SELECT COUNT(*) AS n FROM events WHERE {' AND '.join(clauses)}", params
    ).fetchone()
    return int(row["n"]) if row else 0


def verify_chain(conn: sqlite3.Connection) -> dict[str, Any]:
    """Walk the whole journal and recompute every hash link.

    Returns ``{valid, events, broken_at, message}``. ``broken_at`` is the first seq whose
    ``prev_hash`` or ``hash`` does not match the stored content.
    """
    rows = conn.execute(
        "SELECT seq, swarm_id, ts, kind, actor, task_id, detail, prev_hash, hash "
        "FROM events ORDER BY seq ASC"
    ).fetchall()
    prev = GENESIS
    for row in rows:
        detail = loads(row["detail"], {}) or {}
        expected = _event_hash(prev, row["swarm_id"], row["ts"], row["kind"], row["actor"],
                               row["task_id"], detail)
        if str(row["prev_hash"]) != prev or str(row["hash"]) != expected:
            return {"valid": False, "events": len(rows), "broken_at": int(row["seq"]),
                    "message": f"event {int(row['seq'])} breaks the hash chain"}
        prev = str(row["hash"])
    return {"valid": True, "events": len(rows), "broken_at": None, "message": "ok"}


def require(condition: bool, message: str, reason: str, **details: Any) -> None:
    if not condition:
        raise SwarmError(message, reason, **details)
