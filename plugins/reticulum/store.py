"""Reticulum/LXMF message and identity store with a simulator transport and optional rns adapter."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULTS = {"transport": "sim", "identity_name": "eva", "rns_config_dir": "", "storage_subdir": "lxmf"}
PRIORITIES = ("emergency", "high", "normal", "low")
_HEX = re.compile(r"^([0-9a-f]{2}){8,32}$")


class RnsError(RuntimeError):
    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


class TransportError(RuntimeError):
    pass


class SimTransport:
    name = "sim"

    def available(self) -> bool:
        return True

    def send(self, record: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "status": "sent"}

    def close(self) -> None:
        return None


def library_available() -> bool:
    try:
        import RNS  # noqa: F401
        import LXMF  # noqa: F401
    except Exception:
        return False
    return True


def iso(ts: int | float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class LibraryTransport:
    name = "rns"

    def __init__(self, settings: dict[str, Any], data_dir: Path) -> None:
        self.settings = settings
        self.data_dir = data_dir
        self._reticulum: Any = None
        self._router: Any = None
        self._identity: Any = None
        self._destination: Any = None
        self._bytes = 0

    def available(self) -> bool:
        return library_available()

    def connect(self) -> tuple[Any, Any]:
        if self._router is not None:
            return self._reticulum, self._router
        if not library_available():
            raise TransportError("optional 'rns' and 'lxmf' Python packages are not installed")
        try:
            import LXMF
            import RNS
            kwargs: dict[str, Any] = {}
            config_dir = str(self.settings.get("rns_config_dir") or "").strip()
            if config_dir:
                kwargs["configdir"] = config_dir
            self._reticulum = RNS.Reticulum(**kwargs)
            identity_path = self.data_dir / "identity"
            if identity_path.exists():
                self._identity = RNS.Identity.from_file(str(identity_path))
            else:
                self._identity = RNS.Identity()
                self._identity.to_file(str(identity_path))
            storage = self.data_dir / str(self.settings.get("storage_subdir") or "lxmf")
            storage.mkdir(parents=True, exist_ok=True)
            self._router = LXMF.LXMRouter(storagepath=str(storage))
            self._destination = self._router.register_delivery_identity(
                self._identity, display_name=str(self.settings.get("identity_name") or "eva"))
        except Exception as exc:  # noqa: BLE001
            raise TransportError(f"could not start Reticulum ({type(exc).__name__}): {exc}") from exc
        return self._reticulum, self._router

    def send(self, record: dict[str, Any]) -> dict[str, Any]:
        retic, router = self.connect()
        try:
            import LXMF
            import RNS
            dest_hex = str(record.get("destination") or "").strip()
            if not _HEX.match(dest_hex) or len(dest_hex) % 2:
                raise TransportError("destination must be a hex Reticulum destination hash")
            dest_hash = bytes.fromhex(dest_hex)
            dest_identity = RNS.Identity.recall(dest_hash)
            if dest_identity is None:
                raise TransportError("destination identity is not known yet; wait for an announce")
            destination = RNS.Destination(dest_identity, RNS.Destination.OUT, RNS.Destination.SINGLE,
                                          "lxmf", "delivery")
            message = LXMF.LXMessage(destination, self._destination, str(record.get("body") or ""),
                                     title=str(record.get("title") or ""),
                                     desired_method=LXMF.LXMessage.OPPORTUNISTIC)
            router.handle_outbound(message)
        except TransportError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise TransportError(f"LXMF send failed ({type(exc).__name__}): {exc}") from exc
        return {"ok": True, "status": "sent"}

    def close(self) -> None:
        for obj in (self._destination, self._router, self._reticulum):
            try:
                if obj is not None and hasattr(obj, "close"):
                    obj.close()
            except Exception:
                pass
        self._destination = self._router = self._reticulum = None


def make_transport(settings: dict[str, Any], data_dir: Path) -> Any:
    name = str(settings.get("transport") or "sim").strip().lower()
    if name == "sim":
        return SimTransport()
    if name == "rns":
        return LibraryTransport(settings, data_dir)
    raise TransportError(f"unknown transport {name!r}: use sim or rns")


class RnsService:
    def __init__(self, services: Any, *, transport: Any = None, clock=time.time) -> None:
        self._services = services
        self._clock = clock
        data_dir = getattr(services, "data_dir", None)
        if not data_dir:
            home = getattr(services, "profile_home", None) or (Path.home() / ".hermes")
            data_dir = Path(home) / "plugin-data" / "reticulum"
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "reticulum.db"
        self._settings = self._read_settings()
        if transport is not None:
            self.transport = transport
        else:
            try:
                self.transport = make_transport(self._settings, self.data_dir)
            except TransportError as exc:
                raise RnsError(str(exc), reason="bad_transport") from exc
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

    def now(self) -> int:
        return int(self._clock())

    def local_hash(self) -> str:
        name = str(self._settings.get("identity_name") or "eva")
        return hashlib.sha256(f"eva-reticulum:{name}".encode("utf-8")).hexdigest()[:32]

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
                    sender TEXT NOT NULL DEFAULT '',
                    destination TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'queued',
                    priority TEXT NOT NULL DEFAULT 'normal',
                    meta TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS identities (
                    hash TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL DEFAULT '',
                    local INTEGER NOT NULL DEFAULT 0,
                    trusted INTEGER NOT NULL DEFAULT 0,
                    last_seen INTEGER,
                    meta TEXT NOT NULL DEFAULT '{}'
                );
                """
            )

    def _row(self, row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["meta"] = json.loads(out.get("meta") or "{}")
        out["at_iso"] = iso(out["at"])
        return out

    def _resolve_destination(self, destination: str) -> str:
        dest = str(destination or "").strip()
        if not dest:
            raise RnsError("destination is required (hex hash or known display name)", reason="bad_target")
        if _HEX.match(dest.lower()):
            return dest.lower()
        with self._open() as con:
            row = con.execute("SELECT hash FROM identities WHERE lower(display_name) = lower(?) LIMIT 1",
                              (dest,)).fetchone()
        if row:
            return row["hash"]
        raise RnsError(f"unknown destination {dest!r}: give a hex hash or add the identity first",
                       reason="bad_target")

    def send(self, *, destination: str, body: str, title: str = "", kind: str = "text",
             priority: str = "normal") -> dict[str, Any]:
        if kind not in ("text", "alert", "status", "cmd", "swarm"):
            raise RnsError("kind must be text, alert, status, cmd or swarm", reason="bad_kind")
        if priority not in PRIORITIES:
            raise RnsError("priority must be emergency, high, normal or low", reason="bad_priority")
        dest = self._resolve_destination(destination)
        text = str(body or "").strip()
        if not text:
            raise RnsError("message body is required", reason="bad_message")
        if len(text) > 4000:
            raise RnsError("message body is longer than 4000 chars", reason="bad_message")
        now = self.now()
        uid = uuid.uuid4().hex[:16]
        sender = self.local_hash()
        with self._open() as con:
            cursor = con.execute(
                "INSERT INTO messages (uid, created_at, at, direction, kind, sender, destination, title, "
                "body, status, priority) VALUES (?, ?, ?, 'out', ?, ?, ?, ?, ?, 'queued', ?)",
                (uid, now, now, kind, sender, dest, str(title or "")[:200], text, priority))
            message_id = int(cursor.lastrowid)
        error = ""
        try:
            result = self.transport.send({"uid": uid, "destination": dest, "title": title, "body": text,
                                          "kind": kind}) or {}
            status = str(result.get("status") or "sent")
        except TransportError as exc:
            error, status = str(exc), "failed"
        except Exception as exc:  # noqa: BLE001
            error, status = f"{type(exc).__name__}: {exc}", "failed"
        with self._open() as con:
            con.execute("UPDATE messages SET status = ?, meta = ? WHERE id = ?",
                        (status, json.dumps({"error": error} if error else {}), message_id))
            con.execute("INSERT INTO identities (hash, display_name, last_seen) VALUES (?, '', ?) "
                        "ON CONFLICT(hash) DO UPDATE SET last_seen = excluded.last_seen", (dest, now))
        out = {"ok": status != "failed", "message": self.message_get(message_id)}
        if error:
            out["error"] = error
        return out

    def message_get(self, message_id: int) -> dict[str, Any]:
        with self._open() as con:
            row = con.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        if row is None:
            raise RnsError(f"no such message {message_id}", reason="not_found")
        return self._row(row)

    def ingest_incoming(self, record: dict[str, Any]) -> dict[str, Any]:
        uid = str(record.get("uid") or record.get("id") or "").strip() or uuid.uuid4().hex[:16]
        sender = str(record.get("from") or record.get("sender") or "").strip().lower()
        destination = str(record.get("to") or record.get("destination") or self.local_hash()).strip().lower()
        title = str(record.get("title") or "")
        body = str(record.get("body") or record.get("text") or "").strip()
        kind = str(record.get("kind") or "text")
        if kind not in ("text", "alert", "status", "cmd", "swarm"):
            kind = "text"
        try:
            at = int(record.get("at") or self.now())
        except (TypeError, ValueError):
            at = self.now()
        with self._open() as con:
            existing = con.execute("SELECT * FROM messages WHERE uid = ?", (uid,)).fetchone()
            if existing is not None:
                return {"ok": True, "deduplicated": True, "message": self._row(existing)}
            cursor = con.execute(
                "INSERT INTO messages (uid, created_at, at, direction, kind, sender, destination, title, "
                "body, status) VALUES (?, ?, ?, 'in', ?, ?, ?, ?, ?, 'received')",
                (uid, self.now(), at, kind, sender, destination, title, body))
            message_id = int(cursor.lastrowid)
            if sender:
                con.execute("INSERT INTO identities (hash, display_name, last_seen) VALUES (?, '', ?) "
                            "ON CONFLICT(hash) DO UPDATE SET last_seen = excluded.last_seen", (sender, at))
        return {"ok": True, "deduplicated": False, "message": self.message_get(message_id)}

    def inject_sim(self, **packet: Any) -> dict[str, Any]:
        if str(self._settings.get("transport") or "sim") != "sim":
            raise RnsError("simulator injection is only available with transport=sim", reason="not_sim")
        return self.ingest_incoming(packet)

    def messages(self, *, direction: str | None = None, kind: str | None = None,
                 status: str | None = None, since: Any = None, since_id: int | None = None,
                 limit: int = 50) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if direction:
            if direction not in ("in", "out"):
                raise RnsError("direction must be in or out", reason="bad_query")
            clauses.append("direction = ?")
            params.append(direction)
        for field, value in (("kind", kind), ("status", status)):
            if value:
                clauses.append(f"{field} = ?")
                params.append(value)
        if since is not None:
            from datetime import datetime
            try:
                if str(since).replace(".", "", 1).lstrip("-").isdigit():
                    params.append(int(float(since)))
                else:
                    parsed = datetime.fromisoformat(str(since).replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=UTC)
                    params.append(int(parsed.timestamp()))
            except ValueError as exc:
                raise RnsError(f"cannot parse since {since!r}", reason="bad_query") from exc
            clauses.append("at >= ?")
        if since_id is not None:
            clauses.append("id > ?")
            params.append(int(since_id))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        limit = max(1, min(int(limit or 50), 500))
        order = "ASC" if since_id is not None else "DESC"
        with self._open() as con:
            rows = con.execute(f"SELECT * FROM messages{where} ORDER BY id {order} LIMIT ?",
                               (*params, limit)).fetchall()
        return [self._row(row) for row in rows]

    def identities(self, *, action: str = "list", identity_hash: str | None = None,
                   display_name: str | None = None, trusted: bool | None = None) -> dict[str, Any]:
        if action == "list":
            with self._open() as con:
                rows = con.execute("SELECT * FROM identities ORDER BY local DESC, last_seen DESC, hash").fetchall()
            items = []
            for row in rows:
                item = dict(row)
                item["local"] = bool(item["local"])
                item["trusted"] = bool(item["trusted"])
                item["last_seen_iso"] = iso(item.get("last_seen"))
                items.append(item)
            return {"count": len(items), "identities": items}
        if action == "add":
            value = str(identity_hash or "").strip().lower()
            if not _HEX.match(value):
                raise RnsError("identity hash must be 16-64 hex chars", reason="bad_identity")
            name = str(display_name or "")[:120]
            with self._open() as con:
                con.execute(
                    "INSERT INTO identities (hash, display_name, trusted, last_seen) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(hash) DO UPDATE SET display_name = excluded.display_name, trusted = excluded.trusted",
                    (value, name, 1 if trusted else 0, self.now()))
            return self.identities(action="list")
        if action == "remove":
            value = str(identity_hash or "").strip().lower()
            with self._open() as con:
                cursor = con.execute("DELETE FROM identities WHERE hash = ? AND local = 0", (value,))
            if not cursor.rowcount:
                raise RnsError(f"no such identity {value!r}", reason="not_found")
            return self.identities(action="list")
        raise RnsError("action must be list, add or remove", reason="bad_action")

    def announce(self) -> dict[str, Any]:
        local = self.local_hash()
        name = str(self._settings.get("identity_name") or "eva")
        announced = False
        detail = ""
        if getattr(self.transport, "name", "sim") == "rns":
            try:
                self.transport.connect()
                if getattr(self.transport, "_destination", None) is not None:
                    self.transport._destination.announce()
                    announced = True
            except Exception as exc:  # noqa: BLE001
                detail = str(exc)
        with self._open() as con:
            con.execute(
                "INSERT INTO identities (hash, display_name, local, trusted, last_seen) VALUES (?, ?, 1, 1, ?) "
                "ON CONFLICT(hash) DO UPDATE SET display_name = excluded.display_name, local = 1, "
                "trusted = 1, last_seen = excluded.last_seen", (local, name, self.now()))
        return {"ok": True, "local": True, "hash": local, "display_name": name,
                "transport": getattr(self.transport, "name", "sim"), "announced": announced,
                "detail": detail}

    def status(self) -> dict[str, Any]:
        with self._open() as con:
            counts = {row["direction"]: row["n"] for row in con.execute(
                "SELECT direction, COUNT(*) AS n FROM messages GROUP BY direction").fetchall()}
            queued = con.execute("SELECT COUNT(*) FROM messages WHERE status = 'queued'").fetchone()[0]
            failed = con.execute("SELECT COUNT(*) FROM messages WHERE status = 'failed'").fetchone()[0]
            identities = con.execute("SELECT COUNT(*) FROM identities").fetchone()[0]
            last = con.execute("SELECT MAX(at) FROM messages").fetchone()[0]
        return {"ok": True, "transport": getattr(self.transport, "name", "sim"),
                "transport_available": bool(self.transport.available()) if hasattr(self.transport, "available") else True,
                "library_installed": library_available(), "identity": self.local_hash(),
                "identity_name": str(self._settings.get("identity_name") or "eva"),
                "db": str(self.path), "messages": counts, "queued": queued, "failed": failed,
                "identities": identities, "last_message_at": iso(last)}
