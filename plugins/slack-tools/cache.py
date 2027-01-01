"""Small SQLite cache for the slack-tools plugin, stored in the plugin's data directory.

One table, JSON values, TTL evaluated against an injected clock. Paths are checked with
``services.policy.check_read`` / ``check_write`` before the cache file is read or created;
a denial, read-only directory, corrupt database or disk full is logged once and otherwise
ignored — Slack tools still work without a cache (lookups simply hit the API again).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
)
"""


class SqliteCache:
    """JSON-value cache with per-entry TTL in one SQLite file under ``services.data_dir``."""

    def __init__(
        self,
        directory: Path | str,
        services: Any = None,
        *,
        clock=time.time,
        filename: str = "slack-cache.sqlite3",
    ) -> None:
        self.directory = Path(directory)
        self.path = self.directory / filename
        self._services = services
        self._clock = clock
        self._disabled = False
        self._warned = False

    # -- path policy ------------------------------------------------------------

    def _allowed(self, check: str) -> bool:
        services = self._services
        policy = getattr(services, "policy", None) if services is not None else None
        if policy is None:
            return True
        try:
            method = getattr(policy, check)
            refusal = method(str(self.path))
        except Exception as exc:  # noqa: BLE001 - policy failure denies by default
            self._warn(exc)
            return False
        if refusal:
            if not self._warned:
                self._warned = True
                logger.info("slack cache %s denied by host policy; continuing without it", check)
            return False
        return True

    # -- internals ---------------------------------------------------------------

    def _warn(self, exc: BaseException) -> None:
        if not self._warned:
            self._warned = True
            logger.warning("slack cache unavailable (%s); continuing without it", type(exc).__name__)

    def _connect(self) -> sqlite3.Connection:
        self.directory.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=5.0)
        conn.execute(_SCHEMA)
        return conn

    # -- public API ---------------------------------------------------------------

    def get(self, key: str, ttl: float) -> tuple[object, bool] | None:
        """Return ``(value, fresh)`` or None when absent, denied or unreadable.

        ``fresh`` is False when the entry is older than *ttl*. An entry timestamped in the
        future (the clock moved backwards since it was written) is discarded.
        """
        if self._disabled or ttl <= 0 or not self._allowed("check_read"):
            return None
        try:
            now = float(self._clock())
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT value, created_at FROM cache WHERE key = ?", (key,)
                ).fetchone()
            if row is None:
                return None
            raw, created_at = row
            created = float(created_at)
            if created > now + 60.0:
                return None
            age = now - created
            value = json.loads(raw)
            return value, age < float(ttl)
        except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
            self._warn(exc)
            return None

    def set(self, key: str, value: object, ttl: float) -> None:
        if self._disabled or ttl <= 0 or not self._allowed("check_write"):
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
                # Opportunistic pruning of entries that expired more than a day ago.
                conn.execute("DELETE FROM cache WHERE expires_at < ?", (now - 86400.0,))
        except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
            self._warn(exc)

    def delete(self, key: str) -> None:
        if self._disabled or not self._allowed("check_write"):
            return
        try:
            with self._connect() as conn:
                conn.execute("DELETE FROM cache WHERE key = ?", (key,))
        except (sqlite3.Error, OSError) as exc:
            self._warn(exc)

    def clear(self) -> None:
        if self._disabled or not self._allowed("check_write"):
            return
        try:
            with self._connect() as conn:
                conn.execute("DELETE FROM cache")
        except (sqlite3.Error, OSError) as exc:
            self._warn(exc)
