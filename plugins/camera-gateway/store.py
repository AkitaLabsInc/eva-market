"""Camera registry, frame capture and retention for the camera-gateway plugin."""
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

KINDS = ("sim", "file", "rtsp", "device")
DEFAULTS = {"retention_hours": 24, "stale_seconds": 300, "snapshot_timeout_seconds": 15,
            "ffmpeg_path": "ffmpeg"}
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")


class CameraError(RuntimeError):
    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso(ts: int | float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    if not slug:
        raise CameraError("camera name needs at least one letter or digit", reason="bad_name")
    return slug[:64]


def sim_ppm(name: str, now: int, width: int = 160, height: int = 90) -> bytes:
    """Deterministic synthetic frame (gradient + timestamp tint) for simulator cameras."""
    seed = int(hashlib.sha256(f"{name}:{now}".encode()).hexdigest()[:4], 16)
    header = f"P6\n{width} {height}\n255\n".encode()
    pixels = bytearray(width * height * 3)
    index = 0
    for y in range(height):
        for x in range(width):
            pixels[index] = (x * 255 // width + seed) % 256
            pixels[index + 1] = (y * 255 // height + seed // 3) % 256
            pixels[index + 2] = (seed // 7 + (now % 97)) % 256
            index += 3
    return header + bytes(pixels)


def _file_dims(path: Path) -> tuple[int, int]:
    try:
        with path.open("rb") as handle:
            head = handle.read(64)
        if head.startswith(b"P6"):
            parts = head.split(b"\n", 3)
            if len(parts) >= 3:
                w, h = parts[1].split()[:2]
                return int(w), int(h)
    except (OSError, ValueError):
        pass
    return 0, 0


class CameraStore:
    def __init__(self, services: Any, *, clock=time.time) -> None:
        self._services = services
        self._clock = clock
        data_dir = getattr(services, "data_dir", None)
        if not data_dir:
            home = getattr(services, "profile_home", None) or (Path.home() / ".hermes")
            data_dir = Path(home) / "plugin-data" / "camera-gateway"
        self.data_dir = Path(data_dir)
        self.frames_dir = self.data_dir / "frames"
        self.frames_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "cameras.db"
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
                CREATE TABLE IF NOT EXISTS cameras (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    uri TEXT NOT NULL DEFAULT '',
                    zone TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at INTEGER NOT NULL,
                    last_frame_at INTEGER,
                    last_error TEXT NOT NULL DEFAULT '',
                    meta TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS frames (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    camera_id TEXT NOT NULL,
                    at INTEGER NOT NULL,
                    path TEXT NOT NULL,
                    sha TEXT NOT NULL,
                    width INTEGER NOT NULL DEFAULT 0,
                    height INTEGER NOT NULL DEFAULT 0,
                    size INTEGER NOT NULL DEFAULT 0,
                    meta TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS frames_at ON frames(at);
                CREATE INDEX IF NOT EXISTS frames_camera ON frames(camera_id, at);
                """
            )

    # -- cameras -----------------------------------------------------------

    def _camera_row(self, row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["enabled"] = bool(out["enabled"])
        out["meta"] = json.loads(out.get("meta") or "{}")
        out["last_frame_iso"] = iso(out.get("last_frame_at"))
        return out

    def camera_get(self, camera_id: str) -> dict[str, Any]:
        with self._open() as con:
            row = con.execute("SELECT * FROM cameras WHERE id = ?", (camera_id,)).fetchone()
        if row is None:
            raise CameraError(f"no such camera {camera_id!r}", reason="not_found")
        return self._camera_row(row)

    def camera_list(self) -> list[dict[str, Any]]:
        with self._open() as con:
            rows = con.execute("SELECT * FROM cameras ORDER BY id").fetchall()
        return [self._camera_row(row) for row in rows]

    def camera_add(self, *, name: str, kind: str = "sim", uri: str = "", zone: str = "",
                   meta: dict[str, Any] | None = None, camera_id: str | None = None) -> dict[str, Any]:
        if not str(name or "").strip():
            raise CameraError("camera name is required", reason="bad_camera")
        if kind not in KINDS:
            raise CameraError("kind must be sim, file, rtsp or device", reason="bad_camera")
        uri = str(uri or "").strip()
        if kind == "file":
            if not uri or not Path(uri).is_file():
                raise CameraError("file camera needs uri pointing at an existing file", reason="bad_camera")
        elif kind == "rtsp":
            if not (uri.startswith("rtsp://") or uri.startswith("rtsps://")):
                raise CameraError("rtsp camera needs an rtsp:// or rtsps:// uri", reason="bad_camera")
        elif kind == "device":
            if not uri:
                raise CameraError("device camera needs a device path", reason="bad_camera")
        ident = (camera_id or _slugify(name)).lower()
        if not _SLUG.match(ident):
            raise CameraError("camera id must be lowercase letters, digits, dots, dashes or underscores",
                              reason="bad_camera")
        try:
            meta_json = json.dumps(meta or {}, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError) as exc:
            raise CameraError("meta must be JSON-serialisable", reason="bad_camera") from exc
        with self._open() as con:
            if con.execute("SELECT 1 FROM cameras WHERE id = ?", (ident,)).fetchone():
                raise CameraError(f"camera {ident!r} already exists", reason="camera_exists")
            con.execute(
                "INSERT INTO cameras (id, name, kind, uri, zone, enabled, created_at, meta) "
                "VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
                (ident, str(name).strip(), kind, uri, str(zone or ""), self.now(), meta_json))
        return self.camera_get(ident)

    def camera_remove(self, camera_id: str) -> dict[str, Any]:
        # Collect/unlink every recorded frame path before deleting rows.
        # frames() caps at 500, which previously orphaned older files.
        frames_root = self.frames_dir.resolve()
        frames_removed = 0
        removed_files = 0
        offset = 0
        while True:
            with self._open() as con:
                rows = con.execute(
                    "SELECT path FROM frames WHERE camera_id = ? ORDER BY id LIMIT ? OFFSET ?",
                    (camera_id, 500, offset)).fetchall()
            if not rows:
                break
            frames_removed += len(rows)
            offset += len(rows)
            for row in rows:
                candidate = Path(row["path"])
                try:
                    if not candidate.resolve().is_relative_to(frames_root):
                        continue
                    candidate.unlink()
                    removed_files += 1
                except (OSError, RuntimeError):
                    pass
            if len(rows) < 500:
                break
        with self._open() as con:
            cursor = con.execute("DELETE FROM cameras WHERE id = ?", (camera_id,))
            con.execute("DELETE FROM frames WHERE camera_id = ?", (camera_id,))
        if not cursor.rowcount:
            raise CameraError(f"no such camera {camera_id!r}", reason="not_found")
        return {"ok": True, "removed": camera_id, "frames_removed": frames_removed,
                "files_removed": removed_files}

    # -- capture -----------------------------------------------------------

    def snapshot(self, camera_id: str) -> dict[str, Any]:
        camera = self.camera_get(camera_id)
        now = self.now()
        kind = camera["kind"]
        uri = camera["uri"]
        suffix = ".ppm"
        width = height = 0
        try:
            if kind == "sim":
                data = sim_ppm(camera["id"], now)
                width, height = 160, 90
            elif kind == "file":
                source = Path(uri)
                if not source.is_file():
                    raise CameraError(f"source file is missing: {uri}", reason="capture_failed")
                data = source.read_bytes()
                suffix = source.suffix or ".bin"
                width, height = _file_dims(source)
            else:  # rtsp / device: optional ffmpeg capture
                ffmpeg = str(self._setting("ffmpeg_path") or "ffmpeg")
                if shutil.which(ffmpeg) is None:
                    raise CameraError(f"ffmpeg executable not found: {ffmpeg}", reason="capture_failed")
                suffix = ".jpg"
                target_tmp = self.frames_dir / f".capture-{camera['id']}-{now}.jpg"
                command = [ffmpeg, "-y", "-loglevel", "error", "-i", uri, "-frames:v", "1", str(target_tmp)]
                try:
                    proc = subprocess.run(command, capture_output=True, timeout=int(self._setting("snapshot_timeout_seconds") or 15))
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise CameraError(f"capture failed: {type(exc).__name__}", reason="capture_failed") from exc
                if proc.returncode != 0 or not target_tmp.is_file() or not target_tmp.stat().st_size:
                    detail = (proc.stderr or b"").decode("utf-8", errors="replace").strip().splitlines()
                    target_tmp.unlink(missing_ok=True)
                    raise CameraError(f"capture failed: {detail[-1] if detail else 'ffmpeg error'}", reason="capture_failed")
                data = target_tmp.read_bytes()
                target_tmp.unlink(missing_ok=True)
        except CameraError as exc:
            with self._open() as con:
                con.execute("UPDATE cameras SET last_error = ? WHERE id = ?", (str(exc), camera_id))
            raise
        sha = hashlib.sha256(data).hexdigest()
        target = self.frames_dir / f"{camera['id']}-{now}-{sha[:8]}{suffix}"
        target.write_bytes(data)
        with self._open() as con:
            cursor = con.execute(
                "INSERT INTO frames (camera_id, at, path, sha, width, height, size) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (camera_id, now, str(target), sha, width, height, len(data)))
            frame_id = int(cursor.lastrowid)
            con.execute("UPDATE cameras SET last_frame_at = ?, last_error = '' WHERE id = ?", (now, camera_id))
        return self.frame_get(frame_id)

    def frame_get(self, frame_id: int) -> dict[str, Any]:
        with self._open() as con:
            row = con.execute("SELECT * FROM frames WHERE id = ?", (frame_id,)).fetchone()
        if row is None:
            raise CameraError(f"no such frame {frame_id}", reason="not_found")
        out = dict(row)
        out["meta"] = json.loads(out.get("meta") or "{}")
        out["at_iso"] = iso(out["at"])
        return out

    def frames(self, *, camera_id: str | None = None, since: Any = None, limit: int = 50) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if camera_id:
            clauses.append("camera_id = ?")
            params.append(camera_id)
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
                raise CameraError(f"cannot parse since {since!r}", reason="bad_query") from exc
            clauses.append("at >= ?")
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        limit = max(1, min(int(limit or 50), 500))
        with self._open() as con:
            rows = con.execute(f"SELECT * FROM frames{where} ORDER BY id DESC LIMIT ?",
                               (*params, limit)).fetchall()
        return [self.frame_get(row["id"]) for row in rows]

    def health(self) -> dict[str, Any]:
        now = self.now()
        stale_seconds = int(self._setting("stale_seconds") or 300)
        cameras = []
        stale: list[str] = []
        for camera in self.camera_list():
            item = dict(camera)
            last = camera.get("last_frame_at")
            age = (now - int(last)) if last else None
            item["age_seconds"] = age
            item["stale"] = bool(camera["enabled"] and (age is None or age > stale_seconds))
            if item["stale"]:
                stale.append(camera["id"])
            cameras.append(item)
        return {"ok": True, "now": iso(now), "stale_seconds": stale_seconds,
                "cameras": cameras, "stale": stale, "healthy": not stale}

    def prune(self, retention_hours: float | None = None) -> dict[str, Any]:
        hours = float(retention_hours) if retention_hours is not None else float(self._setting("retention_hours") or 24)
        hours = max(0.01, min(hours, 87600.0))
        cutoff = self.now() - int(hours * 3600)
        with self._open() as con:
            rows = con.execute("SELECT id, path FROM frames WHERE at < ?", (cutoff,)).fetchall()
            con.executemany("DELETE FROM frames WHERE id = ?", [(row["id"],) for row in rows])
        files = 0
        for row in rows:
            try:
                Path(row["path"]).unlink()
                files += 1
            except OSError:
                pass
        return {"ok": True, "retention_hours": hours, "frames_removed": len(rows), "files_removed": files}
