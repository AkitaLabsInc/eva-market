"""SQLite state for defi-yields: response cache, watch list and alert state.

Everything lives in one file, ``defi-yields.sqlite3``, under ``services.data_dir``
(created on demand). No other paths are written and nothing here touches the
network.

Tables
------
``cache``   one row per DeFiLlama dataset (raw JSON body + fetch time).
``watches`` the user's APY and peg-deviation watches with their last evaluation
            and alert state; ``state`` is 1 while the condition is met.
``meta``    reserved for small key/value bookkeeping.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator

DB_NAME = "defi-yields.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    fetched_at REAL NOT NULL,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS watches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('apy', 'peg')),
    target TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    min_apy REAL,
    max_apy REAL,
    max_deviation_pct REAL,
    cooldown_minutes INTEGER NOT NULL DEFAULT 360,
    enabled INTEGER NOT NULL DEFAULT 1,
    state INTEGER NOT NULL DEFAULT 0,
    last_value REAL,
    last_alert_kind TEXT,
    last_alert_at REAL,
    last_checked_at TEXT,
    last_note TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (kind, target)
);
"""

WATCH_KINDS = ("apy", "peg")
#: Columns a caller may change through ``update_watch``.
WATCH_UPDATE_FIELDS = (
    "label",
    "min_apy",
    "max_apy",
    "max_deviation_pct",
    "cooldown_minutes",
    "enabled",
    "state",
    "last_value",
    "last_alert_kind",
    "last_alert_at",
    "last_checked_at",
    "last_note",
)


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


@contextmanager
def open_db(data_dir: object) -> Iterator[sqlite3.Connection]:
    """Open (creating the schema on first use) the plugin database, commit, close."""
    directory = Path(data_dir)
    directory.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(directory / DB_NAME), timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.executescript(SCHEMA)
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


# ── response cache ─────────────────────────────────────────────────────────────


def cache_get(conn: sqlite3.Connection, key: str) -> dict | None:
    row = conn.execute(
        "SELECT url, fetched_at, body FROM cache WHERE key = ?", (key,)
    ).fetchone()
    if row is None:
        return None
    return {
        "url": str(row["url"]),
        "fetched_at": float(row["fetched_at"]),
        "body": str(row["body"]),
    }


def cache_set(
    conn: sqlite3.Connection, key: str, url: str, fetched_at: float, body: str
) -> None:
    conn.execute(
        "INSERT INTO cache (key, url, fetched_at, body) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET url = excluded.url, "
        "fetched_at = excluded.fetched_at, body = excluded.body",
        (key, url, float(fetched_at), body),
    )


def cache_delete(conn: sqlite3.Connection, key: str) -> None:
    conn.execute("DELETE FROM cache WHERE key = ?", (key,))


# ── watches ────────────────────────────────────────────────────────────────────


def _raw_watch(row: sqlite3.Row) -> dict:
    return {
        "id": int(row["id"]),
        "kind": str(row["kind"]),
        "target": str(row["target"]),
        "label": str(row["label"] or ""),
        "min_apy": row["min_apy"],
        "max_apy": row["max_apy"],
        "max_deviation_pct": row["max_deviation_pct"],
        "cooldown_minutes": int(row["cooldown_minutes"] or 0),
        "enabled": bool(row["enabled"]),
        "state": int(row["state"] or 0),
        "last_value": row["last_value"],
        "last_alert_kind": row["last_alert_kind"],
        "last_alert_at": row["last_alert_at"],
        "last_checked_at": row["last_checked_at"],
        "last_note": row["last_note"],
        "created_at": str(row["created_at"]),
    }


def public_watch(raw: dict) -> dict:
    """The shape returned by ``defi_watch`` and used in poll alerts."""
    return {
        "id": raw["id"],
        "kind": raw["kind"],
        "target": raw["target"],
        "label": raw.get("label") or "",
        "min_apy": raw.get("min_apy"),
        "max_apy": raw.get("max_apy"),
        "max_deviation_pct": raw.get("max_deviation_pct"),
        "cooldown_minutes": raw["cooldown_minutes"],
        "enabled": bool(raw.get("enabled")),
        "state": "triggered" if raw.get("state") else "ok",
        "last_value": raw.get("last_value"),
        "last_alert_kind": raw.get("last_alert_kind"),
        "last_alert_at": iso_from_ts(raw.get("last_alert_at")),
        "last_checked_at": raw.get("last_checked_at"),
        "last_note": raw.get("last_note"),
        "created_at": raw.get("created_at"),
    }


def fetch_watches(conn: sqlite3.Connection, *, enabled_only: bool = False) -> list[dict]:
    sql = "SELECT * FROM watches"
    if enabled_only:
        sql += " WHERE enabled = 1"
    sql += " ORDER BY id"
    return [_raw_watch(row) for row in conn.execute(sql).fetchall()]


def list_watches(conn: sqlite3.Connection) -> list[dict]:
    return [public_watch(raw) for raw in fetch_watches(conn)]


def get_watch(conn: sqlite3.Connection, watch_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM watches WHERE id = ?", (int(watch_id),)).fetchone()
    return _raw_watch(row) if row is not None else None


def find_watch(conn: sqlite3.Connection, kind: str, target: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM watches WHERE kind = ? AND target = ?", (kind, str(target))
    ).fetchone()
    return _raw_watch(row) if row is not None else None


def add_watch(
    conn: sqlite3.Connection,
    *,
    kind: str,
    target: str,
    label: str = "",
    min_apy: float | None = None,
    max_apy: float | None = None,
    max_deviation_pct: float | None = None,
    cooldown_minutes: int = 360,
    created_at: str | None = None,
) -> dict:
    """Insert a watch; raises ValueError for an unknown kind or duplicate target."""
    if kind not in WATCH_KINDS:
        raise ValueError(f"Unknown watch kind {kind!r}; use apy or peg.")
    created = created_at or iso_from_ts(datetime.now(timezone.utc).timestamp())
    cursor = conn.execute(
        "INSERT INTO watches (kind, target, label, min_apy, max_apy, max_deviation_pct, "
        "cooldown_minutes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            kind,
            str(target),
            str(label or ""),
            min_apy,
            max_apy,
            max_deviation_pct,
            int(cooldown_minutes),
            created,
        ),
    )
    row = conn.execute("SELECT * FROM watches WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return _raw_watch(row)


def update_watch(conn: sqlite3.Connection, watch_id: int, changes: dict) -> dict | None:
    """Update allowed columns; returns the raw watch after the change (None if missing)."""
    unknown = set(changes) - set(WATCH_UPDATE_FIELDS)
    if unknown:
        raise ValueError(f"Unknown watch field(s): {', '.join(sorted(unknown))}")
    if not changes:
        return get_watch(conn, watch_id)
    assignments = ", ".join(f"{name} = ?" for name in changes)
    values = []
    for name in changes:
        value = changes[name]
        if name == "enabled":
            value = 1 if value else 0
        elif name == "state":
            value = 1 if value else 0
        values.append(value)
    values.append(int(watch_id))
    conn.execute(f"UPDATE watches SET {assignments} WHERE id = ?", values)
    return get_watch(conn, watch_id)


def remove_watch(conn: sqlite3.Connection, watch_id: int) -> dict | None:
    watch = get_watch(conn, watch_id)
    if watch is None:
        return None
    conn.execute("DELETE FROM watches WHERE id = ?", (int(watch_id),))
    return watch


# ── condition evaluation ───────────────────────────────────────────────────────


def evaluate_condition(
    watch: dict,
    *,
    pool: dict | None = None,
    asset: dict | None = None,
) -> tuple[bool | None, float | None, str]:
    """Evaluate one watch against current data.

    Returns ``(triggered, value, note)``. ``triggered is None`` means the watch
    cannot be evaluated right now (missing data, no quote, unsupported peg);
    callers keep the previous state and skip alerting.
    """
    kind = watch.get("kind")
    if kind == "apy":
        if pool is None:
            return None, None, "pool not found in DeFiLlama yields data"
        apy = pool.get("apy")
        if apy is None:
            return None, None, "pool APY unavailable"
        value = float(apy)
        min_apy = watch.get("min_apy")
        max_apy = watch.get("max_apy")
        triggered = True
        if min_apy is not None and value < float(min_apy):
            triggered = False
        if max_apy is not None and value > float(max_apy):
            triggered = False
        meta = pool.get("pool_meta")
        meta_text = f" ({meta})" if meta else ""
        note = (
            f"{pool.get('project') or 'pool'} {pool.get('symbol') or ''}{meta_text} "
            f"on {pool.get('chain') or 'unknown chain'} — APY {value:.2f}%"
        )
        return triggered, value, note
    if kind == "peg":
        if asset is None:
            return None, None, "stablecoin not found in DeFiLlama stablecoins data"
        if asset.get("peg_type") != "peggedUSD":
            return (
                None,
                None,
                "peg deviation is only evaluated for peggedUSD stablecoins",
            )
        price = asset.get("price")
        if price is None:
            return None, None, "stablecoin price quote unavailable"
        deviation = (float(price) - 1.0) * 100.0
        threshold = watch.get("max_deviation_pct")
        if threshold is None:
            threshold = 1.0
        triggered = abs(deviation) >= float(threshold)
        note = (
            f"{asset.get('name') or 'stablecoin'} ({asset.get('symbol') or asset.get('id')}) "
            f"— price ${float(price):.6g}, deviation {deviation:+.2f}%"
        )
        return triggered, deviation, note
    return None, None, f"unknown watch kind {kind!r}"


def condition_text(watch: dict) -> str:
    """A short human description of the condition a watch checks."""
    if watch.get("kind") == "apy":
        min_apy = watch.get("min_apy")
        max_apy = watch.get("max_apy")
        if min_apy is not None and max_apy is not None:
            return f"APY between {float(min_apy):.2f}% and {float(max_apy):.2f}%"
        if min_apy is not None:
            return f"APY ≥ {float(min_apy):.2f}%"
        if max_apy is not None:
            return f"APY ≤ {float(max_apy):.2f}%"
        return "APY condition"
    threshold = watch.get("max_deviation_pct")
    if threshold is None:
        threshold = 1.0
    return f"|deviation| ≥ {float(threshold):.2f}%"


def apply_result(
    conn: sqlite3.Connection,
    watch: dict,
    triggered: bool | None,
    value: float | None,
    note: str,
    *,
    repeat_alerts: bool,
    now_ts: float,
) -> dict | None:
    """Update one watch's state from an evaluation and return an alert if changed.

    * ``triggered is None``: no state change, only ``last_checked_at``/``last_note``.
    * false → true: ``triggered`` alert.
    * true → false: ``resolved`` alert.
    * true → true: nothing, unless ``repeat_alerts`` is true and the watch's
      cooldown has elapsed since its last alert (``still_triggered``).
    * false → false: nothing.
    """
    watch_id = int(watch["id"])
    now_iso = iso_from_ts(now_ts)
    previous = bool(watch.get("state"))
    last_alert_at = watch.get("last_alert_at")
    cooldown_minutes = int(watch.get("cooldown_minutes") or 0)
    alert_type: str | None = None
    new_state = 1 if previous else 0
    last_alert_kind = watch.get("last_alert_kind")
    new_last_alert_at = last_alert_at

    if triggered is None:
        conn.execute(
            "UPDATE watches SET last_checked_at = ?, last_note = ? WHERE id = ?",
            (now_iso, note, watch_id),
        )
        return None

    if triggered and not previous:
        alert_type = "triggered"
        new_state = 1
        last_alert_kind = "triggered"
        new_last_alert_at = now_ts
    elif not triggered and previous:
        alert_type = "resolved"
        new_state = 0
        last_alert_kind = "resolved"
        new_last_alert_at = now_ts
    elif triggered and previous:
        new_state = 1
        elapsed_ok = last_alert_at is None or cooldown_minutes <= 0 or (
            now_ts - float(last_alert_at) >= cooldown_minutes * 60
        )
        if repeat_alerts and elapsed_ok:
            alert_type = "still_triggered"
            last_alert_kind = "still_triggered"
            new_last_alert_at = now_ts
    else:
        new_state = 0

    conn.execute(
        "UPDATE watches SET state = ?, last_value = ?, last_checked_at = ?, last_note = ?, "
        "last_alert_kind = ?, last_alert_at = ? WHERE id = ?",
        (
            new_state,
            value,
            now_iso,
            note,
            last_alert_kind,
            new_last_alert_at,
            watch_id,
        ),
    )
    if alert_type is None:
        return None
    return {
        "type": alert_type,
        "kind": watch.get("kind"),
        "watch_id": watch_id,
        "target": watch.get("target"),
        "label": watch.get("label") or "",
        "value": value,
        "min_apy": watch.get("min_apy"),
        "max_apy": watch.get("max_apy"),
        "max_deviation_pct": watch.get("max_deviation_pct"),
        "condition": condition_text(watch),
        "note": note,
        "at": now_iso,
    }
