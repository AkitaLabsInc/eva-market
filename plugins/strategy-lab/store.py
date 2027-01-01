"""SQLite storage for Strategy Lab: OHLCV response cache and saved YAML strategies.

One database (``strategy-lab.sqlite3``) lives under ``services.data_dir``. Every
read and write is checked through ``services.policy.check_read`` /
``services.policy.check_write`` first. Cache failures (denied policy, read-only
directory, corrupt database, full disk) are logged once and ignored — backtests
still work without a cache. Saved-strategy operations fail loudly with
``storage_unavailable`` because silently dropping a user's strategy would be worse
than an error.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any

from .errors import StrategyError

logger = logging.getLogger(__name__)

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS cache (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS strategies (
        name TEXT PRIMARY KEY,
        yaml TEXT NOT NULL,
        description TEXT,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    )
    """,
)


class SqliteStore:
    def __init__(
        self,
        directory: Path | str,
        services: Any = None,
        *,
        clock=None,
        filename: str = "strategy-lab.sqlite3",
    ) -> None:
        self.directory = Path(directory)
        self.path = self.directory / filename
        self._services = services
        self._clock = clock or (lambda: time.time())
        self._warned = False

    # -- path policy -----------------------------------------------------------

    def _allowed(self, check: str) -> bool:
        policy = getattr(self._services, "policy", None) if self._services is not None else None
        if policy is None:
            return True
        try:
            refusal = getattr(policy, check)(str(self.path))
        except Exception as exc:  # noqa: BLE001 - policy failure denies by default
            self._warn(exc)
            return False
        if refusal:
            self._warn(StrategyError(str(refusal), reason="read_denied"))
            return False
        return True

    def _warn(self, exc: BaseException) -> None:
        if not self._warned:
            self._warned = True
            logger.warning(
                "strategy-lab storage unavailable (%s); continuing without it", type(exc).__name__
            )

    def _connect(self) -> sqlite3.Connection:
        self.directory.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(self.path), timeout=5.0)
        for statement in _SCHEMA:
            connection.execute(statement)
        return connection

    # -- response cache --------------------------------------------------------

    def get(self, key: str, ttl: float) -> tuple[object, bool] | None:
        """Return ``(value, fresh)`` or ``None`` when absent, denied or unreadable."""
        if ttl <= 0 or not self._allowed("check_read"):
            return None
        try:
            if not self.path.is_file():
                return None
            now = float(self._clock())
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT value, created_at FROM cache WHERE key = ?", (key,)
                ).fetchone()
            if row is None:
                return None
            raw, created_at = row
            created = float(created_at)
            if created > now + 60.0:
                # A wall clock that moved backwards wrote this entry; do not trust it.
                return None
            value = json.loads(raw)
            return value, (now - created) < float(ttl)
        except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
            self._warn(exc)
            return None

    def set(self, key: str, value: object, ttl: float) -> bool:
        if ttl <= 0 or not self._allowed("check_write"):
            return False
        try:
            now = float(self._clock())
            payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            with self._connect() as connection:
                connection.execute(
                    "INSERT INTO cache (key, value, created_at, expires_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                    "created_at = excluded.created_at, expires_at = excluded.expires_at",
                    (key, payload, now, now + float(ttl)),
                )
                connection.execute("DELETE FROM cache WHERE expires_at < ?", (now - 86400.0,))
            return True
        except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
            self._warn(exc)
            return False

    def delete(self, key: str) -> None:
        if not self._allowed("check_write"):
            return
        try:
            with self._connect() as connection:
                connection.execute("DELETE FROM cache WHERE key = ?", (key,))
        except (sqlite3.Error, OSError) as exc:
            self._warn(exc)

    # -- saved strategies ------------------------------------------------------

    def _storage_error(self, exc: BaseException) -> StrategyError:
        return StrategyError(
            f"Saved-strategy storage is unavailable ({type(exc).__name__}).",
            reason="storage_unavailable",
        )

    def save_strategy(
        self,
        name: str,
        yaml_text: str,
        description: str | None,
        *,
        overwrite: bool = True,
    ) -> dict[str, Any]:
        if not self._allowed("check_write"):
            raise StrategyError(
                "Could not save the strategy: host policy denied writing the plugin database.",
                reason="storage_unavailable",
            )
        now = float(self._clock())
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT created_at FROM strategies WHERE name = ?", (name,)
                ).fetchone()
                if row is not None and not overwrite:
                    raise StrategyError(
                        f"A saved strategy named '{name}' already exists (pass overwrite=true to replace it).",
                        reason="already_exists",
                    )
                created_at = float(row[0]) if row is not None else now
                connection.execute(
                    "INSERT INTO strategies (name, yaml, description, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(name) DO UPDATE SET yaml = excluded.yaml, "
                    "description = excluded.description, updated_at = excluded.updated_at",
                    (name, yaml_text, description, created_at, now),
                )
        except StrategyError:
            raise
        except (sqlite3.Error, OSError) as exc:
            raise self._storage_error(exc) from exc
        return {"name": name, "description": description, "created_at": created_at, "updated_at": now}

    def get_strategy(self, name: str) -> dict[str, Any] | None:
        if not self._allowed("check_read"):
            raise StrategyError(
                "Saved strategies are unavailable: host policy denied reading the plugin database.",
                reason="storage_unavailable",
            )
        try:
            if not self.path.is_file():
                return None
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT name, yaml, description, created_at, updated_at FROM strategies WHERE name = ?",
                    (name,),
                ).fetchone()
        except (sqlite3.Error, OSError) as exc:
            raise self._storage_error(exc) from exc
        if row is None:
            return None
        return {
            "name": str(row[0]),
            "yaml": str(row[1]),
            "description": row[2],
            "created_at": float(row[3]),
            "updated_at": float(row[4]),
        }

    def list_strategies(self) -> list[dict[str, Any]]:
        if not self._allowed("check_read"):
            raise StrategyError(
                "Saved strategies are unavailable: host policy denied reading the plugin database.",
                reason="storage_unavailable",
            )
        try:
            if not self.path.is_file():
                return []
            with self._connect() as connection:
                rows = connection.execute(
                    "SELECT name, description, created_at, updated_at FROM strategies ORDER BY name ASC"
                ).fetchall()
        except (sqlite3.Error, OSError) as exc:
            raise self._storage_error(exc) from exc
        return [
            {
                "name": str(row[0]),
                "description": row[1],
                "created_at": float(row[2]),
                "updated_at": float(row[3]),
            }
            for row in rows
        ]

    def delete_strategy(self, name: str) -> bool:
        if not self._allowed("check_write"):
            raise StrategyError(
                "Could not delete the strategy: host policy denied writing the plugin database.",
                reason="storage_unavailable",
            )
        try:
            with self._connect() as connection:
                cursor = connection.execute("DELETE FROM strategies WHERE name = ?", (name,))
                return cursor.rowcount > 0
        except (sqlite3.Error, OSError) as exc:
            raise self._storage_error(exc) from exc
