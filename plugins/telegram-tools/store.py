"""SQLite digest store for telegram-tools (bot update history + offset)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

DB_NAME = "telegram-tools.sqlite3"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS updates (
    update_id INTEGER PRIMARY KEY,
    chat_id TEXT,
    chat_title TEXT,
    user_id TEXT,
    username TEXT,
    ts INTEGER,
    text TEXT
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def open_db(data_dir: Any) -> sqlite3.Connection:
    path = Path(data_dir) / DB_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def get_offset(conn: sqlite3.Connection) -> int | None:
    row = conn.execute("SELECT value FROM meta WHERE key = 'offset'").fetchone()
    return int(row["value"]) if row else None


def set_offset(conn: sqlite3.Connection, offset: int) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES ('offset', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (str(int(offset)),),
    )


def store_message(conn: sqlite3.Connection, update: dict[str, Any], message: dict[str, Any]) -> bool:
    """Insert one message update; False when it was already stored."""
    update_id = int(update.get("update_id", 0))
    chat = message.get("chat") or {}
    sender = message.get("from") or {}
    name = " ".join(p for p in (sender.get("first_name"), sender.get("last_name")) if p) or None
    username = ("@" + sender["username"]) if sender.get("username") else name
    text = message.get("text") or message.get("caption") or ""
    cur = conn.execute(
        "INSERT OR IGNORE INTO updates(update_id, chat_id, chat_title, user_id, username, ts, text) "
        "VALUES (?,?,?,?,?,?,?)",
        (
            update_id, str(chat.get("id", "")), chat.get("title") or chat.get("username") or chat.get("type", ""),
            str(sender.get("id", "")), username or "", int(message.get("date") or 0), str(text),
        ),
    )
    return cur.rowcount > 0


def count(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) AS n FROM updates").fetchone()["n"])


def query(conn: sqlite3.Connection, *, chat: str | None = None, since_ts: int | None = None,
          limit: int = 2000) -> list[dict[str, Any]]:
    sql = "SELECT * FROM updates WHERE 1=1"
    args: list[Any] = []
    if chat:
        sql += " AND (chat_id = ? OR lower(chat_title) = lower(?))"
        args += [str(chat), str(chat)]
    if since_ts:
        sql += " AND ts >= ?"
        args.append(int(since_ts))
    sql += " ORDER BY ts, update_id LIMIT ?"
    args.append(int(limit))
    return [dict(row) for row in conn.execute(sql, args).fetchall()]
