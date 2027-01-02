"""Consent-first face vault: people, samples, cosine matching and anonymous sightings."""
from __future__ import annotations

import json
import math
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULTS = {"match_threshold": 0.78, "unknown_redacted": True}


class FaceError(RuntimeError):
    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso(ts: int | float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if not na or not nb:
        return 0.0
    return dot / (na * nb)


def validate_vector(value: Any, field: str = "embedding") -> list[float]:
    if not isinstance(value, (list, tuple)) or not value:
        raise FaceError(f"{field} must be a non-empty list of numbers", reason="bad_embedding")
    if len(value) > 1024:
        raise FaceError(f"{field} is longer than 1024 dimensions", reason="bad_embedding")
    out: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise FaceError(f"{field} values must be numbers", reason="bad_embedding")
        number = float(item)
        if not math.isfinite(number):
            raise FaceError(f"{field} values must be finite", reason="bad_embedding")
        out.append(number)
    return out


class FaceStore:
    def __init__(self, services: Any, *, clock=time.time) -> None:
        self._services = services
        self._clock = clock
        data_dir = getattr(services, "data_dir", None)
        if not data_dir:
            home = getattr(services, "profile_home", None) or (Path.home() / ".hermes")
            data_dir = Path(home) / "plugin-data" / "face-recognizer"
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "faces.db"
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
                CREATE TABLE IF NOT EXISTS people (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    consent INTEGER NOT NULL DEFAULT 0,
                    consent_ref TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    person_id INTEGER NOT NULL,
                    vector TEXT NOT NULL,
                    dim INTEGER NOT NULL,
                    created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS samples_person ON samples(person_id);
                CREATE TABLE IF NOT EXISTS sightings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    at INTEGER NOT NULL,
                    received_at INTEGER NOT NULL,
                    camera TEXT NOT NULL DEFAULT '',
                    frame_id INTEGER,
                    person_id INTEGER,
                    confidence REAL NOT NULL DEFAULT 0.0,
                    bbox TEXT NOT NULL DEFAULT '[]',
                    image_path TEXT NOT NULL DEFAULT '',
                    redacted INTEGER NOT NULL DEFAULT 1,
                    meta TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS sightings_at ON sightings(at);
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
            raise FaceError(f"cannot parse time {value!r}", reason="bad_time") from exc

    def enroll(self, *, name: str, embeddings: Any, consent: bool = False,
               consent_ref: str = "", notes: str = "") -> dict[str, Any]:
        if not str(name or "").strip():
            raise FaceError("name is required", reason="bad_person")
        if consent is not True:
            raise FaceError("explicit consent=true is required to enroll a face", reason="no_consent")
        if not isinstance(embeddings, list) or not embeddings:
            raise FaceError("embeddings must be a non-empty list of vectors", reason="bad_embedding")
        vectors = [validate_vector(item) for item in embeddings]
        dim = len(vectors[0])
        if any(len(vector) != dim for vector in vectors):
            raise FaceError("all embeddings must share the same dimension", reason="bad_embedding")
        now = self.now()
        with self._open() as con:
            cursor = con.execute(
                "INSERT INTO people (name, consent, consent_ref, notes, created_at) VALUES (?, 1, ?, ?, ?)",
                (str(name).strip()[:120], str(consent_ref or "")[:200], str(notes or "")[:500], now))
            person_id = int(cursor.lastrowid)
            con.executemany(
                "INSERT INTO samples (person_id, vector, dim, created_at) VALUES (?, ?, ?, ?)",
                [(person_id, json.dumps(vector), dim, now) for vector in vectors])
        return {"ok": True, "person": self.person(person_id), "samples": len(vectors)}

    def person(self, person_id: int) -> dict[str, Any]:
        with self._open() as con:
            row = con.execute(
                "SELECT p.*, (SELECT COUNT(*) FROM samples s WHERE s.person_id = p.id) AS samples "
                "FROM people p WHERE p.id = ?", (person_id,)).fetchone()
        if row is None:
            raise FaceError(f"no such person {person_id}", reason="not_found")
        out = dict(row)
        out["consent"] = bool(out["consent"])
        out["active"] = bool(out["active"])
        out["created_iso"] = iso(out["created_at"])
        return out

    def people(self, *, action: str = "list", person_id: int | None = None) -> dict[str, Any]:
        if action == "list":
            with self._open() as con:
                rows = con.execute(
                    "SELECT p.*, (SELECT COUNT(*) FROM samples s WHERE s.person_id = p.id) AS samples "
                    "FROM people p ORDER BY p.id").fetchall()
            items = []
            for row in rows:
                item = dict(row)
                item["consent"] = bool(item["consent"])
                item["active"] = bool(item["active"])
                item["created_iso"] = iso(item["created_at"])
                items.append(item)
            return {"count": len(items), "people": items}
        if action == "forget":
            if person_id is None:
                raise FaceError("person_id is required to forget", reason="bad_request")
            self.person(int(person_id))
            now = self.now()
            with self._open() as con:
                samples = con.execute("DELETE FROM samples WHERE person_id = ?", (person_id,)).rowcount
                sightings = con.execute(
                    "UPDATE sightings SET person_id = NULL, redacted = 1, meta = ? WHERE person_id = ?",
                    (json.dumps({"forgotten": True, "forgotten_at": now}), person_id)).rowcount
                con.execute("DELETE FROM people WHERE id = ?", (person_id,))
            return {"ok": True, "forgotten": int(person_id), "samples_removed": int(samples),
                    "sightings_anonymised": int(sightings)}
        raise FaceError("action must be list or forget", reason="bad_action")

    def match(self, *, embedding: Any, camera: str = "", frame_id: int | None = None,
              threshold: float | None = None, record_unknown: bool = True,
              bbox: list[float] | None = None, image_path: str = "", at: Any = None) -> dict[str, Any]:
        query = validate_vector(embedding, "embedding")
        try:
            limit = float(threshold if threshold is not None else self._setting("match_threshold"))
        except (TypeError, ValueError):
            limit = 0.78
        limit = max(-1.0, min(limit, 1.0))
        at_ts = self._parse_time(at) or self.now()
        box = bbox or []
        if box and (not isinstance(box, (list, tuple)) or len(box) != 4):
            raise FaceError("bbox must be [x, y, w, h] or empty", reason="bad_match")
        try:
            box_json = json.dumps([float(v) for v in box])
        except (TypeError, ValueError) as exc:
            raise FaceError("bbox values must be numbers", reason="bad_match") from exc
        best_person: dict[str, Any] | None = None
        best_score = -1.0
        with self._open() as con:
            rows = con.execute(
                "SELECT p.id, p.name, s.vector FROM samples s JOIN people p ON p.id = s.person_id "
                "WHERE p.active = 1 AND p.consent = 1").fetchall()
            scores: dict[int, tuple[str, float]] = {}
            for row in rows:
                try:
                    vector = json.loads(row["vector"])
                except ValueError:
                    continue
                score = cosine(query, vector)
                current = scores.get(row["id"])
                if current is None or score > current[1]:
                    scores[row["id"]] = (row["name"], score)
            for pid, (name, score) in scores.items():
                if score > best_score:
                    best_score, best_person = score, {"id": pid, "name": name}
            known = best_person is not None and best_score >= limit
            matched_person = best_person if known else None
            if known or record_unknown:
                redacted = 0 if known else (1 if bool(self._setting("unknown_redacted")) else 0)
                cursor = con.execute(
                    "INSERT INTO sightings (at, received_at, camera, frame_id, person_id, confidence, bbox, "
                    "image_path, redacted, meta) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (at_ts, self.now(), str(camera or ""), frame_id,
                     matched_person["id"] if matched_person else None,
                     round(max(0.0, best_score if best_score > -1.0 else 0.0), 4),
                     box_json, str(image_path or ""), redacted,
                     json.dumps({"unknown": not known})))
                sighting_id = int(cursor.lastrowid)
            else:
                sighting_id = None
        sighting = self.sighting_get(sighting_id) if sighting_id is not None else None
        out: dict[str, Any] = {"ok": True, "matched": bool(known), "person": matched_person,
                               "similarity": round(best_score, 4) if best_score > -1.0 else None,
                               "threshold": limit, "sighting": sighting}
        if not known:
            out["unknown"] = True
        return out

    def _sighting_row(self, row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["bbox"] = json.loads(out.get("bbox") or "[]")
        out["meta"] = json.loads(out.get("meta") or "{}")
        out["redacted"] = bool(out["redacted"])
        out["at_iso"] = iso(out["at"])
        return out

    def sighting_get(self, sighting_id: int) -> dict[str, Any]:
        with self._open() as con:
            row = con.execute(
                "SELECT s.*, p.name AS person_name FROM sightings s LEFT JOIN people p ON p.id = s.person_id "
                "WHERE s.id = ?", (sighting_id,)).fetchone()
        if row is None:
            raise FaceError(f"no such sighting {sighting_id}", reason="not_found")
        return self._sighting_row(row)

    def sightings(self, *, camera: str | None = None, person_id: int | None = None,
                  known: bool | None = None, since: Any = None, limit: int = 50) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if camera:
            clauses.append("s.camera = ?")
            params.append(camera)
        if person_id is not None:
            clauses.append("s.person_id = ?")
            params.append(int(person_id))
        if known is True:
            clauses.append("s.person_id IS NOT NULL")
        elif known is False:
            clauses.append("s.person_id IS NULL")
        if since is not None:
            ts = self._parse_time(since)
            if ts is not None:
                clauses.append("s.at >= ?")
                params.append(ts)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        limit = max(1, min(int(limit or 50), 500))
        with self._open() as con:
            rows = con.execute(
                f"SELECT s.*, p.name AS person_name FROM sightings s LEFT JOIN people p ON p.id = s.person_id"
                f"{where} ORDER BY s.at DESC, s.id DESC LIMIT ?", (*params, limit)).fetchall()
        return [self._sighting_row(row) for row in rows]

    def status(self) -> dict[str, Any]:
        with self._open() as con:
            people = con.execute("SELECT COUNT(*) FROM people").fetchone()[0]
            samples = con.execute("SELECT COUNT(*) FROM samples").fetchone()[0]
            sightings = con.execute("SELECT COUNT(*) FROM sightings").fetchone()[0]
            unknown = con.execute("SELECT COUNT(*) FROM sightings WHERE person_id IS NULL").fetchone()[0]
            last = con.execute("SELECT MAX(at) FROM sightings").fetchone()[0]
        return {"ok": True, "db": str(self.path), "threshold": float(self._setting("match_threshold")),
                "people": people, "samples": samples, "sightings": sightings,
                "unknown_sightings": unknown, "last_at": iso(last)}
