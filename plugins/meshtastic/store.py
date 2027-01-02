"""Meshtastic message/node/swarm store and service (local SQLite; simulator default)."""
from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import transports as _transports
from .transports import SimTransport, TransportError

PRIORITIES = {"emergency": 0, "high": 1, "normal": 2, "low": 3}
PRIORITY_LABELS = {value: key for key, value in PRIORITIES.items()}
MESSAGE_KINDS = ("text", "alert", "status", "cmd", "telemetry", "position", "swarm")
SWARM_TYPES = ("msg", "task", "ack", "status", "alert", "pos", "telemetry", "cmd", "file")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
DEFAULTS = {
    "transport": "sim", "serial_port": "", "tcp_host": "127.0.0.1", "tcp_port": 4403,
    "default_channel": "primary", "channels": "primary", "node_name": "eva-node",
    "listen_channel_index": 0,
}


class MeshError(RuntimeError):
    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso(ts: int | float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class MeshService:
    def __init__(self, services: Any, *, transport: Any = None, clock=time.time) -> None:
        self._services = services
        self._clock = clock
        data_dir = getattr(services, "data_dir", None)
        if not data_dir:
            home = getattr(services, "profile_home", None) or (Path.home() / ".hermes")
            data_dir = Path(home) / "plugin-data" / "meshtastic"
        self.path = Path(data_dir) / "meshtastic.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._settings = self._read_settings()
        if transport is not None:
            self.transport = transport
        else:
            try:
                self.transport = _transports.make_transport(self._settings)
            except TransportError as exc:
                raise MeshError(str(exc), reason="bad_transport") from exc
        self._init()

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key in out:
            try:
                value = settings.get(key, DEFAULTS[key])
            except Exception:
                continue
            if value is not None:
                out[key] = value
        return out

    def settings_snapshot(self) -> dict[str, Any]:
        return dict(self._settings)

    def _setting(self, key: str, default: Any = None) -> Any:
        return self._settings.get(key, DEFAULTS.get(key, default))

    def now(self) -> int:
        return int(self._clock())

    @contextmanager
    def _open(self):
        con = sqlite3.connect(str(self.path), timeout=5)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    def _init(self) -> None:
        with self._open() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    uid TEXT UNIQUE NOT NULL,
                    created_at INTEGER NOT NULL,
                    at INTEGER NOT NULL,
                    direction TEXT NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'text',
                    channel TEXT NOT NULL DEFAULT '',
                    sender TEXT NOT NULL DEFAULT '',
                    recipient TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL DEFAULT '',
                    payload TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'queued',
                    priority INTEGER NOT NULL DEFAULT 2,
                    want_ack INTEGER NOT NULL DEFAULT 0,
                    delivered_at INTEGER,
                    meta TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS messages_at ON messages(at);
                CREATE TABLE IF NOT EXISTS nodes (
                    node_id TEXT PRIMARY KEY,
                    long_name TEXT NOT NULL DEFAULT '',
                    short_name TEXT NOT NULL DEFAULT '',
                    hw_model TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL DEFAULT '',
                    last_heard INTEGER,
                    snr REAL,
                    battery INTEGER,
                    voltage REAL,
                    lat REAL,
                    lon REAL,
                    alt REAL,
                    meta TEXT NOT NULL DEFAULT '{}',
                    updated_at INTEGER
                );
                CREATE TABLE IF NOT EXISTS swarm (
                    uid TEXT PRIMARY KEY,
                    created_at INTEGER NOT NULL,
                    direction TEXT NOT NULL,
                    type TEXT NOT NULL,
                    sender TEXT NOT NULL DEFAULT '',
                    recipient TEXT NOT NULL DEFAULT '',
                    ttl INTEGER NOT NULL DEFAULT 3,
                    payload TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'sent',
                    msg_id INTEGER
                );
                CREATE INDEX IF NOT EXISTS swarm_created ON swarm(created_at);
                """
            )

    # -- helpers -----------------------------------------------------------

    def _message_row(self, row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["payload"] = json.loads(out.get("payload") or "{}")
        out["meta"] = json.loads(out.get("meta") or "{}")
        out["at_iso"] = iso(out["at"])
        return out

    def message_get(self, message_id: int) -> dict[str, Any]:
        with self._open() as con:
            row = con.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        if row is None:
            raise MeshError(f"no such message {message_id}", reason="not_found")
        return self._message_row(row)

    def _resolve_target(self, to: str) -> str:
        target = str(to or "").strip()
        if not target:
            raise MeshError("destination is required (node id, node name or ^all)", reason="bad_target")
        if target.startswith("^"):
            return target
        with self._open() as con:
            row = con.execute(
                "SELECT node_id FROM nodes WHERE node_id = ? OR lower(long_name) = lower(?) "
                "OR lower(short_name) = lower(?) LIMIT 1", (target, target, target)).fetchone()
        return row["node_id"] if row else target[:64]

    # -- send --------------------------------------------------------------

    def send(self, *, to: str, text: str = "", channel: str | None = None, kind: str = "text",
             priority: str = "normal", want_ack: bool = False,
             payload: Any = None, ttl: int = 3) -> dict[str, Any]:
        if priority not in PRIORITIES:
            raise MeshError("priority must be emergency, high, normal or low", reason="bad_priority")
        if kind not in MESSAGE_KINDS:
            raise MeshError("kind must be one of " + ", ".join(MESSAGE_KINDS), reason="bad_kind")
        target = self._resolve_target(to)
        chan = str(channel or self._setting("default_channel") or "primary").strip().lower()
        if not _SLUG.match(chan):
            raise MeshError("channel name must be lowercase letters, digits, dots, dashes or underscores",
                            reason="bad_channel")
        now = self.now()
        uid = uuid.uuid4().hex[:16]
        node_name = str(self._setting("node_name") or "eva-node")
        envelope: dict[str, Any] | None = None
        if kind == "swarm":
            if not isinstance(payload, dict):
                raise MeshError("swarm payload must be an object with a type", reason="bad_payload")
            stype = str(payload.get("type") or "")
            if stype not in SWARM_TYPES:
                raise MeshError("swarm type must be one of " + ", ".join(SWARM_TYPES), reason="bad_payload")
            data = payload.get("data", payload.get("payload", {}))
            try:
                ttl_value = max(0, min(int(payload.get("ttl", ttl)), 15))
            except (TypeError, ValueError):
                raise MeshError("ttl must be an integer 0-15", reason="bad_payload") from None
            envelope = {"id": uid, "type": stype, "from": node_name, "to": target,
                        "ttl": ttl_value, "t": now, "data": data}
            body = json.dumps(envelope, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
        else:
            body = str(text if text else (payload if isinstance(payload, str) else "")).strip()
            if not body:
                raise MeshError("message text is required", reason="bad_message")
        if len(body) > 1200:
            raise MeshError("message body is longer than 1200 chars", reason="bad_message")
        with self._open() as con:
            cursor = con.execute(
                "INSERT INTO messages (uid, created_at, at, direction, kind, channel, sender, recipient, "
                "body, payload, status, priority, want_ack) VALUES (?, ?, ?, 'out', ?, ?, ?, ?, ?, ?, "
                "'queued', ?, ?)",
                (uid, now, now, kind, chan, node_name, target, body,
                 json.dumps(payload if isinstance(payload, (dict, list)) else {}, ensure_ascii=False),
                 PRIORITIES[priority], 1 if want_ack else 0))
            message_id = int(cursor.lastrowid)
        record = {"uid": uid, "to": target, "body": body, "want_ack": bool(want_ack),
                  "channel": chan, "priority": priority}
        error = ""
        try:
            result = self.transport.send(record) or {}
            status = "delivered" if result.get("ack") else "sent"
        except TransportError as exc:
            error, result, status = str(exc), {}, "failed"
        except Exception as exc:  # noqa: BLE001 - transport boundary
            error, result, status = f"{type(exc).__name__}: {exc}", {}, "failed"
        delivered_at = self.now() if status == "delivered" else None
        with self._open() as con:
            con.execute("UPDATE messages SET status = ?, delivered_at = ?, meta = ? WHERE id = ?",
                        (status, delivered_at, json.dumps({"error": error} if error else {}),
                         message_id))
            if envelope is not None:
                con.execute(
                    "INSERT OR REPLACE INTO swarm (uid, created_at, direction, type, sender, recipient, "
                    "ttl, payload, status, msg_id) VALUES (?, ?, 'out', ?, ?, ?, ?, ?, ?, ?)",
                    (envelope["id"], now, envelope["type"], envelope["from"], target,
                     envelope["ttl"], json.dumps(envelope["data"], ensure_ascii=False), status,
                     message_id))
        out = {"ok": status != "failed", "message": self.message_get(message_id)}
        if error:
            out["error"] = error
        return out

    # -- receive -----------------------------------------------------------

    def ingest_incoming(self, record: dict[str, Any]) -> dict[str, Any]:
        """Store an incoming packet/message from any transport (or the simulator)."""
        uid = str(record.get("uid") or record.get("id") or "").strip() or uuid.uuid4().hex[:16]
        sender = str(record.get("from") or record.get("from_node") or record.get("sender") or "").strip()
        recipient = str(record.get("to") or record.get("recipient") or "^all").strip()
        body = str(record.get("body") or record.get("text") or "").strip()
        kind = str(record.get("kind") or "text").strip()
        channel = str(record.get("channel") or "").strip()
        if kind not in MESSAGE_KINDS:
            kind = "text"
        try:
            at = int(record.get("at") or self.now())
        except (TypeError, ValueError):
            at = self.now()
        payload = record.get("payload") if isinstance(record.get("payload"), (dict, list)) else {}
        with self._open() as con:
            existing = con.execute("SELECT * FROM messages WHERE uid = ?", (uid,)).fetchone()
            if existing is not None:
                out = {"ok": True, "deduplicated": True, "message": self._message_row(existing)}
                return out
            envelope: dict[str, Any] | None = None
            if body.startswith("{") and kind in ("text", "swarm"):
                try:
                    candidate = json.loads(body)
                except ValueError:
                    candidate = None
                if (isinstance(candidate, dict) and candidate.get("type") in SWARM_TYPES
                        and "id" in candidate and "data" in candidate):
                    envelope = candidate
                    kind = "swarm"
            cursor = con.execute(
                "INSERT INTO messages (uid, created_at, at, direction, kind, channel, sender, recipient, "
                "body, payload, status, priority) VALUES (?, ?, ?, 'in', ?, ?, ?, ?, ?, ?, 'received', ?)",
                (uid, self.now(), at, kind, channel, sender, recipient, body,
                 json.dumps(payload, ensure_ascii=False),
                 PRIORITIES.get(str(record.get("priority") or "normal"), 2)))
            message_id = int(cursor.lastrowid)
            if envelope is not None:
                con.execute(
                    "INSERT OR REPLACE INTO swarm (uid, created_at, direction, type, sender, recipient, "
                    "ttl, payload, status, msg_id) VALUES (?, ?, 'in', ?, ?, ?, ?, ?, 'received', ?)",
                    (str(envelope.get("id") or uid), self.now(), str(envelope.get("type")),
                     str(envelope.get("from") or sender), str(envelope.get("to") or recipient),
                     int(envelope.get("ttl") or 3),
                     json.dumps(envelope.get("data") or {}, ensure_ascii=False), message_id))
            if sender and not sender.startswith("^"):
                self._upsert_node(con, sender, record, at)
        return {"ok": True, "deduplicated": False, "message": self.message_get(message_id)}

    def _upsert_node(self, con: sqlite3.Connection, node_id: str, record: dict[str, Any], at: int) -> None:
        existing = con.execute("SELECT * FROM nodes WHERE node_id = ?", (node_id,)).fetchone()
        values = {key: record.get(key) for key in
                  ("long_name", "short_name", "hw_model", "role", "snr", "battery", "voltage", "lat", "lon", "alt")}
        node = dict(existing) if existing else {"node_id": node_id, "long_name": "", "short_name": "",
                                                "hw_model": "", "role": "", "snr": None, "battery": None,
                                                "voltage": None, "lat": None, "lon": None, "alt": None}
        for key, value in values.items():
            if value is not None:
                node[key] = value
        con.execute(
            "INSERT INTO nodes (node_id, long_name, short_name, hw_model, role, last_heard, snr, battery, "
            "voltage, lat, lon, alt, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(node_id) DO UPDATE SET long_name=excluded.long_name, short_name=excluded.short_name, "
            "hw_model=excluded.hw_model, role=excluded.role, last_heard=excluded.last_heard, snr=excluded.snr, "
            "battery=excluded.battery, voltage=excluded.voltage, lat=excluded.lat, lon=excluded.lon, "
            "alt=excluded.alt, updated_at=excluded.updated_at",
            (node_id, str(node.get("long_name") or ""), str(node.get("short_name") or ""),
             str(node.get("hw_model") or ""), str(node.get("role") or ""),
             max(at, node.get("last_heard") or 0), node.get("snr"),
             node.get("battery"), node.get("voltage"), node.get("lat"), node.get("lon"),
             node.get("alt"), at))

    def inject_sim(self, **packet: Any) -> dict[str, Any]:
        if str(self._setting("transport") or "sim") != "sim":
            raise MeshError("simulator injection is only available with transport=sim", reason="not_sim")
        return self.ingest_incoming(packet)

    # -- queries -----------------------------------------------------------

    def messages(self, *, direction: str | None = None, kind: str | None = None,
                 status: str | None = None, channel: str | None = None, since: Any = None,
                 since_id: int | None = None, limit: int = 50) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if direction:
            if direction not in ("in", "out"):
                raise MeshError("direction must be in or out", reason="bad_query")
            clauses.append("direction = ?")
            params.append(direction)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if channel:
            clauses.append("channel = ?")
            params.append(channel)
        if since is not None:
            clauses.append("at >= ?")
            params.append(int(float(since)) if str(since).replace(".", "", 1).lstrip("-").isdigit()
                          else _parse_time(since))
        if since_id is not None:
            clauses.append("id > ?")
            params.append(int(since_id))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        limit = max(1, min(int(limit or 50), 500))
        order = "ASC" if since_id is not None else "DESC"
        with self._open() as con:
            rows = con.execute(f"SELECT * FROM messages{where} ORDER BY id {order} LIMIT ?",
                               (*params, limit)).fetchall()
        return [self._message_row(row) for row in rows]

    def nodes(self) -> list[dict[str, Any]]:
        with self._open() as con:
            rows = con.execute("SELECT * FROM nodes ORDER BY COALESCE(last_heard, 0) DESC, node_id").fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["last_heard_iso"] = iso(item.get("last_heard"))
            out.append(item)
        return out

    def channels(self) -> list[dict[str, Any]]:
        raw = str(self._setting("channels") or "primary")
        names = [name.strip().lower() for name in raw.split(",") if name.strip()]
        seen: list[str] = []
        for name in names:
            if name not in seen:
                seen.append(name)
        return [{"name": name, "index": index, "default": name == self._setting("default_channel")}
                for index, name in enumerate(seen)]

    def swarm(self, *, action: str = "inbox", type: str | None = None, to: str | None = None,
              payload: Any = None, ttl: int = 3, priority: str = "normal",
              about: str | None = None, status: str | None = None, since: Any = None,
              limit: int = 50) -> dict[str, Any]:
        if action == "send":
            if not to:
                raise MeshError("to is required for swarm send", reason="bad_target")
            if not type or type not in SWARM_TYPES:
                raise MeshError("type must be one of " + ", ".join(SWARM_TYPES), reason="bad_payload")
            data = payload if isinstance(payload, dict) else {}
            result = self.send(to=to, kind="swarm", priority=priority,
                               payload={"type": type, "data": data, "ttl": ttl})
            return {"ok": result.get("ok"), "message": result.get("message"), "error": result.get("error")}
        if action == "ack":
            if not to or not about:
                raise MeshError("ack needs to and about (message uid)", reason="bad_target")
            result = self.send(to=to, kind="swarm", priority=priority,
                               payload={"type": "ack", "data": {"about": about, "status": status or "ok"},
                                        "ttl": ttl})
            return {"ok": result.get("ok"), "message": result.get("message"), "error": result.get("error")}
        if action == "status":
            with self._open() as con:
                rows = con.execute("SELECT direction, type, COUNT(*) AS count FROM swarm "
                                   "GROUP BY direction, type ORDER BY count DESC").fetchall()
            return {"ok": True, "counts": [dict(row) for row in rows]}
        if action not in ("inbox", "outbox"):
            raise MeshError("action must be send, ack, inbox, outbox or status", reason="bad_action")
        clauses = ["direction = ?"]
        params: list[Any] = ["in" if action == "inbox" else "out"]
        if type:
            clauses.append("type = ?")
            params.append(type)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if since is not None:
            clauses.append("created_at >= ?")
            params.append(int(float(since)) if str(since).replace(".", "", 1).lstrip("-").isdigit()
                          else _parse_time(since))
        limit = max(1, min(int(limit or 50), 200))
        with self._open() as con:
            rows = con.execute(
                f"SELECT * FROM swarm WHERE {' AND '.join(clauses)} ORDER BY created_at DESC, uid LIMIT ?",
                (*params, limit)).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.get("payload") or "{}")
            item["created_iso"] = iso(item["created_at"])
            out.append(item)
        return {"ok": True, "count": len(out), "messages": out}

    # -- status ------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        with self._open() as con:
            counts = con.execute(
                "SELECT direction, COUNT(*) AS n FROM messages GROUP BY direction").fetchall()
            queued = con.execute("SELECT COUNT(*) FROM messages WHERE status = 'queued'").fetchone()[0]
            failed = con.execute("SELECT COUNT(*) FROM messages WHERE status = 'failed'").fetchone()[0]
            nodes_n = con.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
            swarm_n = con.execute("SELECT COUNT(*) FROM swarm").fetchone()[0]
            last = con.execute("SELECT MAX(at) FROM messages").fetchone()[0]
        try:
            available = bool(self.transport.available())
        except Exception:
            available = False
        return {"ok": True, "transport": getattr(self.transport, "name", "sim"),
                "transport_available": available,
                "library_installed": _transports.library_available(),
                "channel": self._setting("default_channel"), "node_name": self._setting("node_name"),
                "db": str(self.path), "messages": {row["direction"]: row["n"] for row in counts},
                "queued": queued, "failed": failed, "nodes": nodes_n, "swarm_messages": swarm_n,
                "last_message_at": iso(last)}


def _parse_time(value: Any) -> int:
    text = str(value).strip()
    try:
        from datetime import datetime
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return int(parsed.timestamp())
    except ValueError as exc:
        raise MeshError(f"cannot parse time {value!r}: use ISO-8601 or epoch seconds",
                        reason="bad_query") from exc
