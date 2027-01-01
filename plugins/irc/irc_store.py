"""Local message ring buffer and connection state for the IRC plugin (SQLite, stdlib).

The gateway adapter and the CLI run in different processes, so everything the tools and
``eva irc …`` need to show — the last N messages per channel, joined/configured channels
with topics and members, counters and connection state — lives in one SQLite file under
``services.data_dir``:

    <data_dir>/irc_state.sqlite3

The ``messages`` table is a per-channel ring buffer: every insert prunes the channel back
to ``history_limit`` rows. Text is capped per field so a hostile server cannot grow the
file without bound. Writes use short transactions with a busy timeout; the CLI only reads,
so concurrent reads during gateway writes are safe.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULT_HISTORY_LIMIT = 200
MAX_CHANNEL_CHARS = 128
MAX_NICK_CHARS = 64
MAX_KIND_CHARS = 16
MAX_TEXT_CHARS = 4096
MAX_TOPIC_CHARS = 1024
MAX_MEMBERS = 2048

MESSAGE_TABLE = "messages"
CHANNEL_TABLE = "channels"
META_TABLE = "meta"
STATUS_KEY = "status"

COUNTER_KEYS: tuple[str, ...] = (
    "seen",
    "sent",
    "dispatched",
    "dropped_allowlist",
    "dropped_unmentioned",
    "dropped_own",
    "dropped_duplicate",
    "notices",
    "reconnects",
    "errors",
)


def utc_now() -> str:
    """Current UTC time as an ISO-8601 string with a ``Z`` suffix."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_status() -> dict[str, Any]:
    """A fresh status document with every counter at zero."""
    return {
        "connected": False,
        "nick": "",
        "server": "",
        "port": 0,
        "tls": False,
        "connected_since": None,
        "last_error": "",
        "joined_channels": [],
        "counts": {key: 0 for key in COUNTER_KEYS},
        "updated_at": "",
    }


class IrcStore:
    """SQLite-backed ring buffer, channel directory and status for one profile."""

    def __init__(self, data_dir: str | Path, *, history_limit: int = DEFAULT_HISTORY_LIMIT) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "irc_state.sqlite3"
        try:
            self.history_limit = max(1, min(2000, int(history_limit)))
        except (TypeError, ValueError):
            self.history_limit = DEFAULT_HISTORY_LIMIT
        self._lock = threading.Lock()
        self._init_schema()

    # ── plumbing ─────────────────────────────────────────────────────────────

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 10000")
            # History and counters are a convenience ring buffer, not durable state: skipping
            # the per-message fsync keeps the reader thread off the disk (a power loss can
            # lose recent entries; a corrupt file is moved aside and recreated on open).
            conn.execute("PRAGMA synchronous = OFF")
        except sqlite3.Error:
            pass
        return conn

    def _init_schema(self) -> None:
        try:
            self._create_schema()
        except sqlite3.DatabaseError:
            # A corrupt state file must not brick the plugin: move it aside, start fresh.
            try:
                self.path.replace(self.path.with_name(f"{self.path.name}.corrupt-{int(time.time())}"))
            except OSError:
                pass
            self._create_schema()

    def _create_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS messages (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts TEXT NOT NULL,
                        channel TEXT NOT NULL,
                        nick TEXT NOT NULL,
                        kind TEXT NOT NULL,
                        text TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_messages_channel_id
                        ON messages(channel, id);
                    CREATE TABLE IF NOT EXISTS channels (
                        name TEXT PRIMARY KEY,
                        topic TEXT NOT NULL DEFAULT '',
                        joined INTEGER NOT NULL DEFAULT 0,
                        configured INTEGER NOT NULL DEFAULT 0,
                        members TEXT NOT NULL DEFAULT '[]',
                        updated_at TEXT NOT NULL DEFAULT ''
                    );
                    CREATE TABLE IF NOT EXISTS meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );
                    """
                )
                conn.commit()
            finally:
                conn.close()

    def _read_status(self, conn: sqlite3.Connection) -> dict[str, Any]:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (STATUS_KEY,)).fetchone()
        data: dict[str, Any] = {}
        if row is not None:
            try:
                loaded = json.loads(row["value"])
                if isinstance(loaded, dict):
                    data = loaded
            except (TypeError, ValueError):
                data = {}
        counts = data.get("counts")
        if not isinstance(counts, dict):
            counts = {}
        merged = {key: 0 for key in COUNTER_KEYS}
        for key in COUNTER_KEYS:
            try:
                merged[key] = int(counts.get(key) or 0)
            except (TypeError, ValueError):
                merged[key] = 0
        data["counts"] = merged
        return data

    def _write_status(self, conn: sqlite3.Connection, status: dict[str, Any]) -> None:
        status["updated_at"] = utc_now()
        conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (STATUS_KEY, json.dumps(status, ensure_ascii=False)),
        )

    def _bump(self, conn: sqlite3.Connection, increments: dict[str, int] | None) -> None:
        if not increments:
            return
        status = self._read_status(conn)
        counts = status["counts"]
        for key, amount in increments.items():
            if key not in COUNTER_KEYS:
                continue
            try:
                counts[key] = int(counts.get(key, 0)) + int(amount)
            except (TypeError, ValueError):
                continue
        self._write_status(conn, status)

    # ── messages ─────────────────────────────────────────────────────────────

    def add_message(
        self,
        channel: str,
        nick: str,
        kind: str,
        text: str,
        *,
        increments: dict[str, int] | None = None,
        ts: str | None = None,
    ) -> None:
        """Append one log entry and prune that channel back to the ring-buffer limit."""
        row_channel = str(channel or "")[:MAX_CHANNEL_CHARS]
        row_nick = str(nick or "")[:MAX_NICK_CHARS]
        row_kind = str(kind or "message")[:MAX_KIND_CHARS]
        row_text = str(text or "")[:MAX_TEXT_CHARS]
        stamp = ts or utc_now()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT INTO messages (ts, channel, nick, kind, text) VALUES (?,?,?,?,?)",
                    (stamp, row_channel, row_nick, row_kind, row_text),
                )
                # Per-channel ring buffer: delete everything older than the newest
                # ``history_limit`` rows (index range on (channel, id), not a full scan).
                cutoff = conn.execute(
                    "SELECT id FROM messages WHERE channel = ? ORDER BY id DESC LIMIT 1 OFFSET ?",
                    (row_channel, self.history_limit),
                ).fetchone()
                if cutoff is not None:
                    conn.execute(
                        "DELETE FROM messages WHERE channel = ? AND id <= ?",
                        (row_channel, cutoff["id"]),
                    )
                self._bump(conn, increments)
                conn.commit()
            finally:
                conn.close()

    def recent(self, channel: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        """The last *limit* messages (oldest first), for one channel or across all."""
        try:
            count = max(1, min(self.history_limit, int(limit)))
        except (TypeError, ValueError):
            count = 20
        with self._lock:
            conn = self._connect()
            try:
                if channel:
                    rows = conn.execute(
                        "SELECT ts, channel, nick, kind, text FROM messages "
                        "WHERE channel = ? ORDER BY id DESC LIMIT ?",
                        (str(channel), count),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT ts, channel, nick, kind, text FROM messages "
                        "ORDER BY id DESC LIMIT ?",
                        (count,),
                    ).fetchall()
            finally:
                conn.close()
        return [dict(row) for row in reversed(rows)]

    # ── status ───────────────────────────────────────────────────────────────

    def status(self) -> dict[str, Any]:
        """The persisted status document (counters always present)."""
        with self._lock:
            conn = self._connect()
            try:
                data = self._read_status(conn)
            finally:
                conn.close()
        merged = default_status()
        merged.update(data)
        return merged

    def update_status(self, **fields: Any) -> dict[str, Any]:
        """Merge *fields* into the status document and return it."""
        with self._lock:
            conn = self._connect()
            try:
                status = self._read_status(conn)
                status.update(fields)
                self._write_status(conn, status)
                conn.commit()
            finally:
                conn.close()
        merged = default_status()
        merged.update(status)
        return merged

    def bump(self, **increments: int) -> dict[str, Any]:
        """Add to one or more counters and return the status document."""
        with self._lock:
            conn = self._connect()
            try:
                self._bump(conn, increments)
                conn.commit()
                status = self._read_status(conn)
            finally:
                conn.close()
        merged = default_status()
        merged.update(status)
        return merged

    # ── channels ─────────────────────────────────────────────────────────────

    def _channel_row(self, conn: sqlite3.Connection, name: str) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM channels WHERE name = ?", (name,)).fetchone()
        if row is None:
            return None
        data = dict(row)
        try:
            members = json.loads(data.get("members") or "[]")
        except (TypeError, ValueError):
            members = []
        data["members"] = [str(m) for m in members] if isinstance(members, list) else []
        data["joined"] = bool(data.get("joined"))
        data["configured"] = bool(data.get("configured"))
        return data

    def _write_channel(self, conn: sqlite3.Connection, row: dict[str, Any]) -> None:
        conn.execute(
            "INSERT INTO channels (name, topic, joined, configured, members, updated_at) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
            "topic = excluded.topic, joined = excluded.joined, "
            "configured = excluded.configured, members = excluded.members, "
            "updated_at = excluded.updated_at",
            (
                row["name"],
                row.get("topic") or "",
                1 if row.get("joined") else 0,
                1 if row.get("configured") else 0,
                json.dumps(list(row.get("members") or []), ensure_ascii=False),
                utc_now(),
            ),
        )

    def _mutate_channel(self, name: str, change) -> None:
        clean = str(name or "")[:MAX_CHANNEL_CHARS]
        with self._lock:
            conn = self._connect()
            try:
                row = self._channel_row(conn, clean) or {
                    "name": clean,
                    "topic": "",
                    "joined": False,
                    "configured": False,
                    "members": [],
                }
                change(row)
                row["topic"] = str(row.get("topic") or "")[:MAX_TOPIC_CHARS]
                row["members"] = [str(m)[:MAX_NICK_CHARS] for m in (row.get("members") or [])][:MAX_MEMBERS]
                self._write_channel(conn, row)
                conn.commit()
            finally:
                conn.close()

    def set_channel(
        self,
        name: str,
        *,
        topic: str | None = None,
        joined: bool | None = None,
        configured: bool | None = None,
        members: list[str] | tuple[str, ...] | None = None,
    ) -> None:
        """Create or update one channel row; only the given fields change."""

        def change(row: dict[str, Any]) -> None:
            if topic is not None:
                row["topic"] = topic
            if joined is not None:
                row["joined"] = bool(joined)
            if configured is not None:
                row["configured"] = bool(configured)
            if members is not None:
                row["members"] = [str(m) for m in members]

        self._mutate_channel(name, change)

    def add_member(self, channel: str, nick: str) -> None:
        clean = str(nick or "")[:MAX_NICK_CHARS]
        if not clean:
            return

        def change(row: dict[str, Any]) -> None:
            members = list(row.get("members") or [])
            if clean not in members:
                members.append(clean)
            row["members"] = members

        self._mutate_channel(channel, change)

    def remove_member(self, channel: str, nick: str) -> None:
        clean = str(nick or "")[:MAX_NICK_CHARS]

        def change(row: dict[str, Any]) -> None:
            row["members"] = [m for m in (row.get("members") or []) if m != clean]

        self._mutate_channel(channel, change)

    def rename_member(self, old: str, new: str) -> None:
        old_clean = str(old or "")[:MAX_NICK_CHARS]
        new_clean = str(new or "")[:MAX_NICK_CHARS]
        if not old_clean or not new_clean:
            return
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute("SELECT name, members FROM channels").fetchall()
                for row in rows:
                    try:
                        members = json.loads(row["members"] or "[]")
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(members, list) or old_clean not in members:
                        continue
                    updated = [new_clean if member == old_clean else member for member in members]
                    conn.execute(
                        "UPDATE channels SET members = ?, updated_at = ? WHERE name = ?",
                        (json.dumps(updated, ensure_ascii=False), utc_now(), row["name"]),
                    )
                conn.commit()
            finally:
                conn.close()

    def remove_member_everywhere(self, nick: str) -> None:
        clean = str(nick or "")[:MAX_NICK_CHARS]
        if not clean:
            return
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute("SELECT name, members FROM channels").fetchall()
                for row in rows:
                    try:
                        members = json.loads(row["members"] or "[]")
                    except (TypeError, ValueError):
                        continue
                    if isinstance(members, list) and clean in members:
                        updated = [m for m in members if m != clean]
                        conn.execute(
                            "UPDATE channels SET members = ?, updated_at = ? WHERE name = ?",
                            (json.dumps(updated, ensure_ascii=False), utc_now(), row["name"]),
                        )
                conn.commit()
            finally:
                conn.close()

    def channels(self) -> list[dict[str, Any]]:
        """Every known channel row, sorted by name."""
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute("SELECT * FROM channels ORDER BY name").fetchall()
                out: list[dict[str, Any]] = []
                for row in rows:
                    data = dict(row)
                    try:
                        members = json.loads(data.get("members") or "[]")
                    except (TypeError, ValueError):
                        members = []
                    data["members"] = [str(m) for m in members] if isinstance(members, list) else []
                    data["joined"] = bool(data.get("joined"))
                    data["configured"] = bool(data.get("configured"))
                    out.append(data)
                return out
            finally:
                conn.close()

    def close(self) -> None:
        """Nothing is held open between calls; kept for symmetry with other stores."""

    def __enter__(self) -> "IrcStore":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
