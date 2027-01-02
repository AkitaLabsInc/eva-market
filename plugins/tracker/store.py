"""Multi-object tracker store: IoU/centroid association, paths and lifecycle in SQLite."""
from __future__ import annotations

import json
import math
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULTS = {"iou_threshold": 0.3, "max_age": 5, "max_distance": 0.15}


class TrackError(RuntimeError):
    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso(ts: int | float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def bbox_iou(a: list[float], b: list[float]) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ax2, ay2 = ax1 + aw, ay1 + ah
    bx2, by2 = bx1 + bw, by1 + bh
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


def centroid(bbox: list[float]) -> list[float]:
    return [round(bbox[0] + bbox[2] / 2.0, 5), round(bbox[1] + bbox[3] / 2.0, 5)]


def centroid_distance(a: list[float], b: list[float]) -> float:
    return math.dist(centroid(a), centroid(b))


class TrackStore:
    def __init__(self, services: Any, *, clock=time.time) -> None:
        self._services = services
        self._clock = clock
        data_dir = getattr(services, "data_dir", None)
        if not data_dir:
            home = getattr(services, "profile_home", None) or (Path.home() / ".hermes")
            data_dir = Path(home) / "plugin-data" / "tracker"
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "tracker.db"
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

    def _num_setting(self, key: str, default: float, low: float, high: float) -> float:
        try:
            return max(low, min(float(self._settings.get(key, default)), high))
        except (TypeError, ValueError):
            return default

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
                CREATE TABLE IF NOT EXISTS tracks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    camera TEXT NOT NULL DEFAULT 'default',
                    label TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'active',
                    first_seen INTEGER NOT NULL,
                    last_seen INTEGER NOT NULL,
                    hits INTEGER NOT NULL DEFAULT 1,
                    missed INTEGER NOT NULL DEFAULT 0,
                    bbox TEXT NOT NULL DEFAULT '[]',
                    path TEXT NOT NULL DEFAULT '[]',
                    confidence REAL NOT NULL DEFAULT 0.5,
                    attributes TEXT NOT NULL DEFAULT '{}',
                    ended_at INTEGER
                );
                CREATE INDEX IF NOT EXISTS tracks_camera ON tracks(camera, state);
                """
            )

    def _parse_time(self, value: Any) -> int | None:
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
            raise TrackError(f"cannot parse time {value!r}", reason="bad_time") from exc

    def _row(self, row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["bbox"] = json.loads(out.get("bbox") or "[]")
        out["path"] = json.loads(out.get("path") or "[]")
        out["attributes"] = json.loads(out.get("attributes") or "{}")
        out["first_seen_iso"] = iso(out["first_seen"])
        out["last_seen_iso"] = iso(out["last_seen"])
        out["dwell_seconds"] = max(0, int(out["last_seen"]) - int(out["first_seen"]))
        return out

    def _validate_detections(self, detections: Any) -> list[dict[str, Any]]:
        if not isinstance(detections, list):
            raise TrackError("detections must be a list", reason="bad_detection")
        cleaned: list[dict[str, Any]] = []
        for item in detections:
            if not isinstance(item, dict):
                raise TrackError("each detection must be an object", reason="bad_detection")
            label = str(item.get("label") or "").strip()
            if not label:
                raise TrackError("detection needs a label", reason="bad_detection")
            bbox = item.get("bbox")
            if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                raise TrackError("detection bbox must be [x, y, w, h]", reason="bad_detection")
            try:
                box = [float(v) for v in bbox]
            except (TypeError, ValueError) as exc:
                raise TrackError("bbox values must be numbers", reason="bad_detection") from exc
            if box[2] <= 0 or box[3] <= 0:
                raise TrackError("bbox width and height must be positive", reason="bad_detection")
            try:
                confidence = float(item.get("confidence", 0.5))
            except (TypeError, ValueError):
                confidence = 0.5
            attributes = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
            cleaned.append({"label": label[:64], "bbox": box, "confidence": confidence,
                            "attributes": attributes})
        return cleaned

    def track_update(self, *, camera: str = "default", detections: Any,
                     at: Any = None) -> dict[str, Any]:
        cleaned = self._validate_detections(detections)
        camera = str(camera or "default").strip()[:64] or "default"
        at_ts = self._parse_time(at) or self.now()
        iou_threshold = self._num_setting("iou_threshold", 0.3, 0.0, 1.0)
        max_age = int(self._num_setting("max_age", 5, 1, 100))
        max_distance = self._num_setting("max_distance", 0.15, 0.0, 10.0)
        matched: list[dict[str, Any]] = []
        created: list[int] = []
        missed_ids: list[int] = []
        lost_ids: list[int] = []
        with self._open() as con:
            active = [self._row(row) for row in con.execute(
                "SELECT * FROM tracks WHERE camera = ? AND state = 'active' ORDER BY id", (camera,)).fetchall()]
            pairs: list[tuple[float, int, int, float, float]] = []
            for di, detection in enumerate(cleaned):
                for ti, track in enumerate(active):
                    if track["label"] != detection["label"]:
                        continue
                    iou = bbox_iou(detection["bbox"], track["bbox"])
                    distance = centroid_distance(detection["bbox"], track["bbox"])
                    if iou >= iou_threshold:
                        pairs.append((iou, di, ti, iou, distance))
                    elif max_distance > 0 and distance <= max_distance:
                        pairs.append((max(1e-6, 1.0 - distance), di, ti, iou, distance))
            pairs.sort(key=lambda item: (-item[0], item[4], item[1], item[2]))
            used_det: set[int] = set()
            used_track: set[int] = set()
            for score, di, ti, iou, distance in pairs:
                if di in used_det or ti in used_track:
                    continue
                used_det.add(di)
                used_track.add(ti)
                detection = cleaned[di]
                track = active[ti]
                path = track["path"] + [centroid(detection["bbox"])]
                con.execute(
                    "UPDATE tracks SET last_seen = ?, hits = hits + 1, missed = 0, bbox = ?, path = ?, "
                    "confidence = ?, attributes = ? WHERE id = ?",
                    (at_ts, json.dumps(detection["bbox"]), json.dumps(path),
                     detection["confidence"], json.dumps(detection["attributes"], ensure_ascii=False),
                     track["id"]))
                matched.append({"detection_index": di, "track_id": track["id"],
                                "iou": round(iou, 3), "distance": round(distance, 3)})
            for ti, track in enumerate(active):
                if ti in used_track:
                    continue
                missed = int(track["missed"]) + 1
                if missed > max_age:
                    con.execute("UPDATE tracks SET missed = ?, state = 'lost', ended_at = ? WHERE id = ?",
                                (missed, at_ts, track["id"]))
                    lost_ids.append(track["id"])
                else:
                    con.execute("UPDATE tracks SET missed = ? WHERE id = ?", (missed, track["id"]))
                    missed_ids.append(track["id"])
            for di, detection in enumerate(cleaned):
                if di in used_det:
                    continue
                cursor = con.execute(
                    "INSERT INTO tracks (camera, label, state, first_seen, last_seen, hits, missed, bbox, path, "
                    "confidence, attributes) VALUES (?, ?, 'active', ?, ?, 1, 0, ?, ?, ?, ?)",
                    (camera, detection["label"], at_ts, at_ts, json.dumps(detection["bbox"]),
                     json.dumps([centroid(detection["bbox"])]), detection["confidence"],
                     json.dumps(detection["attributes"], ensure_ascii=False)))
                created.append(int(cursor.lastrowid))
            active_count = con.execute(
                "SELECT COUNT(*) FROM tracks WHERE camera = ? AND state = 'active'", (camera,)).fetchone()[0]
        return {"ok": True, "camera": camera, "at": at_ts, "at_iso": iso(at_ts),
                "detections": len(cleaned), "matched": matched, "created": created,
                "missed": missed_ids, "lost": lost_ids, "active": int(active_count)}

    def track_get(self, track_id: int) -> dict[str, Any]:
        with self._open() as con:
            row = con.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
        if row is None:
            raise TrackError(f"no such track {track_id}", reason="not_found")
        return self._row(row)

    def track_list(self, *, camera: str | None = None, label: str | None = None,
                   state: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if camera:
            clauses.append("camera = ?")
            params.append(camera)
        if label:
            clauses.append("label = ?")
            params.append(label)
        if state and state != "all":
            if state not in ("active", "lost"):
                raise TrackError("state must be active, lost or all", reason="bad_query")
            clauses.append("state = ?")
            params.append(state)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        limit = max(1, min(int(limit or 50), 500))
        with self._open() as con:
            rows = con.execute(f"SELECT * FROM tracks{where} ORDER BY last_seen DESC, id DESC LIMIT ?",
                               (*params, limit)).fetchall()
        return [self._row(row) for row in rows]

    def track_summary(self, *, camera: str | None = None) -> dict[str, Any]:
        clauses = ["1=1"]
        params: list[Any] = []
        if camera:
            clauses.append("camera = ?")
            params.append(camera)
        where = " WHERE " + " AND ".join(clauses)
        with self._open() as con:
            states = {row["state"]: row["n"] for row in con.execute(
                f"SELECT state, COUNT(*) AS n FROM tracks{where} GROUP BY state", params).fetchall()}
            labels = {row["label"]: row["n"] for row in con.execute(
                f"SELECT label, COUNT(*) AS n FROM tracks{where} GROUP BY label", params).fetchall()}
            dwell = con.execute(f"SELECT AVG(last_seen - first_seen) FROM tracks{where}", params).fetchone()[0]
        return {"ok": True, "states": states, "labels": labels,
                "active": states.get("active", 0), "lost": states.get("lost", 0),
                "avg_dwell_seconds": round(float(dwell or 0), 2)}

    def track_reset(self, *, camera: str | None = None, state: str | None = None) -> dict[str, Any]:
        clauses: list[str] = []
        params: list[Any] = []
        if camera:
            clauses.append("camera = ?")
            params.append(camera)
        if state:
            if state not in ("active", "lost"):
                raise TrackError("state must be active or lost", reason="bad_query")
            clauses.append("state = ?")
            params.append(state)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._open() as con:
            cursor = con.execute(f"DELETE FROM tracks{where}", params)
        return {"ok": True, "removed": int(cursor.rowcount)}
