"""Sentinel core store: events, zones, rules, incidents and notifications in local SQLite.

Sentinel is deliberately source-agnostic. Any app (vision, plate readers, trackers, radios,
sensors, webhooks) or a human can record an event; matching rules raise incidents and queue
notifications for a transport to deliver. Nothing here performs network access or background
work, and pruning never removes an event linked to an incident.
"""
from __future__ import annotations

import fnmatch
import json
import math
import re
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SEVERITIES = ("debug", "info", "notice", "warning", "critical")
SEVERITY_RANK = {name: rank for rank, name in enumerate(SEVERITIES)}
INCIDENT_STATUSES = ("open", "acknowledged", "resolved")
NOTIFICATION_STATUSES = ("queued", "acked", "cancelled")
_RULE_MATCH_KEYS = {"sources", "source", "kinds", "kind", "zones", "zone", "severities",
                    "severity", "min_severity", "text_any", "details"}
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")


class SentinelError(RuntimeError):
    """An expected failure reported to the model or CLI."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso(ts: int | float) -> str:
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_when(value: Any, *, field: str = "time") -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise SentinelError(f"{field} must be ISO-8601 or epoch seconds", reason="bad_time")
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    try:
        if text.replace(".", "", 1).lstrip("-").isdigit():
            return int(float(text))
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SentinelError(f"cannot parse {field} {value!r}: use ISO-8601 or epoch seconds",
                            reason="bad_time") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp())


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    if not slug:
        raise SentinelError("name needs at least one letter or digit", reason="bad_name")
    return slug[:64]


def _listify(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(item) for item in value]


def _safe_format(template: Any, values: dict[str, Any]) -> str:
    class _Safe(dict):
        def __missing__(self, key):  # noqa: D105
            return ""

    try:
        return str(template or "").format_map(_Safe(values))
    except (ValueError, IndexError):
        return str(template or "")


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


def point_in_polygon(lat: float, lon: float, points: list[list[float]]) -> bool:
    inside = False
    count = len(points)
    for index in range(count):
        y1, x1 = points[index][0], points[index][1]
        y2, x2 = points[(index + 1) % count][0], points[(index + 1) % count][1]
        # Points exactly on an edge or vertex count as inside; plain ray casting
        # classifies those inconsistently (half the boundary fell outside).
        cross = (x2 - x1) * (lat - y1) - (y2 - y1) * (lon - x1)
        if (abs(cross) <= 1e-9 and min(x1, x2) - 1e-9 <= lon <= max(x1, x2) + 1e-9
                and min(y1, y2) - 1e-9 <= lat <= max(y1, y2) + 1e-9):
            return True
        if (y1 > lat) != (y2 > lat):
            crossing = (x2 - x1) * (lat - y1) / (y2 - y1) + x1
            if lon < crossing:
                inside = not inside
    return inside


class SentinelStore:
    """SQLite-backed event/zone/rule/incident store for one Eva profile."""

    def __init__(self, services: Any, *, clock=time.time) -> None:
        data_dir = getattr(services, "data_dir", None)
        if not data_dir:
            home = getattr(services, "profile_home", None) or (Path.home() / ".hermes")
            data_dir = Path(home) / "plugin-data" / "sentinel"
        self.path = Path(data_dir) / "sentinel.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._services = services
        self._clock = clock
        self._init()

    # -- plumbing ----------------------------------------------------------

    def _setting(self, key: str, default: Any) -> Any:
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return default
        try:
            value = settings.get(key, default)
        except Exception:
            return default
        return default if value is None else value

    def _int_setting(self, key: str, default: int, *, low: int = 0, high: int = 100000) -> int:
        try:
            value = int(self._setting(key, default))
        except (TypeError, ValueError):
            return default
        return max(low, min(value, high))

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
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    at INTEGER NOT NULL,
                    received_at INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    severity TEXT NOT NULL DEFAULT 'info',
                    zone TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL,
                    details TEXT NOT NULL DEFAULT '{}',
                    dedupe_key TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS events_at ON events(at);
                CREATE INDEX IF NOT EXISTS events_kind ON events(kind);
                CREATE INDEX IF NOT EXISTS events_source ON events(source);
                CREATE TABLE IF NOT EXISTS zones (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL,
                    shape TEXT NOT NULL DEFAULT '{}',
                    tags TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rules (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    match TEXT NOT NULL,
                    actions TEXT NOT NULL,
                    cooldown_seconds INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    last_fired_at INTEGER
                );
                CREATE TABLE IF NOT EXISTS incidents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    severity TEXT NOT NULL DEFAULT 'warning',
                    rule_id TEXT NOT NULL DEFAULT '',
                    tags TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    opened_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    closed_at INTEGER
                );
                CREATE TABLE IF NOT EXISTS incident_events (
                    incident_id INTEGER NOT NULL,
                    event_id INTEGER NOT NULL,
                    PRIMARY KEY (incident_id, event_id)
                );
                CREATE TABLE IF NOT EXISTS notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    at INTEGER NOT NULL,
                    channel TEXT NOT NULL DEFAULT 'inbox',
                    recipient TEXT NOT NULL DEFAULT '',
                    subject TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'queued',
                    rule_id TEXT NOT NULL DEFAULT '',
                    event_id INTEGER,
                    incident_id INTEGER
                );
                CREATE INDEX IF NOT EXISTS notifications_status ON notifications(status);
                """
            )

    # -- zones -------------------------------------------------------------

    def zone_add(self, *, name: str, kind: str = "tag", description: str = "",
                 lat: float | None = None, lon: float | None = None,
                 radius_m: float | None = None, points: list[list[float]] | None = None,
                 tags: str = "", zone_id: str | None = None) -> dict[str, Any]:
        if not name or not str(name).strip():
            raise SentinelError("zone name is required", reason="bad_zone")
        ident = (zone_id or _slugify(name)).lower()
        if not _SLUG.match(ident):
            raise SentinelError("zone id must be lowercase letters, digits, dots, dashes or underscores",
                                reason="bad_zone")
        if kind not in ("circle", "polygon", "tag"):
            raise SentinelError("zone kind must be circle, polygon or tag", reason="bad_zone")
        shape: dict[str, Any] = {}
        if kind == "circle":
            if lat is None or lon is None or radius_m is None:
                raise SentinelError("circle zone needs lat, lon and radius_m", reason="bad_zone")
            if not -90 <= float(lat) <= 90 or not -180 <= float(lon) <= 180:
                raise SentinelError("lat/lon out of range", reason="bad_zone")
            if not 0 < float(radius_m) <= 1000000:
                raise SentinelError("radius_m out of range", reason="bad_zone")
            shape = {"lat": float(lat), "lon": float(lon), "radius_m": float(radius_m)}
        elif kind == "polygon":
            if not points or len(points) < 3:
                raise SentinelError("polygon zone needs at least 3 [lat, lon] points", reason="bad_zone")
            clean: list[list[float]] = []
            for point in points:
                if not isinstance(point, (list, tuple)) or len(point) != 2:
                    raise SentinelError("polygon points must be [lat, lon] pairs", reason="bad_zone")
                plat, plon = float(point[0]), float(point[1])
                if not -90 <= plat <= 90 or not -180 <= plon <= 180:
                    raise SentinelError("lat/lon out of range", reason="bad_zone")
                clean.append([plat, plon])
            shape = {"points": clean}
        with self._open() as con:
            if con.execute("SELECT 1 FROM zones WHERE id = ?", (ident,)).fetchone():
                raise SentinelError(f"zone {ident!r} already exists", reason="zone_exists")
            con.execute(
                "INSERT INTO zones (id, name, description, kind, shape, tags, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (ident, str(name).strip(), str(description or ""), kind, json.dumps(shape),
                 str(tags or ""), self.now()))
        return self.zone_get(ident)

    def _zone_row(self, row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["shape"] = json.loads(out.get("shape") or "{}")
        return out

    def zone_get(self, zone_id: str) -> dict[str, Any]:
        with self._open() as con:
            row = con.execute("SELECT * FROM zones WHERE id = ?", (zone_id,)).fetchone()
        if row is None:
            raise SentinelError(f"no such zone {zone_id!r}", reason="not_found")
        return self._zone_row(row)

    def zone_list(self) -> list[dict[str, Any]]:
        with self._open() as con:
            rows = con.execute("SELECT * FROM zones ORDER BY id").fetchall()
        return [self._zone_row(row) for row in rows]

    def zone_remove(self, zone_id: str) -> dict[str, Any]:
        with self._open() as con:
            cursor = con.execute("DELETE FROM zones WHERE id = ?", (zone_id,))
        if not cursor.rowcount:
            raise SentinelError(f"no such zone {zone_id!r}", reason="not_found")
        return {"ok": True, "removed": zone_id}

    def zones_at(self, lat: float, lon: float) -> list[dict[str, Any]]:
        matches = []
        for zone in self.zone_list():
            shape = zone.get("shape") or {}
            hit = False
            distance = None
            if zone["kind"] == "circle":
                raw_distance = haversine_m(float(lat), float(lon), shape["lat"], shape["lon"])
                distance = round(raw_distance, 1)
                # Compare unrounded: rounding first pulled points just outside the radius in.
                hit = raw_distance <= float(shape["radius_m"])
            elif zone["kind"] == "polygon":
                hit = point_in_polygon(float(lat), float(lon), shape["points"])
            if hit:
                item = {"id": zone["id"], "name": zone["name"], "kind": zone["kind"]}
                if distance is not None:
                    item["distance_m"] = distance
                matches.append(item)
        return matches

    # -- rules -------------------------------------------------------------

    def rule_add(self, *, name: str, match: dict[str, Any], actions: dict[str, Any],
                 cooldown_seconds: int = 0, enabled: bool = True,
                 rule_id: str | None = None) -> dict[str, Any]:
        if not name or not str(name).strip():
            raise SentinelError("rule name is required", reason="bad_rule")
        if not isinstance(match, dict) or not match:
            raise SentinelError("rule match must be a non-empty object", reason="bad_rule")
        unknown = set(match) - _RULE_MATCH_KEYS
        if unknown:
            raise SentinelError(f"unknown match keys: {', '.join(sorted(unknown))}", reason="bad_rule")
        for key in ("sources", "kinds", "zones", "severities", "text_any"):
            if key in match and not isinstance(match[key], (str, list)):
                raise SentinelError(f"match.{key} must be a string or list", reason="bad_rule")
        if "min_severity" in match and match["min_severity"] not in SEVERITIES:
            raise SentinelError("match.min_severity must be one of " + ", ".join(SEVERITIES),
                                reason="bad_rule")
        if not isinstance(actions, dict) or not actions:
            raise SentinelError("rule actions must be a non-empty object", reason="bad_rule")
        if "incident" not in actions and "notify" not in actions:
            raise SentinelError("rule actions need incident and/or notify", reason="bad_rule")
        if "incident" in actions and not isinstance(actions["incident"], (dict, bool)):
            raise SentinelError("actions.incident must be an object or true", reason="bad_rule")
        notify = actions.get("notify")
        if notify is not None and not isinstance(notify, list):
            raise SentinelError("actions.notify must be a list", reason="bad_rule")
        cooldown = max(0, min(int(cooldown_seconds or 0), 86400))
        ident = (rule_id or _slugify(name)).lower()
        if not _SLUG.match(ident):
            raise SentinelError("rule id must be lowercase letters, digits, dots, dashes or underscores",
                                reason="bad_rule")
        with self._open() as con:
            if con.execute("SELECT 1 FROM rules WHERE id = ?", (ident,)).fetchone():
                raise SentinelError(f"rule {ident!r} already exists", reason="rule_exists")
            con.execute(
                "INSERT INTO rules (id, name, enabled, match, actions, cooldown_seconds, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (ident, str(name).strip(), 1 if enabled else 0, json.dumps(match), json.dumps(actions),
                 cooldown, self.now()))
        return self.rule_get(ident)

    def _rule_row(self, row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["enabled"] = bool(out["enabled"])
        out["match"] = json.loads(out.get("match") or "{}")
        out["actions"] = json.loads(out.get("actions") or "{}")
        return out

    def rule_get(self, rule_id: str) -> dict[str, Any]:
        with self._open() as con:
            row = con.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
        if row is None:
            raise SentinelError(f"no such rule {rule_id!r}", reason="not_found")
        return self._rule_row(row)

    def rule_list(self) -> list[dict[str, Any]]:
        with self._open() as con:
            rows = con.execute("SELECT * FROM rules ORDER BY id").fetchall()
        return [self._rule_row(row) for row in rows]

    def rule_remove(self, rule_id: str) -> dict[str, Any]:
        with self._open() as con:
            cursor = con.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
        if not cursor.rowcount:
            raise SentinelError(f"no such rule {rule_id!r}", reason="not_found")
        return {"ok": True, "removed": rule_id}

    def rule_enable(self, rule_id: str, enabled: bool) -> dict[str, Any]:
        with self._open() as con:
            cursor = con.execute("UPDATE rules SET enabled = ? WHERE id = ?", (1 if enabled else 0, rule_id))
        if not cursor.rowcount:
            raise SentinelError(f"no such rule {rule_id!r}", reason="not_found")
        return self.rule_get(rule_id)

    def _rule_matches(self, match: dict[str, Any], event: dict[str, Any]) -> bool:
        for key in ("sources", "source"):
            if key in match:
                patterns = _listify(match[key])
                if patterns and not any(fnmatch.fnmatchcase(event["source"], pat) for pat in patterns):
                    return False
        for key in ("kinds", "kind"):
            if key in match:
                patterns = _listify(match[key])
                if patterns and not any(fnmatch.fnmatchcase(event["kind"], pat) for pat in patterns):
                    return False
        for key in ("zones", "zone"):
            if key in match:
                patterns = _listify(match[key])
                if patterns and not any(fnmatch.fnmatchcase(str(event.get("zone", "")), pat) for pat in patterns):
                    return False
        if "severities" in match or "severity" in match:
            allowed = _listify(match.get("severities", match.get("severity")))
            if allowed and event["severity"] not in allowed:
                return False
        if "min_severity" in match:
            if SEVERITY_RANK[event["severity"]] < SEVERITY_RANK[match["min_severity"]]:
                return False
        if "text_any" in match:
            haystack = (event["summary"] + " " + json.dumps(event.get("details") or {})).lower()
            if not any(str(needle).lower() in haystack for needle in _listify(match["text_any"])):
                return False
        if "details" in match:
            expected = match["details"]
            actual = event.get("details") or {}
            if isinstance(expected, dict) and any(actual.get(k) != v for k, v in expected.items()):
                return False
        return True

    def _fire_rule(self, con: sqlite3.Connection, rule: dict[str, Any], event: dict[str, Any],
                   now: int) -> tuple[list[int], list[int]]:
        actions = rule["actions"]
        values: dict[str, Any] = {
            "id": event["id"], "source": event["source"], "kind": event["kind"],
            "severity": event["severity"], "zone": event.get("zone", ""),
            "summary": event["summary"], "at": iso(event["at"]),
        }
        for key, value in (event.get("details") or {}).items():
            if isinstance(key, str) and key not in values:
                values[key] = value
        incident_ids: list[int] = []
        notification_ids: list[int] = []
        incident = actions.get("incident")
        if incident:
            spec = incident if isinstance(incident, dict) else {}
            title = _safe_format(spec.get("title") or rule["name"], values)
            severity = spec.get("severity") if spec.get("severity") in SEVERITY_RANK else "warning"
            tags = spec.get("tags") or []
            tags_text = " ".join(_listify(tags))
            notes = _safe_format(spec.get("notes") or "", values)
            cursor = con.execute(
                "INSERT INTO incidents (title, severity, rule_id, tags, notes, opened_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (title or rule["name"], severity, rule["id"], tags_text, notes, now, now))
            incident_id = int(cursor.lastrowid)
            con.execute("INSERT OR IGNORE INTO incident_events (incident_id, event_id) VALUES (?, ?)",
                        (incident_id, event["id"]))
            incident_ids.append(incident_id)
        for item in (actions.get("notify") or []):
            spec = item if isinstance(item, dict) else {"channel": item}
            channel = str(spec.get("channel") or "inbox")
            recipient = _safe_format(spec.get("to") or spec.get("recipient") or "", values)
            subject = _safe_format(spec.get("subject") or f"Sentinel {rule['name']}", values)
            body = _safe_format(spec.get("body") or spec.get("message") or
                                "{severity} {kind} from {source} in {zone}: {summary}", values)
            cursor = con.execute(
                "INSERT INTO notifications (at, channel, recipient, subject, body, rule_id, event_id, incident_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (now, channel, recipient, subject, body, rule["id"], event["id"],
                 incident_ids[-1] if incident_ids else None))
            notification_ids.append(int(cursor.lastrowid))
        con.execute("UPDATE rules SET last_fired_at = ? WHERE id = ?", (now, rule["id"]))
        return incident_ids, notification_ids

    # -- events ------------------------------------------------------------

    def _event_row(self, row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["details"] = json.loads(out.get("details") or "{}")
        out["at_iso"] = iso(out["at"])
        return out

    def event_get(self, event_id: int) -> dict[str, Any]:
        with self._open() as con:
            row = con.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        if row is None:
            raise SentinelError(f"no such event {event_id}", reason="not_found")
        return self._event_row(row)

    def emit(self, *, source: str, kind: str, summary: str, severity: str = "info",
             zone: str | None = None, details: dict[str, Any] | None = None,
             at: Any = None, dedupe_key: str | None = None) -> dict[str, Any]:
        source = str(source or "").strip()
        kind = str(kind or "").strip()
        summary = str(summary or "").strip()
        if not source or not kind:
            raise SentinelError("event needs a source and a kind", reason="bad_event")
        if not summary:
            raise SentinelError("event needs a summary", reason="bad_event")
        if len(source) > 100 or len(kind) > 100 or len(summary) > 1000:
            raise SentinelError("source/kind (100 chars) or summary (1000 chars) too long", reason="bad_event")
        if severity not in SEVERITIES:
            raise SentinelError("severity must be one of " + ", ".join(SEVERITIES), reason="bad_event")
        if details is not None and not isinstance(details, dict):
            raise SentinelError("details must be an object", reason="bad_event")
        try:
            details_json = json.dumps(details or {}, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError) as exc:
            raise SentinelError("details must be JSON-serialisable", reason="bad_event") from exc
        window = self._int_setting("dedupe_window_seconds", 60, high=3600)
        now = self.now()
        event_at = parse_when(at) or now
        zone_name = str(zone or "")
        dedupe = str(dedupe_key or "")
        with self._open() as con:
            if dedupe and window:
                # The window measures time since the first event was *received* (received_at),
                # not its event time: a backdated repeat arriving now is still a repeat.
                # window=0 disables dedupe, as in sentinel-bridge.
                existing = con.execute(
                    "SELECT id FROM events WHERE source = ? AND kind = ? AND dedupe_key = ? AND received_at >= ? "
                    "ORDER BY id DESC LIMIT 1", (source, kind, dedupe, now - window)).fetchone()
                if existing is not None:
                    event = self._event_row(con.execute("SELECT * FROM events WHERE id = ?",
                                                       (existing["id"],)).fetchone())
                    return {"ok": True, "id": event["id"], "deduplicated": True, "event": event,
                            "rules_fired": [], "incident_ids": [], "notification_ids": []}
            cursor = con.execute(
                "INSERT INTO events (at, received_at, source, kind, severity, zone, summary, details, dedupe_key) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (event_at, now, source, kind, severity, zone_name, summary, details_json, dedupe))
            event_id = int(cursor.lastrowid)
            event = self.event_get(event_id) if False else None  # built below from the row
            row = con.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
            event = self._event_row(row)
            fired: list[str] = []
            incident_ids: list[int] = []
            notification_ids: list[int] = []
            for rule_row in con.execute("SELECT * FROM rules WHERE enabled = 1 ORDER BY id").fetchall():
                rule = self._rule_row(rule_row)
                if not self._rule_matches(rule["match"], event):
                    continue
                cooldown = int(rule.get("cooldown_seconds") or 0)
                last = rule.get("last_fired_at")
                if cooldown and last is not None and now - int(last) < cooldown:
                    continue
                inc, notif = self._fire_rule(con, rule, event, now)
                fired.append(rule["id"])
                incident_ids.extend(inc)
                notification_ids.extend(notif)
        return {"ok": True, "id": event_id, "deduplicated": False, "event": event,
                "rules_fired": fired, "incident_ids": incident_ids, "notification_ids": notification_ids}

    def events(self, *, since: Any = None, until: Any = None, source: str | None = None,
               kind: str | None = None, zone: str | None = None, severity: str | None = None,
               min_severity: str | None = None, text: str | None = None, limit: int | None = None,
               order: str = "newest") -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        since_ts, until_ts = parse_when(since, field="since"), parse_when(until, field="until")
        if since_ts is not None:
            clauses.append("at >= ?")
            params.append(since_ts)
        if until_ts is not None:
            clauses.append("at <= ?")
            params.append(until_ts)
        if source:
            if "*" in source:
                clauses.append("source LIKE ?")
                params.append(source.replace("*", "%"))
            else:
                clauses.append("source = ?")
                params.append(source)
        for field, value in (("zone", zone), ("severity", severity)):
            if value:
                clauses.append(f"{field} = ?")
                params.append(value)
        if kind:
            if "*" in kind:
                clauses.append("kind LIKE ?")
                params.append(kind.replace("*", "%"))
            else:
                clauses.append("kind = ?")
                params.append(kind)
        if min_severity:
            if min_severity not in SEVERITY_RANK:
                raise SentinelError("min_severity must be one of " + ", ".join(SEVERITIES),
                                    reason="bad_query")
            allowed = [name for name in SEVERITIES if SEVERITY_RANK[name] >= SEVERITY_RANK[min_severity]]
            clauses.append("severity IN (" + ",".join("?" for _ in allowed) + ")")
            params.extend(allowed)
        if text:
            clauses.append("(summary LIKE ? OR details LIKE ?)")
            needle = f"%{text}%"
            params.extend([needle, needle])
        limit = limit if limit is not None else self._int_setting("default_limit", 50, low=1, high=500)
        limit = max(1, min(int(limit), 500))
        direction = "ASC" if order == "oldest" else "DESC"
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._open() as con:
            rows = con.execute(
                f"SELECT * FROM events{where} ORDER BY at {direction}, id {direction} LIMIT ?",
                (*params, limit)).fetchall()
        return [self._event_row(row) for row in rows]

    # -- incidents ---------------------------------------------------------

    def _incident_row(self, row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["opened_iso"] = iso(out["opened_at"])
        out["closed_iso"] = iso(out["closed_at"]) if out.get("closed_at") else None
        return out

    def incident_list(self, *, status: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        limit = limit if limit is not None else self._int_setting("default_limit", 50, low=1, high=500)
        limit = max(1, min(int(limit), 500))
        with self._open() as con:
            if status:
                if status not in INCIDENT_STATUSES:
                    raise SentinelError("status must be open, acknowledged or resolved", reason="bad_query")
                rows = con.execute("SELECT * FROM incidents WHERE status = ? ORDER BY id DESC LIMIT ?",
                                   (status, limit)).fetchall()
            else:
                rows = con.execute("SELECT * FROM incidents ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._incident_row(row) for row in rows]

    def incident_get(self, incident_id: int) -> dict[str, Any]:
        with self._open() as con:
            row = con.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
            if row is None:
                raise SentinelError(f"no such incident {incident_id}", reason="not_found")
            events = con.execute(
                "SELECT e.* FROM incident_events ie JOIN events e ON e.id = ie.event_id "
                "WHERE ie.incident_id = ? ORDER BY e.at, e.id", (incident_id,)).fetchall()
        out = self._incident_row(row)
        out["events"] = [self._event_row(item) for item in events]
        return out

    def incident_open(self, *, title: str, severity: str = "warning", tags: str = "",
                      notes: str = "") -> dict[str, Any]:
        if not str(title or "").strip():
            raise SentinelError("incident title is required", reason="bad_incident")
        if severity not in SEVERITY_RANK:
            severity = "warning"
        now = self.now()
        with self._open() as con:
            cursor = con.execute(
                "INSERT INTO incidents (title, severity, rule_id, tags, notes, opened_at, updated_at) "
                "VALUES (?, ?, '', ?, ?, ?, ?)",
                (str(title).strip(), severity, str(tags or ""), str(notes or ""), now, now))
            incident_id = int(cursor.lastrowid)
        return self.incident_get(incident_id)

    def incident_update(self, incident_id: int, *, status: str | None = None,
                        note: str | None = None, tags: str | None = None) -> dict[str, Any]:
        with self._open() as con:
            row = con.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
            if row is None:
                raise SentinelError(f"no such incident {incident_id}", reason="not_found")
            current_status = row["status"]
            if status:
                if status not in INCIDENT_STATUSES:
                    raise SentinelError("status must be open, acknowledged or resolved", reason="bad_incident")
                current_status = status
            notes = row["notes"]
            if note:
                stamp = iso(self.now())
                notes = (notes + ("\n" if notes else "") + f"[{stamp}] {note}").strip()
            new_tags = row["tags"] if tags is None else str(tags)
            closed_at = row["closed_at"]
            if current_status == "resolved" and closed_at is None:
                closed_at = self.now()
            if current_status != "resolved":
                closed_at = None
            con.execute(
                "UPDATE incidents SET status = ?, notes = ?, tags = ?, updated_at = ?, closed_at = ? "
                "WHERE id = ?",
                (current_status, notes, new_tags, self.now(), closed_at, incident_id))
        return self.incident_get(incident_id)

    # -- notifications -----------------------------------------------------

    def _notification_row(self, row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["at_iso"] = iso(out["at"])
        return out

    def notification_list(self, *, status: str | None = None, channel: str | None = None,
                          limit: int = 100) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if channel:
            clauses.append("channel = ?")
            params.append(channel)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        limit = max(1, min(int(limit), 500))
        with self._open() as con:
            rows = con.execute(f"SELECT * FROM notifications{where} ORDER BY id DESC LIMIT ?",
                               (*params, limit)).fetchall()
        return [self._notification_row(row) for row in rows]

    def notification_ack(self, notification_id: int | None = None, *,
                         status: str = "acked") -> dict[str, Any]:
        if status not in NOTIFICATION_STATUSES:
            raise SentinelError("status must be queued, acked or cancelled", reason="bad_notification")
        with self._open() as con:
            if notification_id is None:
                cursor = con.execute("UPDATE notifications SET status = ? WHERE status = 'queued'", (status,))
            else:
                cursor = con.execute("UPDATE notifications SET status = ? WHERE id = ?",
                                     (status, int(notification_id)))
        return {"ok": True, "updated": int(cursor.rowcount), "status": status}

    # -- status / retention ------------------------------------------------

    def status(self) -> dict[str, Any]:
        now = self.now()
        with self._open() as con:
            events_total = con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            events_24h = con.execute("SELECT COUNT(*) FROM events WHERE received_at >= ?",
                                     (now - 86400,)).fetchone()[0]
            open_incidents = con.execute(
                "SELECT COUNT(*) FROM incidents WHERE status IN ('open', 'acknowledged')").fetchone()[0]
            queued = con.execute("SELECT COUNT(*) FROM notifications WHERE status = 'queued'").fetchone()[0]
            zones = con.execute("SELECT COUNT(*) FROM zones").fetchone()[0]
            rules = con.execute("SELECT COUNT(*) FROM rules").fetchone()[0]
            rules_on = con.execute("SELECT COUNT(*) FROM rules WHERE enabled = 1").fetchone()[0]
            last_event = con.execute("SELECT MAX(at) FROM events").fetchone()[0]
        return {"ok": True, "db": str(self.path), "events": events_total, "events_24h": events_24h,
                "open_incidents": open_incidents, "queued_notifications": queued,
                "zones": zones, "rules": rules, "enabled_rules": rules_on,
                "last_event_at": last_event, "last_event_iso": iso(last_event) if last_event else None,
                "retention_days": self._int_setting("retention_days", 30, low=1, high=3650)}

    def prune(self) -> dict[str, Any]:
        days = self._int_setting("retention_days", 30, low=1, high=3650)
        cutoff = self.now() - days * 86400
        with self._open() as con:
            events_cursor = con.execute(
                "DELETE FROM events WHERE at < ? AND id NOT IN "
                "(SELECT event_id FROM incident_events)", (cutoff,))
            notif_cursor = con.execute(
                "DELETE FROM notifications WHERE status != 'queued' AND at < ?", (cutoff,))
        return {"ok": True, "retention_days": days, "cutoff": cutoff,
                "events_removed": int(events_cursor.rowcount),
                "notifications_removed": int(notif_cursor.rowcount)}
