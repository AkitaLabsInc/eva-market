"""Detection store and pluggable backend calls for the object-recognizer plugin."""
from __future__ import annotations

import json
import sqlite3
import time
import urllib.request
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULTS = {"backend": "manual", "http_url": "", "http_timeout": 10, "min_confidence": 0.35,
            "allowed_labels": ""}


class ObjectError(RuntimeError):
    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso(ts: int | float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class ObjectStore:
    def __init__(self, services: Any, *, clock=time.time) -> None:
        self._services = services
        self._clock = clock
        data_dir = getattr(services, "data_dir", None)
        if not data_dir:
            home = getattr(services, "profile_home", None) or (Path.home() / ".hermes")
            data_dir = Path(home) / "plugin-data" / "object-recognizer"
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "objects.db"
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
                CREATE TABLE IF NOT EXISTS detections (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    at INTEGER NOT NULL,
                    received_at INTEGER NOT NULL,
                    camera TEXT NOT NULL DEFAULT '',
                    frame_id INTEGER,
                    label TEXT NOT NULL,
                    confidence REAL NOT NULL DEFAULT 0.5,
                    bbox TEXT NOT NULL DEFAULT '[]',
                    attributes TEXT NOT NULL DEFAULT '{}',
                    source TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS detections_at ON detections(at);
                CREATE INDEX IF NOT EXISTS detections_label ON detections(label);
                CREATE INDEX IF NOT EXISTS detections_camera ON detections(camera);
                """
            )

    def _parse_time(self, value: Any, field: str = "time") -> int | None:
        if value is None or value == "":
            return None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return int(value)
        text = str(value).strip()
        try:
            if text.replace(".", "", 1).lstrip("-").isdigit():
                return int(float(text))
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return int(parsed.timestamp())
        except ValueError as exc:
            raise ObjectError(f"cannot parse {field} {value!r}", reason="bad_time") from exc

    def _row(self, row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["bbox"] = json.loads(out.get("bbox") or "[]")
        out["attributes"] = json.loads(out.get("attributes") or "{}")
        out["at_iso"] = iso(out["at"])
        return out

    def _allowed(self, label: str) -> bool:
        raw = str(self._setting("allowed_labels") or "").strip()
        if not raw:
            return True
        allowed = {item.strip().lower() for item in raw.split(",") if item.strip()}
        return label.lower() in allowed

    def _normalize_detection(self, item: Any) -> dict[str, Any]:
        if not isinstance(item, dict):
            raise ObjectError("each detection must be an object", reason="bad_detection")
        label = str(item.get("label") or "").strip()
        if not label:
            raise ObjectError("detection needs a label", reason="bad_detection")
        try:
            confidence = float(item.get("confidence", 0.5))
        except (TypeError, ValueError) as exc:
            raise ObjectError("confidence must be a number 0-1", reason="bad_detection") from exc
        if not 0.0 <= confidence <= 1.0:
            raise ObjectError("confidence must be between 0 and 1", reason="bad_detection")
        bbox = item.get("bbox") or []
        if not isinstance(bbox, (list, tuple)) or len(bbox) not in (0, 4):
            raise ObjectError("bbox must be [x, y, w, h] numbers or omitted", reason="bad_detection")
        try:
            bbox = [float(v) for v in bbox]
        except (TypeError, ValueError) as exc:
            raise ObjectError("bbox values must be numbers", reason="bad_detection") from exc
        attributes = item.get("attributes") or {}
        if not isinstance(attributes, dict):
            raise ObjectError("attributes must be an object", reason="bad_detection")
        return {"label": label[:64], "confidence": confidence, "bbox": bbox, "attributes": attributes}

    def _http_detect(self, *, camera: str, frame_id: int | None, frame_path: str) -> list[Any]:
        url = str(self._setting("http_url") or "").strip()
        if not url:
            raise ObjectError("backend=http needs http_url configured", reason="bad_backend")
        payload = json.dumps({"camera": camera, "frame_id": frame_id, "frame_path": frame_path}).encode("utf-8")
        request = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"},
                                         method="POST")
        try:
            with urllib.request.urlopen(request, timeout=float(self._setting("http_timeout") or 10)) as response:
                data = json.loads(response.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - network boundary
            raise ObjectError(f"detector endpoint failed ({type(exc).__name__}): {exc}", reason="backend_failed") from exc
        detections = data.get("detections") if isinstance(data, dict) else data
        if not isinstance(detections, list):
            raise ObjectError("detector endpoint did not return a detections list", reason="backend_failed")
        return detections

    def detect(self, *, detections: list[Any] | None = None, camera: str = "", frame_id: int | None = None,
               frame_path: str = "", at: Any = None, backend: str | None = None,
               min_confidence: float | None = None) -> dict[str, Any]:
        mode = str(backend or self._setting("backend") or "manual").strip().lower()
        if mode not in ("manual", "http"):
            raise ObjectError("backend must be manual or http", reason="bad_backend")
        if mode == "http" and detections is None:
            detections = self._http_detect(camera=camera, frame_id=frame_id, frame_path=frame_path)
        if detections is None:
            raise ObjectError("manual backend needs a detections list", reason="bad_detection")
        if not isinstance(detections, list):
            raise ObjectError("detections must be a list", reason="bad_detection")
        try:
            threshold = float(min_confidence if min_confidence is not None else self._setting("min_confidence"))
        except (TypeError, ValueError):
            threshold = 0.35
        at_ts = self._parse_time(at, "at") or self.now()
        stored: list[dict[str, Any]] = []
        skipped = 0
        # validate the whole batch before storing anything, so a bad item
        # cannot leave earlier items persisted behind the raised error
        normalized = [self._normalize_detection(item) for item in detections]
        for detection in normalized:
            if detection["confidence"] < threshold or not self._allowed(detection["label"]):
                skipped += 1
                continue
            with self._open() as con:
                cursor = con.execute(
                    "INSERT INTO detections (at, received_at, camera, frame_id, label, confidence, bbox, "
                    "attributes, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (at_ts, self.now(), str(camera or ""), frame_id, detection["label"],
                     detection["confidence"], json.dumps(detection["bbox"]),
                     json.dumps(detection["attributes"], ensure_ascii=False), mode))
                detection_id = int(cursor.lastrowid)
            stored.append(self.detection_get(detection_id))
        return {"ok": True, "stored": len(stored), "skipped": skipped, "detections": stored}

    def detection_get(self, detection_id: int) -> dict[str, Any]:
        with self._open() as con:
            row = con.execute("SELECT * FROM detections WHERE id = ?", (detection_id,)).fetchone()
        if row is None:
            raise ObjectError(f"no such detection {detection_id}", reason="not_found")
        return self._row(row)

    def events(self, *, camera: str | None = None, label: str | None = None,
               min_confidence: float | None = None, since: Any = None, until: Any = None,
               limit: int = 50) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if camera:
            clauses.append("camera = ?")
            params.append(camera)
        if label:
            clauses.append("label = ?")
            params.append(label)
        if min_confidence is not None:
            clauses.append("confidence >= ?")
            params.append(float(min_confidence))
        for field, value in (("at >=", since), ("at <=", until)):
            ts = self._parse_time(value, field.split()[0])
            if ts is not None:
                clauses.append(f"{field} ?")
                params.append(ts)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        limit = max(1, min(int(limit or 50), 500))
        with self._open() as con:
            rows = con.execute(f"SELECT * FROM detections{where} ORDER BY at DESC, id DESC LIMIT ?",
                               (*params, limit)).fetchall()
        return [self._row(row) for row in rows]

    def summary(self, *, since: Any = None) -> dict[str, Any]:
        clauses: list[str] = []
        params: list[Any] = []
        ts = self._parse_time(since, "since") if since is not None else None
        if ts is not None:
            clauses.append("at >= ?")
            params.append(ts)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._open() as con:
            rows = con.execute(
                f"SELECT label, COUNT(*) AS n, MAX(at) AS last_at, AVG(confidence) AS avg_conf "
                f"FROM detections{where} GROUP BY label ORDER BY n DESC", params).fetchall()
            total = con.execute(f"SELECT COUNT(*) FROM detections{where}", params).fetchone()[0]
            last = con.execute("SELECT MAX(at) FROM detections").fetchone()[0]
        labels = {row["label"]: {"count": row["n"], "last_at": iso(row["last_at"]),
                                 "avg_confidence": round(float(row["avg_conf"] or 0), 3)} for row in rows}
        return {"ok": True, "total": total, "labels": labels, "last_at": iso(last)}

    def status(self) -> dict[str, Any]:
        with self._open() as con:
            total = con.execute("SELECT COUNT(*) FROM detections").fetchone()[0]
            labels = [row[0] for row in con.execute("SELECT DISTINCT label FROM detections ORDER BY label").fetchall()]
            cameras = [row[0] for row in con.execute(
                "SELECT DISTINCT camera FROM detections WHERE camera != '' ORDER BY camera").fetchall()]
        configured = self._setting("min_confidence")
        try:
            min_confidence = float(configured) if configured is not None else 0.35
        except (TypeError, ValueError):
            min_confidence = 0.35
        return {"ok": True, "backend": str(self._setting("backend") or "manual"),
                "http_url_set": bool(str(self._setting("http_url") or "").strip()),
                "min_confidence": min_confidence,
                "allowed_labels": str(self._setting("allowed_labels") or ""),
                "db": str(self.path), "detections": total, "labels": labels, "cameras": cameras}
