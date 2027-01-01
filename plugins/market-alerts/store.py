"""SQLite storage for market-alerts: cache, watches, rules and the alert log.

One file, ``market-alerts.sqlite3``, under ``services.data_dir``. Before the file is
opened, ``services.policy.check_read`` and ``check_write`` are asked about the exact path;
a refusal raises ``StoreError`` and nothing is read or written. No other path is touched
and nothing here uses the network.

Tables
------
``cache``   quote/history responses (JSON value + fetch/expiry timestamps).
``watches`` the symbols and FX pairs the user follows.
``rules``   alert rules bound to a watch with per-rule cooldown, quiet-hours flag and
            dedupe/evaluation state (current state, pending quiet-hours trigger, last
            event key, last alert time, last value/note).
``alerts``  the log of alerts emitted by ``alerts_check`` (what its ready-to-send text
            carried). It is a record of emitted text, not proof of delivery: this plugin
            never pushes a notification itself.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

DB_NAME = "market-alerts.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    fetched_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS watches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL UNIQUE,
    asset_class TEXT NOT NULL CHECK (asset_class IN ('crypto', 'fx', 'equity')),
    label TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    watch_id INTEGER NOT NULL REFERENCES watches(id) ON DELETE CASCADE,
    rule_type TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    params TEXT NOT NULL,
    cooldown_minutes INTEGER,
    respect_quiet_hours INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    state INTEGER NOT NULL DEFAULT 0,
    pending_alert INTEGER NOT NULL DEFAULT 0,
    pending_since REAL,
    last_event_key TEXT,
    last_value REAL,
    last_alert_type TEXT,
    last_alert_at REAL,
    last_triggered_at REAL,
    last_checked_at TEXT,
    last_note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id INTEGER,
    watch_id INTEGER,
    symbol TEXT NOT NULL,
    rule_type TEXT NOT NULL,
    alert_type TEXT NOT NULL CHECK (alert_type IN ('triggered', 'still_triggered', 'resolved')),
    value REAL,
    condition TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL,
    deferred INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    created_ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alerts_created ON alerts(created_ts DESC);
CREATE INDEX IF NOT EXISTS idx_alerts_symbol ON alerts(symbol);
CREATE INDEX IF NOT EXISTS idx_rules_watch ON rules(watch_id);
"""

RULE_COLUMNS = (
    "id",
    "watch_id",
    "rule_type",
    "label",
    "params",
    "cooldown_minutes",
    "respect_quiet_hours",
    "enabled",
    "state",
    "pending_alert",
    "pending_since",
    "last_event_key",
    "last_value",
    "last_alert_type",
    "last_alert_at",
    "last_triggered_at",
    "last_checked_at",
    "last_note",
    "created_at",
    "updated_at",
)

#: Columns a caller may change through ``update_rule_fields``.
RULE_UPDATE_FIELDS = (
    "label",
    "params",
    "cooldown_minutes",
    "respect_quiet_hours",
    "enabled",
    "state",
    "pending_alert",
    "pending_since",
    "last_event_key",
    "last_value",
    "last_alert_type",
    "last_alert_at",
    "last_triggered_at",
    "last_checked_at",
    "last_note",
    "updated_at",
)

_STATE_FIELDS = (
    "state",
    "pending_alert",
    "pending_since",
    "last_event_key",
    "last_value",
    "last_alert_type",
    "last_alert_at",
    "last_triggered_at",
    "last_checked_at",
    "last_note",
)


class StoreError(RuntimeError):
    """The plugin database could not be opened or written."""

    def __init__(self, message: str, *, reason: str = "storage") -> None:
        super().__init__(message)
        self.reason = reason  # storage | policy


def iso_from_ts(timestamp: float | None) -> str | None:
    """UTC ISO 8601 (second precision) for a Unix timestamp, or None."""
    if timestamp is None:
        return None
    return (
        datetime.fromtimestamp(float(timestamp), tz=timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def db_path(services: Any) -> Path:
    """The plugin database path under ``services.data_dir`` (never anywhere else)."""
    try:
        data_dir = services.data_dir
    except Exception as exc:  # noqa: BLE001 - services may be missing or guarded
        raise StoreError(
            "plugin data directory is unavailable; market-alerts stores its state under "
            "services.data_dir",
            reason="storage",
        ) from exc
    if data_dir is None:
        raise StoreError(
            "plugin data directory is unavailable; market-alerts stores its state under "
            "services.data_dir",
            reason="storage",
        )
    return Path(data_dir) / DB_NAME


def _check_policy(services: Any, path: Path) -> None:
    policy = getattr(services, "policy", None) if services is not None else None
    if policy is None:
        return
    for check in ("check_read", "check_write"):
        try:
            method = getattr(policy, check, None)
            refusal = method(str(path)) if method is not None else None
        except Exception as exc:  # noqa: BLE001 - policy failure denies by default
            raise StoreError(
                f"storage policy check failed for the plugin database ({type(exc).__name__})",
                reason="policy",
            ) from exc
        if refusal:
            raise StoreError(
                f"storage policy denied access to the plugin database: {refusal}",
                reason="policy",
            )


@contextmanager
def open_db(services: Any) -> Iterator[sqlite3.Connection]:
    """Open (creating the schema on first use) the plugin database, commit, close."""
    path = db_path(services)
    _check_policy(services, path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=10)
    except (OSError, sqlite3.Error) as exc:
        raise StoreError(f"could not open the plugin database ({type(exc).__name__})") from exc
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(SCHEMA)
        yield conn
        conn.commit()
    except StoreError:
        conn.rollback()
        raise
    except sqlite3.Error as exc:
        conn.rollback()
        raise StoreError(f"plugin database error ({type(exc).__name__})") from exc
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


# ── response cache ─────────────────────────────────────────────────────────────


def cache_get(conn: sqlite3.Connection, key: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT value, fetched_at, expires_at FROM cache WHERE key = ?", (key,)
    ).fetchone()
    if row is None:
        return None
    try:
        value = json.loads(row["value"])
    except (ValueError, TypeError):
        return None
    return {
        "value": value,
        "fetched_at": float(row["fetched_at"]),
        "expires_at": float(row["expires_at"]),
    }


def cache_set(
    conn: sqlite3.Connection, key: str, value: Any, *, now_ts: float, ttl_seconds: float
) -> None:
    if ttl_seconds <= 0:
        return
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    conn.execute(
        "INSERT INTO cache (key, value, fetched_at, expires_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
        "fetched_at = excluded.fetched_at, expires_at = excluded.expires_at",
        (key, payload, float(now_ts), float(now_ts) + float(ttl_seconds)),
    )
    # Opportunistic pruning of entries that expired more than a day ago.
    conn.execute("DELETE FROM cache WHERE expires_at < ?", (float(now_ts) - 86400.0,))


def cache_clear(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM cache")


# ── watches ────────────────────────────────────────────────────────────────────


def _raw_watch(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "symbol": str(row["symbol"]),
        "asset_class": str(row["asset_class"]),
        "label": str(row["label"] or ""),
        "created_at": str(row["created_at"]),
    }


def public_watch(
    raw: dict[str, Any], *, rule_count: int | None = None, enabled_rules: int | None = None
) -> dict[str, Any]:
    out = {
        "id": raw["id"],
        "symbol": raw["symbol"],
        "asset_class": raw["asset_class"],
        "label": raw.get("label") or "",
        "created_at": raw.get("created_at"),
    }
    if rule_count is not None:
        out["rule_count"] = int(rule_count)
    if enabled_rules is not None:
        out["enabled_rules"] = int(enabled_rules)
    return out


def fetch_watches(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM watches ORDER BY id").fetchall()
    return [_raw_watch(row) for row in rows]


def get_watch(conn: sqlite3.Connection, watch_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM watches WHERE id = ?", (int(watch_id),)).fetchone()
    return _raw_watch(row) if row is not None else None


def find_watch(conn: sqlite3.Connection, symbol: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM watches WHERE symbol = ? COLLATE NOCASE", (str(symbol),)
    ).fetchone()
    return _raw_watch(row) if row is not None else None


def add_watch(
    conn: sqlite3.Connection,
    *,
    symbol: str,
    asset_class: str,
    label: str = "",
    created_at: str,
) -> dict[str, Any]:
    cursor = conn.execute(
        "INSERT INTO watches (symbol, asset_class, label, created_at) VALUES (?, ?, ?, ?)",
        (str(symbol), str(asset_class), str(label or ""), created_at),
    )
    row = conn.execute("SELECT * FROM watches WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return _raw_watch(row)


def update_watch_label(conn: sqlite3.Connection, watch_id: int, label: str) -> dict[str, Any] | None:
    conn.execute("UPDATE watches SET label = ? WHERE id = ?", (str(label or ""), int(watch_id)))
    return get_watch(conn, watch_id)


def remove_watch(conn: sqlite3.Connection, watch_id: int) -> tuple[dict[str, Any] | None, int]:
    watch = get_watch(conn, watch_id)
    if watch is None:
        return None, 0
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM rules WHERE watch_id = ?", (int(watch_id),)
    ).fetchone()["n"]
    conn.execute("DELETE FROM rules WHERE watch_id = ?", (int(watch_id),))
    conn.execute("DELETE FROM watches WHERE id = ?", (int(watch_id),))
    return watch, int(count)


def rule_counts(conn: sqlite3.Connection) -> dict[int, tuple[int, int]]:
    rows = conn.execute(
        "SELECT watch_id, COUNT(*) AS total, SUM(enabled) AS enabled FROM rules GROUP BY watch_id"
    ).fetchall()
    return {
        int(row["watch_id"]): (int(row["total"] or 0), int(row["enabled"] or 0)) for row in rows
    }


# ── rules ──────────────────────────────────────────────────────────────────────


def _raw_rule(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())
    try:
        params = json.loads(row["params"] or "{}")
    except (ValueError, TypeError):
        params = {}
    if not isinstance(params, dict):
        params = {}
    raw: dict[str, Any] = {
        "id": int(row["id"]),
        "watch_id": int(row["watch_id"]),
        "rule_type": str(row["rule_type"]),
        "label": str(row["label"] or ""),
        "params": params,
        "cooldown_minutes": (
            None if row["cooldown_minutes"] is None else int(row["cooldown_minutes"])
        ),
        "respect_quiet_hours": bool(row["respect_quiet_hours"]),
        "enabled": bool(row["enabled"]),
        "state": int(row["state"] or 0),
        "pending_alert": int(row["pending_alert"] or 0),
        "pending_since": row["pending_since"],
        "last_event_key": row["last_event_key"],
        "last_value": row["last_value"],
        "last_alert_type": row["last_alert_type"],
        "last_alert_at": row["last_alert_at"],
        "last_triggered_at": row["last_triggered_at"],
        "last_checked_at": row["last_checked_at"],
        "last_note": row["last_note"],
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }
    if "symbol" in keys:
        raw["symbol"] = str(row["symbol"])
    if "asset_class" in keys:
        raw["asset_class"] = str(row["asset_class"])
    if "watch_label" in keys:
        raw["watch_label"] = str(row["watch_label"] or "")
    return raw


_RULE_SELECT = (
    "SELECT r.*, w.symbol AS symbol, w.asset_class AS asset_class, "
    "w.label AS watch_label FROM rules r JOIN watches w ON w.id = r.watch_id"
)


def fetch_rules(
    conn: sqlite3.Connection, *, enabled_only: bool = False, watch_id: int | None = None
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    values: list[Any] = []
    if enabled_only:
        clauses.append("r.enabled = 1")
    if watch_id is not None:
        clauses.append("r.watch_id = ?")
        values.append(int(watch_id))
    sql = _RULE_SELECT + (" WHERE " + " AND ".join(clauses) if clauses else "") + " ORDER BY r.id"
    return [_raw_rule(row) for row in conn.execute(sql, values).fetchall()]


def get_rule(conn: sqlite3.Connection, rule_id: int) -> dict[str, Any] | None:
    row = conn.execute(_RULE_SELECT + " WHERE r.id = ?", (int(rule_id),)).fetchone()
    return _raw_rule(row) if row is not None else None


def add_rule(
    conn: sqlite3.Connection,
    *,
    watch_id: int,
    rule_type: str,
    label: str,
    params: dict[str, Any],
    cooldown_minutes: int | None,
    respect_quiet_hours: bool,
    enabled: bool,
    created_at: str,
) -> dict[str, Any]:
    cursor = conn.execute(
        "INSERT INTO rules (watch_id, rule_type, label, params, cooldown_minutes, "
        "respect_quiet_hours, enabled, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            int(watch_id),
            str(rule_type),
            str(label or ""),
            json.dumps(params, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
            None if cooldown_minutes is None else int(cooldown_minutes),
            1 if respect_quiet_hours else 0,
            1 if enabled else 0,
            created_at,
            created_at,
        ),
    )
    rule = get_rule(conn, int(cursor.lastrowid))
    assert rule is not None
    return rule


def update_rule_fields(
    conn: sqlite3.Connection, rule_id: int, changes: dict[str, Any]
) -> dict[str, Any] | None:
    unknown = set(changes) - set(RULE_UPDATE_FIELDS)
    if unknown:
        raise ValueError(f"Unknown rule field(s): {', '.join(sorted(unknown))}")
    if not changes:
        return get_rule(conn, rule_id)
    assignments: list[str] = []
    values: list[Any] = []
    for name, value in changes.items():
        if name == "params":
            value = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        elif name in ("respect_quiet_hours", "enabled", "state", "pending_alert"):
            value = 1 if value else 0
        assignments.append(f"{name} = ?")
        values.append(value)
    values.append(int(rule_id))
    conn.execute(f"UPDATE rules SET {', '.join(assignments)} WHERE id = ?", values)
    return get_rule(conn, rule_id)


def reset_rule_state(conn: sqlite3.Connection, rule_id: int, *, updated_at: str) -> dict[str, Any] | None:
    changes: dict[str, Any] = {name: None for name in _STATE_FIELDS}
    changes["state"] = 0
    changes["pending_alert"] = 0
    changes["updated_at"] = updated_at
    return update_rule_fields(conn, rule_id, changes)


def remove_rule(conn: sqlite3.Connection, rule_id: int) -> dict[str, Any] | None:
    rule = get_rule(conn, rule_id)
    if rule is None:
        return None
    conn.execute("DELETE FROM rules WHERE id = ?", (int(rule_id),))
    return rule


# ── alert log ──────────────────────────────────────────────────────────────────


def insert_alert(conn: sqlite3.Connection, alert: dict[str, Any], *, now_ts: float) -> int:
    cursor = conn.execute(
        "INSERT INTO alerts (rule_id, watch_id, symbol, rule_type, alert_type, value, "
        "condition, note, message, deferred, created_at, created_ts) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            alert.get("rule_id"),
            alert.get("watch_id"),
            str(alert.get("symbol") or ""),
            str(alert.get("rule_type") or ""),
            str(alert.get("type") or "triggered"),
            alert.get("value"),
            str(alert.get("condition") or ""),
            str(alert.get("note") or ""),
            str(alert.get("message") or ""),
            1 if alert.get("deferred") else 0,
            str(alert.get("at") or iso_from_ts(now_ts)),
            float(now_ts),
        ),
    )
    return int(cursor.lastrowid)


def _public_alert(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "rule_id": None if row["rule_id"] is None else int(row["rule_id"]),
        "watch_id": None if row["watch_id"] is None else int(row["watch_id"]),
        "symbol": str(row["symbol"]),
        "rule_type": str(row["rule_type"]),
        "type": str(row["alert_type"]),
        "condition": str(row["condition"]),
        "value": row["value"],
        "note": str(row["note"] or ""),
        "message": str(row["message"]),
        "deferred": bool(row["deferred"]),
        "at": str(row["created_at"]),
    }


def fetch_alerts(
    conn: sqlite3.Connection,
    *,
    limit: int = 20,
    symbol: str | None = None,
    alert_type: str | None = None,
    since_ts: float | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    values: list[Any] = []
    if symbol:
        clauses.append("symbol = ? COLLATE NOCASE")
        values.append(str(symbol))
    if alert_type:
        clauses.append("alert_type = ?")
        values.append(str(alert_type))
    if since_ts is not None:
        clauses.append("created_ts >= ?")
        values.append(float(since_ts))
    sql = "SELECT * FROM alerts"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY created_ts DESC, id DESC LIMIT ?"
    values.append(int(limit))
    return [_public_alert(row) for row in conn.execute(sql, values).fetchall()]


def count_alerts(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) AS n FROM alerts").fetchone()
    return int(row["n"] or 0)
