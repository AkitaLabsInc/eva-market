"""SQLite storage under ``services.data_dir``: response cache and reminder metadata.

One file, ``market-calendar.sqlite3``, holds two tables:

- ``cache``: JSON response cache with TTL (expiry evaluated against an injected clock).
- ``reminders``: metadata for the one-shot Eva cron reminders the plugin created, keyed
  by the cron job id.

Every read and write is checked through ``services.policy.check_read`` /
``check_write`` first. A denial, read-only directory, corrupt database or disk error is
logged once and otherwise ignored: calendar data still works without a cache, and a
reminder can still be created (its metadata then lives only in Eva's cron store).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DB_NAME = "market-calendar.sqlite3"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS reminders (
    job_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    symbol TEXT,
    event_date TEXT,
    event_time TEXT,
    timezone TEXT NOT NULL,
    prompt TEXT NOT NULL,
    deliver TEXT,
    created_at TEXT NOT NULL
);
"""


class Storage:
    def __init__(
        self,
        directory: Path | str,
        services: Any = None,
        *,
        clock=time.time,
        filename: str = DB_NAME,
    ) -> None:
        self.directory = Path(directory)
        self.path = self.directory / filename
        self._services = services
        self._clock = clock
        self._warned = False
        self._warned_read = False
        self._warned_write = False

    # -- path policy ------------------------------------------------------------

    def _allowed(self, check: str) -> bool:
        policy = getattr(self._services, "policy", None) if self._services is not None else None
        if policy is None:
            return True
        warned = self._warned_read if check == "check_read" else self._warned_write
        try:
            refusal = getattr(policy, check)(str(self.path))
        except Exception as exc:  # noqa: BLE001 - policy failure denies by default
            self._warn(exc)
            return False
        if refusal:
            if not warned:
                if check == "check_read":
                    self._warned_read = True
                else:
                    self._warned_write = True
                logger.info("market-calendar storage %s denied by host policy", check)
            return False
        return True

    def _warn(self, exc: BaseException) -> None:
        if not self._warned:
            self._warned = True
            logger.warning(
                "market-calendar storage unavailable (%s); continuing without persistence",
                type(exc).__name__,
            )

    def _connect(self) -> sqlite3.Connection:
        self.directory.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.executescript(_SCHEMA)
        return conn

    # -- cache ------------------------------------------------------------------

    def get(self, key: str, ttl: float) -> tuple[object, bool] | None:
        """Return ``(value, fresh)`` or None when absent, denied or unreadable."""

        if ttl <= 0 or not self._allowed("check_read"):
            return None
        if not self.path.exists():
            return None
        try:
            now = float(self._clock())
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT value, created_at FROM cache WHERE key = ?", (key,)
                ).fetchone()
            if row is None:
                return None
            created = float(row["created_at"])
            if created > now + 60.0:
                return None
            age = now - created
            return json.loads(row["value"]), age < float(ttl)
        except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
            self._warn(exc)
            return None

    def set(self, key: str, value: object, ttl: float) -> None:
        if ttl <= 0 or not self._allowed("check_write"):
            return
        try:
            now = float(self._clock())
            payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO cache (key, value, created_at, expires_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                    "created_at = excluded.created_at, expires_at = excluded.expires_at",
                    (key, payload, now, now + float(ttl)),
                )
                conn.execute("DELETE FROM cache WHERE expires_at < ?", (now - 86400.0,))
        except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
            self._warn(exc)

    def delete(self, key: str) -> None:
        if not self._allowed("check_write"):
            return
        try:
            with self._connect() as conn:
                conn.execute("DELETE FROM cache WHERE key = ?", (key,))
        except (sqlite3.Error, OSError) as exc:
            self._warn(exc)

    def clear(self) -> None:
        if not self._allowed("check_write"):
            return
        try:
            with self._connect() as conn:
                conn.execute("DELETE FROM cache")
        except (sqlite3.Error, OSError) as exc:
            self._warn(exc)

    # -- reminder metadata --------------------------------------------------------

    def add_reminder(
        self,
        *,
        job_id: str,
        kind: str,
        title: str,
        symbol: str | None = None,
        event_date: str | None = None,
        event_time: str | None = None,
        timezone_name: str = "America/New_York",
        prompt: str = "",
        deliver: str | None = None,
        created_at: str | None = None,
    ) -> bool:
        if not self._allowed("check_write"):
            return False
        created = created_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO reminders "
                    "(job_id, kind, title, symbol, event_date, event_time, timezone, prompt, deliver, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(job_id) DO UPDATE SET kind = excluded.kind, title = excluded.title, "
                    "symbol = excluded.symbol, event_date = excluded.event_date, "
                    "event_time = excluded.event_time, timezone = excluded.timezone, "
                    "prompt = excluded.prompt, deliver = excluded.deliver, created_at = excluded.created_at",
                    (
                        job_id,
                        kind,
                        title,
                        symbol,
                        event_date,
                        event_time,
                        timezone_name,
                        prompt,
                        deliver,
                        created,
                    ),
                )
            return True
        except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
            self._warn(exc)
            return False

    def list_reminders(self) -> list[dict[str, Any]]:
        if not self._allowed("check_read"):
            return []
        if not self.path.exists():
            return []
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM reminders ORDER BY created_at, job_id"
                ).fetchall()
            return [dict(row) for row in rows]
        except (sqlite3.Error, OSError) as exc:
            self._warn(exc)
            return []

    def get_reminder(self, job_id: str) -> dict[str, Any] | None:
        if not self._allowed("check_read"):
            return None
        if not self.path.exists():
            return None
        try:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM reminders WHERE job_id = ?", (job_id,)
                ).fetchone()
            return dict(row) if row is not None else None
        except (sqlite3.Error, OSError) as exc:
            self._warn(exc)
            return None

    def delete_reminder(self, job_id: str) -> bool:
        if not self._allowed("check_write"):
            return False
        try:
            with self._connect() as conn:
                cursor = conn.execute(
                    "DELETE FROM reminders WHERE job_id = ?", (job_id,)
                )
                return cursor.rowcount > 0
        except (sqlite3.Error, OSError) as exc:
            self._warn(exc)
            return False
