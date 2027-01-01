"""SQLite storage for home-security.

One database lives under ``services.data_dir/home_security.db``. It holds the normalised
site configuration, runtime alarm state, credentials (PBKDF2 hashes only), rules,
incidents/evidence and an append-only event log. Triggers reject UPDATE and DELETE on
``events``; the audit trail can only grow.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from typing import Any, Iterator

from .constants import DB_FILENAME
from .timeutil import iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS site (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    name TEXT NOT NULL,
    address TEXT,
    country TEXT NOT NULL,
    country_name TEXT,
    timezone TEXT NOT NULL,
    dial_number TEXT NOT NULL,
    dial_plan_json TEXT NOT NULL,
    defaults_json TEXT NOT NULL,
    notifiers_json TEXT NOT NULL,
    escalation_json TEXT NOT NULL,
    authority_gateway_json TEXT,
    config_json TEXT NOT NULL,
    source_path TEXT,
    imported_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS zones (
    zone_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    entry_delay INTEGER NOT NULL,
    entry_delay_set INTEGER NOT NULL,
    exit_delay INTEGER NOT NULL,
    exit_delay_set INTEGER NOT NULL,
    life_safety INTEGER NOT NULL,
    modes_json TEXT NOT NULL,
    position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sensors (
    sensor_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    zone_id TEXT NOT NULL REFERENCES zones(zone_id),
    type TEXT NOT NULL,
    entry_delay INTEGER NOT NULL,
    exit_delay INTEGER NOT NULL,
    exit_delay_set INTEGER NOT NULL,
    life_safety INTEGER NOT NULL,
    pets INTEGER NOT NULL,
    enabled INTEGER NOT NULL,
    modes_json TEXT NOT NULL,
    state TEXT NOT NULL,
    active INTEGER NOT NULL,
    online INTEGER NOT NULL,
    tamper INTEGER NOT NULL,
    battery INTEGER,
    last_seen INTEGER NOT NULL,
    last_change INTEGER NOT NULL,
    position INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sensors_zone ON sensors(zone_id);
CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    zone_id TEXT,
    driver TEXT NOT NULL,
    webhook_url TEXT,
    token_env TEXT,
    state TEXT NOT NULL,
    details_json TEXT NOT NULL,
    pulse_until INTEGER,
    last_command TEXT,
    updated_at INTEGER,
    position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS contacts (
    contact_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    phone TEXT NOT NULL,
    role TEXT NOT NULL,
    priority INTEGER NOT NULL,
    keyholder INTEGER NOT NULL,
    channels_json TEXT NOT NULL,
    notify_url TEXT,
    email TEXT,
    position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS call_tree (
    position INTEGER PRIMARY KEY,
    contact_id TEXT NOT NULL REFERENCES contacts(contact_id),
    delay_seconds INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    active INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS credentials (
    credential_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    label TEXT NOT NULL,
    duress INTEGER NOT NULL,
    hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    iterations INTEGER NOT NULL,
    active INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_credentials_user ON credentials(user_id);
CREATE TABLE IF NOT EXISTS schedules (
    schedule_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    action TEXT NOT NULL,
    mode TEXT,
    days_json TEXT NOT NULL,
    at_time TEXT NOT NULL,
    timezone TEXT NOT NULL,
    window_seconds INTEGER NOT NULL,
    enabled INTEGER NOT NULL,
    last_triggered_on TEXT,
    last_triggered_at INTEGER,
    position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS rules (
    rule_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    trigger_json TEXT NOT NULL,
    actions_json TEXT NOT NULL,
    cooldown_seconds INTEGER NOT NULL,
    priority INTEGER NOT NULL,
    enabled INTEGER NOT NULL,
    builtin INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS rule_fires (
    rule_id TEXT NOT NULL,
    dedupe_key TEXT NOT NULL,
    event_id INTEGER,
    last_fired_at INTEGER NOT NULL,
    fire_count INTEGER NOT NULL,
    PRIMARY KEY (rule_id, dedupe_key)
);
CREATE TABLE IF NOT EXISTS alarm_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    mode TEXT NOT NULL DEFAULT 'disarmed',
    state TEXT NOT NULL DEFAULT 'idle',
    alarm_type TEXT,
    severity TEXT NOT NULL DEFAULT 'info',
    trigger_sensor TEXT,
    trigger_zone TEXT,
    exit_deadline INTEGER,
    entry_deadline INTEGER,
    alarm_at INTEGER,
    escalation_due_at INTEGER,
    acknowledged_at INTEGER,
    resolved_at INTEGER,
    incident_id TEXT,
    last_armed_mode TEXT,
    updated_at INTEGER NOT NULL,
    version INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS incidents (
    incident_id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    status TEXT NOT NULL,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    opened_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    closed_at INTEGER,
    trigger_event_id INTEGER,
    trigger_sensor TEXT,
    trigger_zone TEXT,
    alarm_type TEXT,
    authority_token TEXT,
    authority_confirmed_at INTEGER,
    authority_confirmed_by TEXT,
    authority_dial TEXT,
    authority_service TEXT,
    authority_service_number TEXT,
    authority_status TEXT NOT NULL DEFAULT 'not_confirmed',
    resolution TEXT,
    metadata_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_incidents_updated ON incidents(updated_at);
CREATE TABLE IF NOT EXISTS incident_evidence (
    evidence_id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id TEXT NOT NULL REFERENCES incidents(incident_id),
    kind TEXT NOT NULL,
    ref_id INTEGER,
    sensor_id TEXT,
    zone_id TEXT,
    ts INTEGER NOT NULL,
    summary TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_evidence_incident ON incident_evidence(incident_id);
CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL,
    zone_id TEXT,
    sensor_id TEXT,
    incident_id TEXT,
    actor TEXT,
    summary TEXT NOT NULL,
    data_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind);
CREATE INDEX IF NOT EXISTS idx_events_incident ON events(incident_id);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events is append-only');
END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events is append-only');
END;
CREATE TABLE IF NOT EXISTS auth_guard (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    first_failed_at INTEGER,
    last_failed_at INTEGER,
    locked_until INTEGER
);
"""

_STATE_FIELDS = (
    "mode", "state", "alarm_type", "severity", "trigger_sensor", "trigger_zone",
    "exit_deadline", "entry_deadline", "alarm_at", "escalation_due_at",
    "acknowledged_at", "resolved_at", "incident_id", "last_armed_mode",
    "updated_at", "version",
)


def db_path(data_dir: str | Path) -> Path:
    """Path to the plugin's SQLite file."""
    return Path(data_dir) / DB_FILENAME


def _connect(data_dir: Path) -> sqlite3.Connection:
    data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path(data_dir), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    # Schema creation is transactional so a fresh database costs one fsync, not one per table.
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'site'").fetchone() is None:
        conn.executescript("BEGIN;\n" + SCHEMA + "\nCOMMIT;")
    conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', '1')")
    conn.execute("INSERT OR IGNORE INTO alarm_state(id, updated_at) VALUES(1, 0)")
    conn.execute("INSERT OR IGNORE INTO auth_guard(id) VALUES(1)")
    conn.commit()
    return conn


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript("BEGIN;\n" + SCHEMA + "\nCOMMIT;")
    conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', '1')")
    conn.execute("INSERT OR IGNORE INTO alarm_state(id, updated_at) VALUES(1, 0)")
    conn.execute("INSERT OR IGNORE INTO auth_guard(id) VALUES(1)")
    conn.commit()


@contextmanager
def open_db(data_dir: str | Path) -> Iterator[sqlite3.Connection]:
    """Open the database, commit on clean exit, roll back and re-raise on error."""
    conn = _connect(Path(data_dir))
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ── event log ────────────────────────────────────────────────────────────────


def insert_event(
    conn: sqlite3.Connection,
    ts: int,
    kind: str,
    summary: str,
    *,
    severity: str = "info",
    zone_id: str | None = None,
    sensor_id: str | None = None,
    incident_id: str | None = None,
    actor: str | None = None,
    data: dict[str, Any] | None = None,
) -> int:
    """Append one event and return its id."""
    cur = conn.execute(
        """INSERT INTO events(ts, at, kind, severity, zone_id, sensor_id, incident_id, actor, summary, data_json)
           VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (int(ts), iso(int(ts)), kind, severity, zone_id, sensor_id, incident_id,
         actor, summary, json.dumps(data or {}, sort_keys=True, default=str)),
    )
    return int(cur.lastrowid)


def event_public(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    """Convert an event row to its API shape."""
    item = dict(row)
    payload = item.pop("data_json", "{}")
    try:
        item["data"] = json.loads(payload) if isinstance(payload, str) else (payload or {})
    except (TypeError, ValueError):
        item["data"] = {}
    item["id"] = item.pop("event_id", item.get("id"))
    return item


def get_event(conn: sqlite3.Connection, event_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM events WHERE event_id = ?", (int(event_id),)).fetchone()
    return event_public(row) if row else None


# ── alarm state ──────────────────────────────────────────────────────────────


def get_state(conn: sqlite3.Connection) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM alarm_state WHERE id = 1").fetchone()
    if row is None:  # defensive; _init_schema normally creates it
        conn.execute("INSERT INTO alarm_state(id, updated_at) VALUES(1, 0)")
        row = conn.execute("SELECT * FROM alarm_state WHERE id = 1").fetchone()
    return dict(row)


def update_state(conn: sqlite3.Connection, now: int, **fields: Any) -> dict[str, Any]:
    """Update whitelisted alarm_state fields, bump version and updated_at."""
    unknown = set(fields) - set(_STATE_FIELDS) - {"updated_at", "version"}
    if unknown:
        raise ValueError(f"Unknown alarm_state fields: {sorted(unknown)}")
    current = get_state(conn)
    merged = {key: fields[key] for key in fields if key in _STATE_FIELDS}
    merged["updated_at"] = int(now)
    merged["version"] = int(current.get("version", 0)) + 1
    columns = ", ".join(f"{key} = ?" for key in merged)
    conn.execute(f"UPDATE alarm_state SET {columns} WHERE id = 1", tuple(merged.values()))
    return get_state(conn)


# ── site/config reads ────────────────────────────────────────────────────────


def _json_load(value: str | None, default: Any = None) -> Any:
    if value is None:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def get_site(conn: sqlite3.Connection) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM site WHERE id = 1").fetchone()
    if row is None:
        return None
    site = dict(row)
    site["dial_plan"] = _json_load(site.pop("dial_plan_json", "{}"), {})
    site["defaults"] = _json_load(site.pop("defaults_json", "{}"), {})
    site["notifiers"] = _json_load(site.pop("notifiers_json", "[]"), [])
    site["escalation"] = _json_load(site.pop("escalation_json", "{}"), {})
    site["authority_gateway"] = _json_load(site.pop("authority_gateway_json", None), None)
    site["config"] = _json_load(site.pop("config_json", "{}"), {})
    return site


def get_zones(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM zones ORDER BY position, zone_id").fetchall()
    zones = []
    for row in rows:
        item = dict(row)
        item["modes"] = _json_load(item.pop("modes_json", "[]"), [])
        item["life_safety"] = bool(item["life_safety"])
        item["entry_delay_set"] = bool(item["entry_delay_set"])
        item["exit_delay_set"] = bool(item["exit_delay_set"])
        zones.append(item)
    return zones


def get_zone(conn: sqlite3.Connection, zone_id: str | None) -> dict[str, Any] | None:
    if not zone_id:
        return None
    row = conn.execute("SELECT * FROM zones WHERE zone_id = ?", (zone_id,)).fetchone()
    if row is None:
        return None
    for zone in get_zones(conn):
        if zone["zone_id"] == zone_id:
            return zone
    return None


def get_sensors(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM sensors ORDER BY position, sensor_id").fetchall()
    sensors = []
    for row in rows:
        item = dict(row)
        item["modes"] = _json_load(item.pop("modes_json", "[]"), [])
        item["active"] = bool(item["active"])
        item["life_safety"] = bool(item["life_safety"])
        item["pets"] = bool(item["pets"])
        item["enabled"] = bool(item["enabled"])
        item["online"] = bool(item["online"])
        item["tamper"] = bool(item["tamper"])
        item["exit_delay_set"] = bool(item["exit_delay_set"])
        sensors.append(item)
    return sensors


def get_sensor(conn: sqlite3.Connection, sensor_id: str | None) -> dict[str, Any] | None:
    if not sensor_id:
        return None
    for sensor in get_sensors(conn):
        if sensor["sensor_id"] == sensor_id:
            return sensor
    return None


def get_devices(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM devices ORDER BY position, device_id").fetchall()
    devices = []
    for row in rows:
        item = dict(row)
        item["details"] = _json_load(item.pop("details_json", "{}"), {})
        devices.append(item)
    return devices


def get_device(conn: sqlite3.Connection, device_id: str | None) -> dict[str, Any] | None:
    if not device_id:
        return None
    for device in get_devices(conn):
        if device["device_id"] == device_id:
            return device
    return None


def get_contacts(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM contacts ORDER BY priority, position, contact_id").fetchall()
    contacts = []
    for row in rows:
        item = dict(row)
        item["channels"] = _json_load(item.pop("channels_json", "[]"), [])
        item["keyholder"] = bool(item["keyholder"])
        contacts.append(item)
    return contacts


def get_contact(conn: sqlite3.Connection, contact_id: str | None) -> dict[str, Any] | None:
    if not contact_id:
        return None
    for contact in get_contacts(conn):
        if contact["contact_id"] == contact_id:
            return contact
    return None


def get_call_tree(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT ct.position, ct.contact_id, ct.delay_seconds, c.name, c.phone, c.role,
                  c.priority, c.keyholder, c.channels_json, c.notify_url, c.email
           FROM call_tree ct JOIN contacts c ON c.contact_id = ct.contact_id
           ORDER BY ct.position"""
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["channels"] = _json_load(item.pop("channels_json", "[]"), [])
        item["keyholder"] = bool(item["keyholder"])
        result.append(item)
    return result


def get_schedules(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM schedules ORDER BY position, schedule_id").fetchall()
    schedules = []
    for row in rows:
        item = dict(row)
        item["days"] = _json_load(item.pop("days_json", "[]"), [])
        item["enabled"] = bool(item["enabled"])
        item["at"] = item["at_time"]
        schedules.append(item)
    return schedules


def get_schedule(conn: sqlite3.Connection, schedule_id: str | None) -> dict[str, Any] | None:
    if not schedule_id:
        return None
    for schedule in get_schedules(conn):
        if schedule["schedule_id"] == schedule_id:
            return schedule
    return None


def get_users(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM users ORDER BY user_id").fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["active"] = bool(item["active"])
        creds = conn.execute(
            "SELECT credential_id, label, duress, active, created_at FROM credentials WHERE user_id = ? ORDER BY credential_id",
            (item["user_id"],),
        ).fetchall()
        item["credentials_meta"] = [
            {**dict(cred), "duress": bool(cred["duress"]), "active": bool(cred["active"])}
            for cred in creds
        ]
        item["credential_count"] = len(creds)
        result.append(item)
    return result


def get_credential_material(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """All active credentials with hash material for authentication (never returned by tools)."""
    rows = conn.execute(
        """SELECT c.credential_id, c.user_id, c.label, c.duress, c.hash, c.salt, c.iterations,
                  u.name, u.role, u.active AS user_active
           FROM credentials c JOIN users u ON u.user_id = c.user_id
           WHERE c.active = 1 AND u.active = 1
           ORDER BY c.credential_id"""
    ).fetchall()
    return [dict(row) for row in rows]


def get_rules(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM rules ORDER BY priority, rule_id").fetchall()
    rules = []
    for row in rows:
        item = dict(row)
        item["trigger"] = _json_load(item.pop("trigger_json", "{}"), {})
        item["actions"] = _json_load(item.pop("actions_json", "[]"), [])
        item["enabled"] = bool(item["enabled"])
        item["builtin"] = bool(item["builtin"])
        item["id"] = item["rule_id"]
        rules.append(item)
    return rules


def get_rule(conn: sqlite3.Connection, rule_id: str | None) -> dict[str, Any] | None:
    if not rule_id:
        return None
    for rule in get_rules(conn):
        if rule["rule_id"] == rule_id:
            return rule
    return None


def get_incidents(conn: sqlite3.Connection, *, limit: int = 50, status: str | None = None) -> list[dict[str, Any]]:
    query = "SELECT * FROM incidents"
    args: list[Any] = []
    if status:
        query += " WHERE status = ?"
        args.append(status)
    query += " ORDER BY opened_at DESC, incident_id DESC LIMIT ?"
    args.append(int(limit))
    rows = conn.execute(query, tuple(args)).fetchall()
    return [_incident_public(row) for row in rows]


def _row_with_context(row: sqlite3.Row, conn: sqlite3.Connection) -> dict[str, Any] | None:
    """Internal helper used by tests to fetch one incident without exposing token material."""
    del conn
    return _incident_public(row)


def get_incident_row(conn: sqlite3.Connection, incident_id: str | None) -> sqlite3.Row | None:
    if not incident_id:
        return None
    return conn.execute("SELECT * FROM incidents WHERE incident_id = ?", (incident_id,)).fetchone()


def _incident_public(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    item = dict(row)
    token = item.pop("authority_token", None)
    item["has_confirm_token"] = bool(token)
    item["metadata"] = _json_load(item.pop("metadata_json", "{}"), {})
    for key in ("opened_at", "updated_at", "closed_at", "authority_confirmed_at"):
        value = item.get(key)
        item[key.replace("_at", "_iso")] = iso(value) if value is not None else None
    return item


def get_incident(conn: sqlite3.Connection, incident_id: str | None) -> dict[str, Any] | None:
    row = get_incident_row(conn, incident_id)
    return _incident_public(row) if row else None


def active_incident(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """The incident linked to the current alarm state, else newest non-closed one."""
    state = get_state(conn)
    if state.get("incident_id"):
        incident = get_incident(conn, state["incident_id"])
        if incident and incident["status"] not in ("closed",):
            return incident
    row = conn.execute(
        "SELECT * FROM incidents WHERE status NOT IN ('closed', 'resolved') ORDER BY opened_at DESC, incident_id DESC LIMIT 1"
    ).fetchone()
    return _incident_public(row) if row else None


def add_evidence(
    conn: sqlite3.Connection,
    incident_id: str,
    now: int,
    kind: str,
    summary: str,
    *,
    ref_id: int | None = None,
    sensor_id: str | None = None,
    zone_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> int:
    cur = conn.execute(
        """INSERT INTO incident_evidence(incident_id, kind, ref_id, sensor_id, zone_id, ts, summary, payload_json)
           VALUES(?, ?, ?, ?, ?, ?, ?, ?)""",
        (incident_id, kind, ref_id, sensor_id, zone_id, int(now), summary,
         json.dumps(payload or {}, sort_keys=True, default=str)),
    )
    return int(cur.lastrowid)


def get_evidence(conn: sqlite3.Connection, incident_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM incident_evidence WHERE incident_id = ? ORDER BY evidence_id", (incident_id,)
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["payload"] = _json_load(item.pop("payload_json", "{}"), {})
        item["at"] = iso(item["ts"])
        result.append(item)
    return result


# ── configuration write ──────────────────────────────────────────────────────


def _sanitized_config(config: dict[str, Any]) -> dict[str, Any]:
    """Config copy safe for storage: no plaintext codes, hashes, salts or tokens."""
    public = deepcopy(config)
    users = []
    for user in public.get("users", []):
        users.append({
            "user_id": user["user_id"],
            "name": user["name"],
            "role": user["role"],
            "active": bool(user.get("active", True)),
            "credential_count": len(user.get("credentials", [])),
        })
    public["users"] = users
    public.pop("source_path", None)
    for notifier in public.get("notifiers", []):
        if isinstance(notifier, dict):
            notifier.pop("token_env", None)
    for device in public.get("devices", []):
        if isinstance(device, dict):
            device.pop("token_env", None)
    gateway = public.get("authority_gateway")
    if isinstance(gateway, dict):
        gateway.pop("token_env", None)
    return public


def write_config(conn: sqlite3.Connection, config: dict[str, Any], source_path: str, now: int) -> None:
    """Replace configuration tables and reset runtime state. Events/incidents survive."""
    site = config["site"]
    defaults = config["defaults"]
    # Clear config-derived tables (children before parents).
    for table in (
        "call_tree", "sensors", "devices", "contacts", "schedules",
        "credentials", "users", "zones", "rules", "rule_fires",
    ):
        conn.execute(f"DELETE FROM {table}")
    conn.execute("DELETE FROM auth_guard")
    conn.execute("INSERT OR REPLACE INTO auth_guard(id) VALUES(1)")

    conn.execute(
        """INSERT OR REPLACE INTO site(
            id, name, address, country, country_name, timezone, dial_number, dial_plan_json,
            defaults_json, notifiers_json, escalation_json, authority_gateway_json,
            config_json, source_path, imported_at
        ) VALUES(1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            site["name"], site.get("address"), site["country"], site.get("country_name"),
            site["timezone"], site["dial_number"], json.dumps(site["dial_plan"], sort_keys=True),
            json.dumps(defaults, sort_keys=True), json.dumps(config.get("notifiers", []), sort_keys=True),
            json.dumps(config.get("escalation", {}), sort_keys=True),
            json.dumps(config.get("authority_gateway"), sort_keys=True)
            if config.get("authority_gateway") else None,
            json.dumps(_sanitized_config(config), sort_keys=True, default=str),
            str(source_path), int(now),
        ),
    )

    for position, zone in enumerate(config.get("zones", [])):
        conn.execute(
            """INSERT INTO zones(zone_id, name, kind, entry_delay, entry_delay_set, exit_delay,
                                  exit_delay_set, life_safety, modes_json, position)
               VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                zone["id"], zone["name"], zone["kind"], int(zone["entry_delay"]),
                int(bool(zone.get("entry_delay_set"))), int(zone["exit_delay"]),
                int(bool(zone.get("exit_delay_set"))), int(bool(zone["life_safety"])),
                json.dumps(zone["modes"]), position,
            ),
        )

    for position, sensor in enumerate(config.get("sensors", [])):
        conn.execute(
            """INSERT INTO sensors(sensor_id, name, zone_id, type, entry_delay, exit_delay,
                                    exit_delay_set, life_safety, pets, enabled, modes_json, state,
                                    active, online, tamper, battery, last_seen, last_change, position)
               VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                sensor["id"], sensor["name"], sensor["zone_id"], sensor["type"],
                int(sensor["entry_delay"]), int(sensor["exit_delay"]),
                int(bool(sensor.get("exit_delay_set"))), int(bool(sensor["life_safety"])),
                int(bool(sensor.get("pets"))), int(bool(sensor.get("enabled", True))),
                json.dumps(sensor["modes"]), sensor["state"], int(bool(sensor.get("active"))),
                int(bool(sensor.get("online", True))), int(bool(sensor.get("tamper"))),
                sensor.get("battery"), int(now), int(now), position,
            ),
        )

    for position, device in enumerate(config.get("devices", [])):
        conn.execute(
            """INSERT INTO devices(device_id, name, kind, zone_id, driver, webhook_url, token_env,
                                    state, details_json, pulse_until, last_command, updated_at, position)
               VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                device["id"], device["name"], device["kind"], device.get("zone_id"),
                device["driver"], device.get("webhook_url"), device.get("token_env"),
                device["initial_state"], "{}", None, None, int(now), position,
            ),
        )

    for position, contact in enumerate(config.get("contacts", [])):
        conn.execute(
            """INSERT INTO contacts(contact_id, name, phone, role, priority, keyholder,
                                     channels_json, notify_url, email, position)
               VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                contact["id"], contact["name"], contact["phone"], contact.get("role", "contact"),
                int(contact.get("priority", position + 1)), int(bool(contact.get("keyholder"))),
                json.dumps(contact.get("channels", ["voice"])), contact.get("notify_url"),
                contact.get("email"), position,
            ),
        )

    for entry in config.get("call_tree", []):
        conn.execute(
            "INSERT INTO call_tree(position, contact_id, delay_seconds) VALUES(?, ?, ?)",
            (int(entry["position"]), entry["contact_id"], int(entry["delay_seconds"])),
        )

    for user in config.get("users", []):
        conn.execute(
            "INSERT INTO users(user_id, name, role, active, created_at) VALUES(?, ?, ?, ?, ?)",
            (user["user_id"], user["name"], user["role"], int(bool(user.get("active", True))), int(now)),
        )
        for credential in user.get("credentials", []):
            conn.execute(
                """INSERT INTO credentials(user_id, label, duress, hash, salt, iterations, active, created_at)
                   VALUES(?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    user["user_id"], credential.get("label", "primary"), int(bool(credential.get("duress"))),
                    credential["hash"], credential["salt"], int(credential["iterations"]),
                    int(bool(credential.get("active", True))), int(now),
                ),
            )

    for position, schedule in enumerate(config.get("schedules", [])):
        conn.execute(
            """INSERT INTO schedules(schedule_id, name, action, mode, days_json, at_time,
                                      timezone, window_seconds, enabled, position)
               VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                schedule["id"], schedule["name"], schedule["action"], schedule.get("mode"),
                json.dumps(schedule["days"]), schedule["at"], schedule["timezone"],
                int(schedule["window_seconds"]), int(bool(schedule.get("enabled", True))), position,
            ),
        )

    for rule in config.get("rules", []):
        conn.execute(
            """INSERT INTO rules(rule_id, name, trigger_json, actions_json, cooldown_seconds,
                                  priority, enabled, builtin, created_at)
               VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                rule["id"], rule["name"], json.dumps(rule["trigger"], sort_keys=True),
                json.dumps(rule["actions"], sort_keys=True), int(rule["cooldown_seconds"]),
                int(rule["priority"]), int(bool(rule.get("enabled", True))),
                int(bool(rule.get("builtin"))), int(now),
            ),
        )

    # A fresh import starts disarmed and idle; incident history remains intact.
    conn.execute(
        """UPDATE alarm_state SET mode='disarmed', state='idle', alarm_type=NULL,
               severity='info', trigger_sensor=NULL, trigger_zone=NULL, exit_deadline=NULL,
               entry_deadline=NULL, alarm_at=NULL, escalation_due_at=NULL,
               acknowledged_at=NULL, resolved_at=NULL, incident_id=NULL,
               last_armed_mode=NULL, updated_at=?, version=version+1 WHERE id=1""",
        (int(now),),
    )


def delete_rule_fires_for(conn: sqlite3.Connection, rule_id: str) -> None:
    conn.execute("DELETE FROM rule_fires WHERE rule_id = ?", (rule_id,))