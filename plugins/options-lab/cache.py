"""SQLite storage for Options Lab: response cache + daily ATM-IV snapshots.

One file (``options-lab.sqlite3``) lives under ``services.data_dir``. Every read
and write is checked through ``services.policy.check_read`` / ``check_write``
first; a denial, corrupt database, read-only directory or full disk is logged
once and ignored — option chains and the Black-Scholes tools still work without
storage. The rolling IV history is the plugin's own accumulated record: one
snapshot per (symbol, source, observation date), never invented or seeded.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any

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
    CREATE TABLE IF NOT EXISTS iv_history (
        symbol TEXT NOT NULL,
        source TEXT NOT NULL,
        obs_date TEXT NOT NULL,
        atm_iv REAL NOT NULL,
        underlying_price REAL,
        recorded_at REAL NOT NULL,
        PRIMARY KEY (symbol, source, obs_date)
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
        filename: str = "options-lab.sqlite3",
    ) -> None:
        self.directory = Path(directory)
        self.path = self.directory / filename
        self._services = services
        self._clock = clock or (lambda: time.time())
        self._disabled = False
        self._warned = False

    # -- path policy ---------------------------------------------------------------

    def _allowed(self, check: str) -> bool:
        if self._disabled:
            return False
        policy = getattr(self._services, "policy", None) if self._services is not None else None
        if policy is None:
            return True
        try:
            refusal = getattr(policy, check)(str(self.path))
        except Exception as exc:  # noqa: BLE001 - policy failure denies by default
            self._warn(exc)
            return False
        if refusal:
            if not self._warned:
                self._warned = True
                logger.info("options-lab storage %s denied by host policy; continuing without it", check)
            return False
        return True

    def _warn(self, exc: BaseException) -> None:
        if not self._warned:
            self._warned = True
            logger.warning("options-lab storage unavailable (%s); continuing without it", type(exc).__name__)

    def _connect(self) -> sqlite3.Connection:
        self.directory.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=5.0)
        for statement in _SCHEMA:
            conn.execute(statement)
        return conn

    # -- response cache --------------------------------------------------------------

    def get(self, key: str, ttl: float) -> tuple[object, bool] | None:
        """Return ``(value, fresh)`` or None when absent, denied or unreadable."""
        if ttl <= 0 or not self._allowed("check_read"):
            return None
        try:
            if not self.path.is_file():
                return None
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
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO cache (key, value, created_at, expires_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                    "created_at = excluded.created_at, expires_at = excluded.expires_at",
                    (key, payload, now, now + float(ttl)),
                )
                conn.execute("DELETE FROM cache WHERE expires_at < ?", (now - 86400.0,))
            return True
        except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
            self._warn(exc)
            return False

    def delete(self, key: str) -> None:
        if not self._allowed("check_write"):
            return
        try:
            with self._connect() as conn:
                conn.execute("DELETE FROM cache WHERE key = ?", (key,))
        except (sqlite3.Error, OSError) as exc:
            self._warn(exc)

    # -- IV snapshot history ---------------------------------------------------------

    def record_snapshot(
        self,
        symbol: str,
        source: str,
        obs_date: str,
        atm_iv: float,
        underlying_price: float | None,
    ) -> bool:
        """Upsert one day's ATM-IV snapshot; returns False when storage is denied/unusable."""
        if not self._allowed("check_write"):
            return False
        try:
            now = float(self._clock())
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO iv_history "
                    "(symbol, source, obs_date, atm_iv, underlying_price, recorded_at) "
                    "VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(symbol, source, obs_date) DO UPDATE SET "
                    "atm_iv = excluded.atm_iv, underlying_price = excluded.underlying_price, "
                    "recorded_at = excluded.recorded_at",
                    (
                        str(symbol),
                        str(source),
                        str(obs_date),
                        float(atm_iv),
                        None if underlying_price is None else float(underlying_price),
                        now,
                    ),
                )
            return True
        except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
            self._warn(exc)
            return False

    def snapshot_history(
        self, symbol: str, source: str, start_date: str, end_date: str
    ) -> list[dict[str, Any]] | None:
        """Daily snapshots for one symbol/source in ``[start_date, end_date]``, ascending."""
        if not self._allowed("check_read"):
            return None
        try:
            if not self.path.is_file():
                return None
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT obs_date, atm_iv, underlying_price FROM iv_history "
                    "WHERE symbol = ? AND source = ? AND obs_date >= ? AND obs_date <= ? "
                    "ORDER BY obs_date ASC",
                    (str(symbol), str(source), str(start_date), str(end_date)),
                ).fetchall()
            return [
                {"date": str(day), "atm_iv": float(iv), "underlying_price": price}
                for day, iv, price in rows
            ]
        except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
            self._warn(exc)
            return None
