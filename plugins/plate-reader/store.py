"""Plate reading store: normalization, hashed-by-default storage, watchlist and OCR."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

PLATE_LISTS = ("watch", "allow", "block")
DEFAULTS = {"store_mode": "hashed", "hash_salt": "eva-plate-reader", "tesseract_path": "tesseract",
            "ocr_timeout_seconds": 10}
_PLATE_TOKEN = re.compile(r"[A-Z0-9][A-Z0-9 \-]{1,12}[A-Z0-9]")


class PlateError(RuntimeError):
    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso(ts: int | float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_plate(value: str) -> str:
    norm = re.sub(r"[^A-Z0-9]", "", str(value or "").upper())
    if not 2 <= len(norm) <= 12:
        raise PlateError("plate must contain 2-12 letters or digits", reason="bad_plate")
    return norm


def mask_plate(norm: str) -> str:
    if len(norm) <= 3:
        return "*" * len(norm)
    keep = 2
    return norm[:keep] + "*" * (len(norm) - keep - 1) + norm[-1]


class PlateStore:
    def __init__(self, services: Any, *, clock=time.time) -> None:
        self._services = services
        self._clock = clock
        data_dir = getattr(services, "data_dir", None)
        if not data_dir:
            home = getattr(services, "profile_home", None) or (Path.home() / ".hermes")
            data_dir = Path(home) / "plugin-data" / "plate-reader"
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "plates.db"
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
                CREATE TABLE IF NOT EXISTS reads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    at INTEGER NOT NULL,
                    received_at INTEGER NOT NULL,
                    camera TEXT NOT NULL DEFAULT '',
                    frame_id INTEGER,
                    plate_hash TEXT NOT NULL,
                    plate TEXT NOT NULL DEFAULT '',
                    plate_masked TEXT NOT NULL DEFAULT '',
                    jurisdiction TEXT NOT NULL DEFAULT '',
                    confidence REAL NOT NULL DEFAULT 1.0,
                    bbox TEXT NOT NULL DEFAULT '[]',
                    image_path TEXT NOT NULL DEFAULT '',
                    matched TEXT NOT NULL DEFAULT '',
                    list_type TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS reads_at ON reads(at);
                CREATE INDEX IF NOT EXISTS reads_hash ON reads(plate_hash);
                CREATE TABLE IF NOT EXISTS watchlist (
                    plate_norm TEXT PRIMARY KEY,
                    list_type TEXT NOT NULL DEFAULT 'watch',
                    label TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL
                );
                """
            )

    def _hash(self, norm: str) -> str:
        salt = str(self._setting("hash_salt") or "eva-plate-reader")
        return hashlib.sha256(f"{salt}:{norm}".encode("utf-8")).hexdigest()[:24]

    def _parse_time(self, value: Any, field: str) -> int | None:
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
            raise PlateError(f"cannot parse {field} {value!r}", reason="bad_time") from exc

    # -- watchlist ---------------------------------------------------------

    def _watch_row(self, row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["created_iso"] = iso(out["created_at"])
        return out

    def watchlist(self, *, action: str = "list", plate: str | None = None,
                  list_type: str | None = None, label: str | None = None,
                  notes: str | None = None) -> dict[str, Any]:
        if action == "list":
            with self._open() as con:
                rows = con.execute("SELECT * FROM watchlist ORDER BY plate_norm").fetchall()
            items = [self._watch_row(row) for row in rows]
            return {"count": len(items), "items": items}
        if action == "add":
            norm = normalize_plate(plate or "")
            kind = str(list_type or "watch").strip().lower()
            if kind not in PLATE_LISTS:
                raise PlateError("list_type must be watch, allow or block", reason="bad_list")
            with self._open() as con:
                con.execute(
                    "INSERT INTO watchlist (plate_norm, list_type, label, notes, created_at) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(plate_norm) DO UPDATE SET list_type = excluded.list_type, "
                    "label = excluded.label, notes = excluded.notes",
                    (norm, kind, str(label or "")[:120], str(notes or "")[:500], self.now()))
            return {"ok": True, "plate": norm, "list_type": kind}
        if action == "remove":
            norm = normalize_plate(plate or "")
            with self._open() as con:
                cursor = con.execute("DELETE FROM watchlist WHERE plate_norm = ?", (norm,))
            if not cursor.rowcount:
                raise PlateError(f"no watchlist entry for {norm}", reason="not_found")
            return {"ok": True, "removed": norm}
        raise PlateError("action must be list, add or remove", reason="bad_action")

    # -- reads -------------------------------------------------------------

    def _read_row(self, row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["bbox"] = json.loads(out.get("bbox") or "[]")
        matched = json.loads(out.get("matched") or "{}")
        out["matched"] = matched or None
        out["watchlist_hit"] = out.get("list_type") in ("watch", "block")
        out["plate"] = out["plate"] or None
        out["plate_display"] = out["plate"] or out["plate_masked"]
        out["at_iso"] = iso(out["at"])
        return out

    def record_read(self, *, plate: str, camera: str = "", frame_id: int | None = None,
                    confidence: float = 1.0, jurisdiction: str = "", bbox: list[float] | None = None,
                    image_path: str = "", at: Any = None, source: str = "manual") -> dict[str, Any]:
        norm = normalize_plate(plate)
        try:
            conf = max(0.0, min(float(confidence), 1.0))
        except (TypeError, ValueError) as exc:
            raise PlateError("confidence must be a number 0-1", reason="bad_read") from exc
        box = bbox or []
        if box and (not isinstance(box, (list, tuple)) or len(box) != 4):
            raise PlateError("bbox must be [x, y, w, h] or empty", reason="bad_read")
        try:
            box_json = json.dumps([float(v) for v in box])
        except (TypeError, ValueError) as exc:
            raise PlateError("bbox values must be numbers", reason="bad_read") from exc
        at_ts = self._parse_time(at, "at") or self.now()
        plate_hash = self._hash(norm)
        with self._open() as con:
            watch = con.execute("SELECT * FROM watchlist WHERE plate_norm = ?", (norm,)).fetchone()
            list_type = watch["list_type"] if watch else ""
            matched = ({"label": watch["label"], "list_type": watch["list_type"], "notes": watch["notes"]}
                       if watch else {})
            plain = str(self._setting("store_mode") or "hashed").lower() == "plain" or bool(watch)
            stored_plate = norm if plain else ""
            masked = mask_plate(norm)
            cursor = con.execute(
                "INSERT INTO reads (at, received_at, camera, frame_id, plate_hash, plate, plate_masked, "
                "jurisdiction, confidence, bbox, image_path, matched, list_type, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (at_ts, self.now(), str(camera or ""), frame_id, plate_hash, stored_plate, masked,
                 str(jurisdiction or "").upper()[:16], conf, box_json, str(image_path or ""),
                 json.dumps(matched, ensure_ascii=False), list_type, str(source or "")[:32]))
            read_id = int(cursor.lastrowid)
        read = self.read_get(read_id)
        return {"ok": True, "read": read, "watchlist_hit": read["watchlist_hit"]}

    def read_get(self, read_id: int) -> dict[str, Any]:
        with self._open() as con:
            row = con.execute("SELECT * FROM reads WHERE id = ?", (read_id,)).fetchone()
        if row is None:
            raise PlateError(f"no such read {read_id}", reason="not_found")
        return self._read_row(row)

    def reads(self, *, camera: str | None = None, plate: str | None = None,
              watchlist_hit: bool | None = None, since: Any = None, until: Any = None,
              limit: int = 50) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if camera:
            clauses.append("camera = ?")
            params.append(camera)
        if plate:
            norm = normalize_plate(plate)
            clauses.append("(plate_hash = ? OR plate = ?)")
            params.extend([self._hash(norm), norm])
        if watchlist_hit is not None:
            clauses.append("list_type IN ('watch', 'block')" if watchlist_hit else "list_type NOT IN ('watch', 'block')")
        for field, value in (("at >=", since), ("at <=", until)):
            ts = self._parse_time(value, field.split()[0])
            if ts is not None:
                clauses.append(f"{field} ?")
                params.append(ts)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        limit = max(1, min(int(limit or 50), 500))
        with self._open() as con:
            rows = con.execute(f"SELECT * FROM reads{where} ORDER BY at DESC, id DESC LIMIT ?",
                               (*params, limit)).fetchall()
        return [self._read_row(row) for row in rows]

    def summary(self, *, since: Any = None) -> dict[str, Any]:
        clauses: list[str] = []
        params: list[Any] = []
        ts = self._parse_time(since, "since") if since is not None else None
        if ts is not None:
            clauses.append("at >= ?")
            params.append(ts)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._open() as con:
            total = con.execute(f"SELECT COUNT(*) FROM reads{where}", params).fetchone()[0]
            unique = con.execute(f"SELECT COUNT(DISTINCT plate_hash) FROM reads{where}", params).fetchone()[0]
            hits = con.execute(f"SELECT COUNT(*) FROM reads{where}"
                               + (" AND" if where else " WHERE")
                               + " list_type IN ('watch', 'block')", params).fetchone()[0]
            repeats = con.execute(
                f"SELECT plate_hash, COUNT(*) AS n FROM reads{where} GROUP BY plate_hash "
                "HAVING COUNT(*) >= 2 ORDER BY n DESC, plate_hash LIMIT 10", params).fetchall()
            by_camera = con.execute(f"SELECT camera, COUNT(*) AS n FROM reads{where} GROUP BY camera", params).fetchall()
            last = con.execute("SELECT MAX(at) FROM reads").fetchone()[0]
        return {"ok": True, "total": total, "unique_plates": unique, "watchlist_hits": hits,
                "repeats": [{"plate_hash": row["plate_hash"], "count": row["n"]} for row in repeats],
                "by_camera": {row["camera"] or "": row["n"] for row in by_camera},
                "last_at": iso(last)}

    def detect(self, *, frame_path: str = "", camera: str = "", frame_id: int | None = None,
               plates: list[str] | None = None, at: Any = None, confidence: float = 1.0) -> dict[str, Any]:
        found: list[str] = []
        if plates:
            for plate in plates:
                found.append(normalize_plate(plate))
        else:
            if not frame_path:
                raise PlateError("frame_path or manual plates are required", reason="bad_request")
            source = Path(frame_path)
            if not source.is_file():
                raise PlateError(f"image file not found: {frame_path}", reason="not_found")
            tesseract = str(self._setting("tesseract_path") or "tesseract")
            if shutil.which(tesseract) is None:
                raise PlateError(f"tesseract executable not found: {tesseract}", reason="ocr_missing")
            try:
                proc = subprocess.run([tesseract, str(source), "stdout", "--psm", "7"],
                                      capture_output=True, timeout=int(self._setting("ocr_timeout_seconds") or 10))
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise PlateError(f"OCR failed: {type(exc).__name__}", reason="ocr_failed") from exc
            if proc.returncode != 0:
                raise PlateError("OCR failed: tesseract returned non-zero", reason="ocr_failed")
            text = (proc.stdout or b"").decode("utf-8", errors="replace").upper()
            for match in _PLATE_TOKEN.finditer(text):
                token = re.sub(r"[^A-Z0-9]", "", match.group(0))
                if 4 <= len(token) <= 10 and any(ch.isdigit() for ch in token):
                    found.append(token)
        stored = []
        for plate in dict.fromkeys(found):
            result = self.record_read(plate=plate, camera=camera, frame_id=frame_id, confidence=confidence,
                                      image_path=frame_path if not plates else "", at=at,
                                      source="manual" if plates else "tesseract")
            stored.append(result["read"])
        return {"ok": True, "stored": len(stored), "reads": stored}

    def status(self) -> dict[str, Any]:
        with self._open() as con:
            reads = con.execute("SELECT COUNT(*) FROM reads").fetchone()[0]
            watch = con.execute("SELECT COUNT(*) FROM watchlist").fetchone()[0]
        tesseract = str(self._setting("tesseract_path") or "tesseract")
        return {"ok": True, "store_mode": str(self._setting("store_mode") or "hashed"),
                "db": str(self.path), "reads": reads, "watchlist": watch,
                "tesseract_path": tesseract, "tesseract_found": shutil.which(tesseract) is not None}
