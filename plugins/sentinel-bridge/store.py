"""Policy-driven bridge from perception apps into Sentinel events (Path A hook + Path B scan)."""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

WATCHED_TOOLS = {"object_detect", "track_update", "plate_record", "plate_detect", "face_match"}
DEFAULTS = {"enabled_sources": "object,tracker,plate,face", "min_confidence": 0.6,
            "allowed_labels": "", "camera_zones": "", "dedupe_seconds": 30,
            "max_events_per_minute": 60, "dry_run": False, "sources_dir": "", "poll_batch": 200,
            "cli_fallback": True}


class BridgeError(RuntimeError):
    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def _receipt_id(answer: Any) -> int:
    """Only an acknowledged Sentinel insert or dedupe may clear an outbox row."""
    if isinstance(answer, str):
        try:
            answer = json.loads(answer)
        except ValueError:
            raise BridgeError("Unrecognized Sentinel reply", reason="invalid_receipt") from None
    if not isinstance(answer, dict):
        raise BridgeError(str(getattr(answer, "message", None) or "Missing Sentinel receipt"), reason="rejected")
    if answer.get("error") or answer.get("ok") is not True:
        raise BridgeError(str(answer.get("error") or "Sentinel rejected the event"), reason="rejected")
    event_id = answer.get("id")
    if type(event_id) is not int or event_id < 1:
        raise BridgeError("Missing Sentinel event ID", reason="invalid_receipt")
    return event_id


def iso(ts: int | float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slug(text: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "_", str(text or "").strip().lower()).strip("_")
    return value or "object"


def _bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    if value is None:
        return default
    return bool(value)


class BridgeStore:
    def __init__(self, services: Any, *, clock=time.time,
                 emitter: Callable[[dict[str, Any]], Any] | None = None) -> None:
        self._services = services
        self._clock = clock
        self._emitter = emitter
        data_dir = getattr(services, "data_dir", None)
        if not data_dir:
            home = getattr(services, "profile_home", None) or (Path.home() / ".hermes")
            data_dir = Path(home) / "plugin-data" / "sentinel-bridge"
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "bridge.db"
        self._settings = self._read_settings()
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

    def _setting(self, key: str) -> Any:
        return self._settings.get(key, DEFAULTS[key])

    def _int_setting(self, key: str, default: int) -> int:
        # Explicit 0 is a real value (e.g. dedupe_seconds=0 disables dedupe);
        # `int(value or default)` would silently turn it back into the default.
        value = self._setting(key)
        if value is None:
            return default
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    def _csv(self, key: str) -> list[str]:
        return [item.strip().lower() for item in str(self._setting(key) or "").split(",") if item.strip()]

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
                CREATE TABLE IF NOT EXISTS outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at INTEGER NOT NULL,
                    source_app TEXT NOT NULL,
                    source TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    severity TEXT NOT NULL DEFAULT 'info',
                    zone TEXT,
                    details TEXT NOT NULL DEFAULT '{}',
                    at TEXT,
                    dedupe_key TEXT,
                    label TEXT,
                    confidence REAL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    sentinel_event_id INTEGER,
                    delivered_at INTEGER
                );
                CREATE INDEX IF NOT EXISTS outbox_status ON outbox(status, id);
                CREATE INDEX IF NOT EXISTS outbox_dedupe ON outbox(dedupe_key, created_at);
                CREATE TABLE IF NOT EXISTS cursors (source TEXT PRIMARY KEY, last_value INTEGER NOT NULL DEFAULT 0,
                                                    updated_at INTEGER);
                CREATE TABLE IF NOT EXISTS stats (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    suppressed INTEGER NOT NULL DEFAULT 0,
                    last_scan INTEGER,
                    last_error TEXT NOT NULL DEFAULT ''
                );
                INSERT OR IGNORE INTO stats (id, suppressed, last_error) VALUES (1, 0, '');
                """
            )

    def record_error(self, message: str) -> None:
        with self._open() as con:
            con.execute("UPDATE stats SET last_error = ? WHERE id = 1", (str(message)[:500],))

    # -- policy ------------------------------------------------------------

    def _zone(self, camera: str) -> str | None:
        raw = str(self._setting("camera_zones") or "").strip()
        mapping: dict[str, Any] = {}
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    mapping = parsed
            except ValueError:
                mapping = {}
        camera = str(camera or "")
        if camera in mapping and mapping[camera]:
            return str(mapping[camera])
        return camera or None

    def _enabled(self, source_app: str) -> bool:
        return source_app.lower() in self._csv("enabled_sources")

    def _allowed_label(self, source_app: str, label: str | None) -> bool:
        if source_app != "object":
            return True
        allowed = [item.strip().lower() for item in str(self._setting("allowed_labels") or "").split(",") if item.strip()]
        if not allowed or not label:
            return True
        return label.lower() in allowed

    def _confidence(self, value: Any) -> float | None:
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    # -- event builders ----------------------------------------------------

    def _base_event(self, *, app: str, source: str, kind: str, summary: str, severity: str,
                    camera: str, details: dict[str, Any], confidence: float | None = None,
                    label: str | None = None, dedupe_key: str | None = None,
                    at: Any = None) -> dict[str, Any]:
        return {"source_app": app, "source": source, "kind": kind, "summary": summary,
                "severity": severity, "zone": self._zone(camera), "details": details,
                "at": str(at) if at else None, "dedupe_key": dedupe_key, "label": label,
                "confidence": confidence}

    def _object_event(self, *, camera: str, frame_id: Any, label: str, confidence: float,
                      bbox: list[Any] | None, detection_id: Any = None,
                      attributes: dict[str, Any] | None = None, at: Any = None) -> dict[str, Any]:
        camera = str(camera or "")
        details = {"camera": camera, "label": label, "confidence": round(float(confidence), 4),
                   "bbox": bbox or []}
        if frame_id is not None:
            details["frame_id"] = frame_id
        if detection_id is not None:
            details["detection_id"] = detection_id
        if attributes:
            details["attributes"] = attributes
        key = f"object:{camera}:{label}:{frame_id if frame_id is not None else detection_id or 0}"
        return self._base_event(app="object", source="vision", kind=f"vision.{_slug(label)}.seen",
                                summary=f"{label} seen at {camera or 'unknown camera'} ({confidence:.2f})",
                                severity="info", camera=camera, details=details,
                                confidence=confidence, label=label, dedupe_key=key, at=at)

    def _track_events(self, *, camera: str, created: list[Any], lost: list[Any],
                      at: Any = None, labels: dict[int, str] | None = None) -> list[dict[str, Any]]:
        events = []
        camera = str(camera or "default")
        labels = labels or {}
        for raw_id in created:
            try:
                track_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            label = labels.get(track_id, "object")
            events.append(self._base_event(
                app="tracker", source="vision", kind="vision.track.created",
                summary=f"Track #{track_id} ({label}) started on {camera}", severity="info",
                camera=camera, details={"camera": camera, "track_id": track_id, "label": label},
                label=None, dedupe_key=f"track:{camera}:{track_id}", at=at))
        for raw_id in lost:
            try:
                track_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            label = labels.get(track_id, "object")
            events.append(self._base_event(
                app="tracker", source="vision", kind="vision.track.lost",
                summary=f"Track #{track_id} ({label}) lost on {camera}", severity="notice",
                camera=camera, details={"camera": camera, "track_id": track_id, "label": label},
                label=None, dedupe_key=f"track-lost:{camera}:{track_id}", at=at))
        return events

    def _plate_event(self, read: dict[str, Any], *, fallback_camera: str = "", at: Any = None) -> list[dict[str, Any]]:
        if not isinstance(read, dict) or not read:
            return []
        camera = str(read.get("camera") or fallback_camera or "")
        hit = bool(read.get("watchlist_hit") or read.get("list_type") in ("watch", "block"))
        display = str(read.get("plate_display") or read.get("plate_masked") or "")
        raw_plate = read.get("plate")
        display = display or (str(raw_plate) if (hit and raw_plate) else "***")
        confidence = self._confidence(read.get("confidence"))
        matched = read.get("matched") if isinstance(read.get("matched"), dict) else {}
        kind = "plate.watchlist.hit" if hit else "plate.read"
        summary = (f"Watchlist plate {display} read at {camera}" if hit
                   else f"Plate {display} read at {camera or 'unknown camera'}")
        severity = "warning" if hit else "info"
        details = {"camera": camera, "plate_display": display, "plate_hash": read.get("plate_hash", ""),
                   "watchlist_hit": hit, "list_type": read.get("list_type", ""),
                   "confidence": confidence}
        if read.get("id") is not None:
            details["read_id"] = read.get("id")
        if matched.get("label"):
            details["label"] = matched.get("label")
        if read.get("jurisdiction"):
            details["jurisdiction"] = read.get("jurisdiction")
        key = f"plate:{read.get('plate_hash') or display}:{camera}"
        return [self._base_event(app="plate", source="vision", kind=kind, summary=summary,
                                 severity=severity, camera=camera, details=details,
                                 confidence=confidence if confidence is not None else 1.0,
                                 label=None, dedupe_key=key, at=at or read.get("at"))]

    def _face_event(self, *, camera: str, matched: bool, person_id: Any = None,
                    similarity: Any = None, sighting_id: Any = None, frame_id: Any = None,
                    at: Any = None) -> dict[str, Any]:
        camera = str(camera or "")
        try:
            sim = round(float(similarity), 4) if similarity is not None else None
        except (TypeError, ValueError):
            sim = None
        details: dict[str, Any] = {"camera": camera, "unknown": not matched}
        if matched and person_id is not None:
            details["person_id"] = person_id
        if sighting_id is not None:
            details["sighting_id"] = sighting_id
        if frame_id is not None:
            details["frame_id"] = frame_id
        if sim is not None:
            details["similarity"] = sim
        if matched:
            kind = "vision.face.known"
            summary = f"Known person #{person_id} seen at {camera or 'unknown camera'}"
            dedupe_key = f"face:{person_id}:{camera}"
        else:
            kind = "vision.face.unknown"
            summary = f"Unknown visitor seen at {camera or 'unknown camera'}"
            dedupe_key = f"face:unknown:{camera}"
        return self._base_event(app="face", source="vision", kind=kind, summary=summary,
                                severity="info" if matched else "notice", camera=camera,
                                details=details, confidence=1.0, label="person",
                                dedupe_key=dedupe_key, at=at)

    # -- Path A: from tool results ----------------------------------------

    def events_from_tool_result(self, tool_name: str, args: dict[str, Any], result: Any) -> list[dict[str, Any]]:
        if tool_name not in WATCHED_TOOLS:
            return []
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except ValueError:
                return []
        if not isinstance(result, dict) or result.get("ok") is False:
            return []
        if tool_name == "object_detect":
            camera = str(args.get("camera") or "")
            frame_id = args.get("frame_id")
            events = []
            skipped = 0
            for item in result.get("detections") or []:
                if not isinstance(item, dict) or not item.get("label"):
                    skipped += 1
                    continue
                try:
                    confidence = float(item.get("confidence", 0.0))
                except (TypeError, ValueError):
                    skipped += 1
                    continue
                events.append(self._object_event(
                    camera=str(item.get("camera") or camera), frame_id=item.get("frame_id", frame_id),
                    label=str(item["label"]), confidence=confidence,
                    bbox=item.get("bbox") or [], detection_id=item.get("id"),
                    attributes=item.get("attributes") or {}, at=item.get("at_iso") or item.get("at")))
            if skipped:
                self.record_error(f"skipped {skipped} malformed object detection(s) in object_detect result")
            return events
        if tool_name == "track_update":
            return self._track_events(camera=str(result.get("camera") or args.get("camera") or "default"),
                                      created=list(result.get("created") or []),
                                      lost=list(result.get("lost") or []), at=result.get("at_iso"))
        if tool_name == "plate_record":
            return self._plate_event(result.get("read") or {}, fallback_camera=str(args.get("camera") or ""))
        if tool_name == "plate_detect":
            events = []
            for read in result.get("reads") or []:
                events.extend(self._plate_event(read, fallback_camera=str(args.get("camera") or "")))
            return events
        if tool_name == "face_match":
            sighting = result.get("sighting") if isinstance(result.get("sighting"), dict) else {}
            person = result.get("person") if isinstance(result.get("person"), dict) else {}
            matched = bool(result.get("matched")) and person.get("id") is not None
            return [self._face_event(
                camera=str(sighting.get("camera") or args.get("camera") or ""), matched=matched,
                person_id=person.get("id") if matched else None, similarity=result.get("similarity"),
                sighting_id=sighting.get("id"), frame_id=sighting.get("frame_id"),
                at=sighting.get("at_iso") or sighting.get("at"))]
        return []

    # -- queue / policy / delivery ----------------------------------------

    def enqueue(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        queued_ids: list[int] = []
        suppressed = 0
        now = self.now()
        dedupe_window = max(0, self._int_setting("dedupe_seconds", 30))
        max_rate = max(1, self._int_setting("max_events_per_minute", 60))
        min_conf = self._confidence(self._setting("min_confidence"))
        if min_conf is None:
            min_conf = 0.6
        dry_run = _bool(self._setting("dry_run"), False)
        with self._open() as con:
            for event in events:
                app = str(event.get("source_app") or "")
                if not self._enabled(app) or not self._allowed_label(app, event.get("label")):
                    suppressed += 1
                    continue
                conf = event.get("confidence")
                if app in ("object", "plate") and conf is not None and float(conf) < min_conf:
                    suppressed += 1
                    continue
                key = event.get("dedupe_key")
                if key and dedupe_window:
                    existing = con.execute(
                        "SELECT 1 FROM outbox WHERE dedupe_key = ? AND created_at >= ? "
                        "AND status IN ('pending', 'delivered', 'dry_run') LIMIT 1",
                        (key, now - dedupe_window)).fetchone()
                    if existing:
                        suppressed += 1
                        continue
                recent = con.execute(
                    "SELECT COUNT(*) FROM outbox WHERE created_at >= ? AND status != 'suppressed'",
                    (now - 60,)).fetchone()[0]
                if recent >= max_rate:
                    suppressed += 1
                    continue
                status = "dry_run" if dry_run else "pending"
                cursor = con.execute(
                    "INSERT INTO outbox (created_at, source_app, source, kind, summary, severity, zone, details, "
                    "at, dedupe_key, label, confidence, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (now, app, str(event.get("source") or "vision"), str(event.get("kind") or ""),
                     str(event.get("summary") or ""), str(event.get("severity") or "info"),
                     event.get("zone"), json.dumps(event.get("details") or {}, ensure_ascii=False),
                     event.get("at"), key, event.get("label"), conf, status))
                queued_ids.append(int(cursor.lastrowid))
            if suppressed:
                con.execute("UPDATE stats SET suppressed = suppressed + ? WHERE id = 1", (suppressed,))
        return {"queued": len(queued_ids), "suppressed": suppressed, "ids": queued_ids}

    def event_args(self, row: dict[str, Any]) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "source": row["source"], "kind": row["kind"], "summary": row["summary"],
            "severity": row["severity"], "details": json.loads(row.get("details") or "{}")}
        if row.get("zone"):
            payload["zone"] = row["zone"]
        if row.get("at"):
            payload["at"] = row["at"]
        if row.get("dedupe_key"):
            payload["dedupe_key"] = row["dedupe_key"]
        return payload

    def _cli_emit(self, payload: dict[str, Any]) -> Any:
        binary = shutil.which("eva") or "eva"
        command = [binary, "sentinel", "emit", "--source", str(payload["source"]),
                   "--kind", str(payload["kind"]), "--summary", str(payload["summary"]),
                   "--severity", str(payload.get("severity") or "info"),
                   "--details", json.dumps(payload.get("details") or {})]
        if payload.get("zone"):
            command += ["--zone", str(payload["zone"])]
        if payload.get("at"):
            command += ["--at", str(payload["at"])]
        if payload.get("dedupe_key"):
            command += ["--dedupe-key", str(payload["dedupe_key"])]
        command.append("--json")
        proc = subprocess.run(command, capture_output=True, timeout=30)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or b"").decode("utf-8", errors="replace").strip()
            raise BridgeError(f"CLI emit failed: {detail[-200:] or 'non-zero exit'}", reason="cli_failed")
        text = (proc.stdout or b"").decode("utf-8", errors="replace").strip()
        try:
            return json.loads(text)
        except ValueError:
            for line in reversed(text.splitlines()):
                line = line.strip()
                if line.startswith("{"):
                    try:
                        return json.loads(line)
                    except ValueError:
                        continue
            raise BridgeError("CLI returned no event receipt", reason="invalid_receipt") from None

    def _send(self, payload: dict[str, Any]) -> Any:
        if self._emitter is not None:
            return self._emitter(payload)
        tool_error = ""
        try:
            return self._services.tools.call("sentinel_emit", payload)
        except Exception as exc:  # noqa: BLE001 - nested tools may be unavailable outside a tool call
            tool_error = f"{type(exc).__name__}: {exc}"
        if not _bool(self._setting("cli_fallback"), True):
            raise BridgeError(f"nested sentinel_emit unavailable ({tool_error}); cli_fallback disabled",
                              reason="tool_unavailable")
        try:
            return self._cli_emit(payload)
        except Exception as exc:  # noqa: BLE001
            raise BridgeError(f"nested sentinel_emit failed ({tool_error}); {exc}", reason="delivery_failed") from exc

    def drain(self, *, limit: int = 100, ids: list[int] | None = None) -> dict[str, Any]:
        limit = max(1, min(int(limit or 100), 500))
        now = self.now()
        if ids:
            marks = ",".join("?" for _ in ids)
            query = f"SELECT * FROM outbox WHERE status = 'pending' AND id IN ({marks}) ORDER BY id LIMIT ?"
            params: tuple[Any, ...] = (*ids, limit)
        else:
            query = "SELECT * FROM outbox WHERE status = 'pending' ORDER BY id LIMIT ?"
            params = (limit,)
        with self._open() as con:
            rows = [dict(row) for row in con.execute(query, params).fetchall()]
        delivered = 0
        failed = 0
        results: list[dict[str, Any]] = []
        for row in rows:
            payload = self.event_args(row)
            try:
                sentinel_id = _receipt_id(self._send(payload))
                with self._open() as con:
                    con.execute("UPDATE outbox SET status = 'delivered', sentinel_event_id = ?, "
                                "delivered_at = ?, last_error = '' WHERE id = ?",
                                (sentinel_id, now, row["id"]))
                delivered += 1
                results.append({"id": row["id"], "ok": True, "sentinel_event_id": sentinel_id})
            except Exception as exc:  # noqa: BLE001 - keep pending/failed with error text
                attempts = int(row.get("attempts") or 0) + 1
                status = "failed" if attempts >= 5 else "pending"
                with self._open() as con:
                    con.execute("UPDATE outbox SET attempts = ?, status = ?, last_error = ? WHERE id = ?",
                                (attempts, status, str(exc)[:300], row["id"]))
                failed += 1
                results.append({"id": row["id"], "ok": False, "error": str(exc)[:300]})
        return {"ok": True, "delivered": delivered, "failed": failed, "results": results}

    # -- Path B: scan source DBs ------------------------------------------

    def _db_path(self, subdir: str, filename: str) -> Path:
        custom = str(self._setting("sources_dir") or "").strip()
        if custom:
            base = Path(custom)
            direct = base / filename
            nested = base / subdir / filename
            return nested if nested.exists() else direct
        base = Path(self._services.data_dir).parent
        candidates = [base / subdir / filename]
        home = getattr(self._services, "profile_home", None)
        if home:
            candidates.append(Path(home) / "plugin-data" / subdir / filename)
        for candidate in candidates:
            if candidate.exists():
                return candidate
        return candidates[0]

    def _cursor(self, con: sqlite3.Connection, name: str) -> int:
        row = con.execute("SELECT last_value FROM cursors WHERE source = ?", (name,)).fetchone()
        return int(row["last_value"]) if row else 0

    def _set_cursor(self, name: str, value: int) -> None:
        with self._open() as con:
            con.execute("INSERT INTO cursors (source, last_value, updated_at) VALUES (?, ?, ?) "
                        "ON CONFLICT(source) DO UPDATE SET last_value = excluded.last_value, "
                        "updated_at = excluded.updated_at", (name, int(value), self.now()))

    def _scan_page(self, path: Path, sql: str, params: tuple[Any, ...]) -> list[sqlite3.Row]:
        if not path.exists():
            return []
        try:
            con = sqlite3.connect(str(path), timeout=5)
            con.row_factory = sqlite3.Row
            try:
                return con.execute(sql, params).fetchall()
            finally:
                con.close()
        except sqlite3.Error as exc:
            # A present-but-unreadable source DB must be loud, not a silent empty scan.
            try:
                self.record_error(f"scan failed for {path} ({path.parent}): {exc}")
            except Exception:  # noqa: BLE001 - recording is best-effort
                pass
            return []

    def _scan_objects(self, batch: int) -> int:
        path = self._db_path("object-recognizer", "objects.db")
        with self._open() as con:
            cursor = self._cursor(con, "objects")
        rows = self._scan_page(path, "SELECT * FROM detections WHERE id > ? ORDER BY id LIMIT ?", (cursor, batch))
        if not rows:
            return 0
        events = []
        skipped = 0
        for row in rows:
            if not row["label"]:
                skipped += 1
                continue
            try:
                confidence = float(row["confidence"] or 0.0)
            except (TypeError, ValueError):
                skipped += 1
                continue
            try:
                bbox = json.loads(row["bbox"] or "[]")
            except (ValueError, TypeError):
                bbox = []
            try:
                attrs = json.loads(row["attributes"] or "{}")
            except (ValueError, TypeError):
                attrs = {}
            events.append(self._object_event(
                camera=str(row["camera"] or ""), frame_id=row["frame_id"], label=str(row["label"]),
                confidence=confidence, bbox=bbox, detection_id=row["id"],
                attributes=attrs, at=iso(row["at"])))
        self.enqueue(events)
        if skipped:
            self.record_error(f"skipped {skipped} malformed object detection row(s) in objects scan")
        self._set_cursor("objects", int(rows[-1]["id"]))
        return len(rows)

    def _scan_tracker(self, batch: int) -> int:
        path = self._db_path("tracker", "tracker.db")
        total = 0
        with self._open() as con:
            cursor = self._cursor(con, "tracker")
        rows = self._scan_page(path, "SELECT * FROM tracks WHERE id > ? ORDER BY id LIMIT ?", (cursor, batch))
        if rows:
            # One event per row with that row's own camera: a batch page may span cameras.
            events = []
            for row in rows:
                events.extend(self._track_events(
                    camera=str(row["camera"] or "default"), created=[int(row["id"])], lost=[],
                    labels={int(row["id"]): str(row["label"] or "object")}))
            self.enqueue(events)
            self._set_cursor("tracker", int(rows[-1]["id"]))
            total += len(rows)
        with self._open() as con:
            lost_cursor = self._cursor(con, "tracker_lost")
            lost_id_cursor = self._cursor(con, "tracker_lost_id")
        # Composite (ended_at, id) cursor: ended_at alone loses every further track that
        # ended in the same second once the cursor lands on that second.
        lost_rows = self._scan_page(
            path, "SELECT * FROM tracks WHERE ended_at IS NOT NULL "
                  "AND (ended_at > ? OR (ended_at = ? AND id > ?)) ORDER BY ended_at, id LIMIT ?",
            (lost_cursor, lost_cursor, lost_id_cursor, batch))
        if lost_rows:
            events = []
            for row in lost_rows:
                events.extend(self._track_events(
                    camera=str(row["camera"] or "default"), created=[],
                    lost=[int(row["id"])], labels={int(row["id"]): str(row["label"] or "object")}))
            self.enqueue(events)
            self._set_cursor("tracker_lost", int(lost_rows[-1]["ended_at"]))
            self._set_cursor("tracker_lost_id", int(lost_rows[-1]["id"]))
            total += len(lost_rows)
        return total

    def _scan_plates(self, batch: int) -> int:
        path = self._db_path("plate-reader", "plates.db")
        with self._open() as con:
            cursor = self._cursor(con, "plates")
        rows = self._scan_page(path, "SELECT * FROM reads WHERE id > ? ORDER BY id LIMIT ?", (cursor, batch))
        if not rows:
            return 0
        events = []
        for row in rows:
            try:
                matched = json.loads(row["matched"] or "{}")
            except (ValueError, TypeError):
                matched = {}
            hit = row["list_type"] in ("watch", "block")
            # Privacy: the raw plate may only surface on a watchlist hit; other reads
            # carry the masked display (or none, which _plate_event renders as ***).
            display = (row["plate"] or row["plate_masked"] or "") if hit else (row["plate_masked"] or "")
            read = {"id": row["id"], "at": row["at"], "camera": row["camera"], "confidence": row["confidence"],
                    "plate_hash": row["plate_hash"], "plate": row["plate"] or None,
                    "plate_display": display, "watchlist_hit": hit, "list_type": row["list_type"],
                    "matched": matched, "jurisdiction": row["jurisdiction"]}
            events.extend(self._plate_event(read, at=iso(row["at"])))
        self.enqueue(events)
        self._set_cursor("plates", int(rows[-1]["id"]))
        return len(rows)

    def _scan_faces(self, batch: int) -> int:
        path = self._db_path("face-recognizer", "faces.db")
        with self._open() as con:
            cursor = self._cursor(con, "faces")
        rows = self._scan_page(
            path, "SELECT s.*, p.name AS person_name FROM sightings s LEFT JOIN people p ON p.id = s.person_id "
                  "WHERE s.id > ? ORDER BY s.id LIMIT ?", (cursor, batch))
        if not rows:
            return 0
        events = []
        for row in rows:
            matched = row["person_id"] is not None
            events.append(self._face_event(
                camera=str(row["camera"] or ""), matched=matched, person_id=row["person_id"],
                similarity=row["confidence"], sighting_id=row["id"], frame_id=row["frame_id"],
                at=iso(row["at"])))
        self.enqueue(events)
        self._set_cursor("faces", int(rows[-1]["id"]))
        return len(rows)

    def scan(self, *, max_pages: int = 25) -> dict[str, Any]:
        batch = max(1, min(self._int_setting("poll_batch", 200), 1000))
        sources = [("object", self._scan_objects), ("tracker", self._scan_tracker),
                   ("plate", self._scan_plates), ("face", self._scan_faces)]
        scanned = 0
        pages = 0
        for name, fn in sources:
            if not self._enabled(name):
                continue
            while pages < max_pages:
                try:
                    count = fn(batch)
                except Exception as exc:  # noqa: BLE001 - one malformed source must not block the rest
                    self.record_error(f"{name} scan failed: {exc}")
                    break
                scanned += count
                pages += 1
                if count < batch:
                    break
        with self._open() as con:
            con.execute("UPDATE stats SET last_scan = ? WHERE id = 1", (self.now(),))
        pending = self._count("pending")
        return {"ok": True, "scanned": scanned, "pending": pending}

    # -- status / events ---------------------------------------------------

    def _count(self, status: str) -> int:
        with self._open() as con:
            return int(con.execute("SELECT COUNT(*) FROM outbox WHERE status = ?", (status,)).fetchone()[0])

    def events(self, *, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 50), 500))
        with self._open() as con:
            if status:
                rows = con.execute("SELECT * FROM outbox WHERE status = ? ORDER BY id DESC LIMIT ?",
                                   (status, limit)).fetchall()
            else:
                rows = con.execute("SELECT * FROM outbox ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["details"] = json.loads(item.get("details") or "{}")
            item["created_iso"] = iso(item["created_at"])
            item["delivered_iso"] = iso(item.get("delivered_at"))
            out.append(item)
        return out

    def status(self) -> dict[str, Any]:
        with self._open() as con:
            counts = {row["status"]: row["n"] for row in con.execute(
                "SELECT status, COUNT(*) AS n FROM outbox GROUP BY status").fetchall()}
            cursors = {row["source"]: row["last_value"] for row in con.execute("SELECT * FROM cursors").fetchall()}
            stats = dict(con.execute("SELECT * FROM stats WHERE id = 1").fetchone())
        return {"ok": True, "db": str(self.path),
                "enabled_sources": self._csv("enabled_sources"),
                "min_confidence": self._confidence(self._setting("min_confidence")),
                "allowed_labels": str(self._setting("allowed_labels") or ""),
                "camera_zones": str(self._setting("camera_zones") or ""),
                "dedupe_seconds": self._int_setting("dedupe_seconds", 30),
                "max_events_per_minute": self._int_setting("max_events_per_minute", 60),
                "dry_run": _bool(self._setting("dry_run"), False),
                "cli_fallback": _bool(self._setting("cli_fallback"), True),
                "outbox": counts, "pending": counts.get("pending", 0),
                "cursors": cursors, "suppressed": int(stats.get("suppressed") or 0),
                "last_scan": iso(stats.get("last_scan")), "last_error": stats.get("last_error") or ""}
