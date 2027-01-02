"""MAVLink vehicle store: simulated autopilot state, safety gates and optional pymavlink."""
from __future__ import annotations

import json
import math
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULTS = {"transport": "sim", "connection": "udp:127.0.0.1:14550", "vehicle": "copter",
            "autopilot": "ardupilot", "home_lat": 0.0, "home_lon": 0.0, "max_altitude_m": 120.0,
            "geofence_radius_m": 500.0, "battery_failsafe_pct": 20.0}
MODES = {
    "copter": {"GUIDED", "LOITER", "RTL", "AUTO", "LAND", "POSHOLD", "ALT_HOLD"},
    "rover": {"MANUAL", "HOLD", "AUTO", "GUIDED", "RTL", "STEERING"},
}
DIRECTIONS = ("forward", "back", "left", "right")


class MavlinkError(RuntimeError):
    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso(ts: int | float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


class MavlinkStore:
    def __init__(self, services: Any, *, clock=time.time) -> None:
        self._services = services
        self._clock = clock
        data_dir = getattr(services, "data_dir", None)
        if not data_dir:
            home = getattr(services, "profile_home", None) or (Path.home() / ".hermes")
            data_dir = Path(home) / "plugin-data" / "mavlink"
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "vehicles.db"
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

    def _float(self, key: str, default: float, low: float, high: float) -> float:
        try:
            return max(low, min(float(self._setting(key)), high))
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
                CREATE TABLE IF NOT EXISTS vehicle (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    vehicle_type TEXT NOT NULL,
                    autopilot TEXT NOT NULL,
                    armed INTEGER NOT NULL DEFAULT 0,
                    mode TEXT NOT NULL DEFAULT 'LOITER',
                    lat REAL NOT NULL DEFAULT 0,
                    lon REAL NOT NULL DEFAULT 0,
                    alt_m REAL NOT NULL DEFAULT 0,
                    heading_deg REAL NOT NULL DEFAULT 0,
                    battery_pct REAL NOT NULL DEFAULT 85,
                    home_lat REAL NOT NULL DEFAULT 0,
                    home_lon REAL NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS commands (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    at INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    args TEXT NOT NULL DEFAULT '{}',
                    result TEXT NOT NULL DEFAULT '{}',
                    ok INTEGER NOT NULL DEFAULT 1
                );
                """
            )
            if con.execute("SELECT 1 FROM vehicle WHERE id = 1").fetchone() is None:
                vehicle = str(self._setting("vehicle") or "copter").lower()
                if vehicle not in ("copter", "rover"):
                    vehicle = "copter"
                mode = "HOLD" if vehicle == "rover" else "LOITER"
                home_lat = self._float("home_lat", 0.0, -90, 90)
                home_lon = self._float("home_lon", 0.0, -180, 180)
                con.execute(
                    "INSERT INTO vehicle (id, vehicle_type, autopilot, mode, lat, lon, home_lat, home_lon, updated_at) "
                    "VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (vehicle, str(self._setting("autopilot") or "ardupilot").lower(), mode,
                     home_lat, home_lon, home_lat, home_lon, self.now()))

    def state(self) -> dict[str, Any]:
        with self._open() as con:
            row = con.execute("SELECT * FROM vehicle WHERE id = 1").fetchone()
            count = con.execute("SELECT COUNT(*) FROM commands").fetchone()[0]
        out = dict(row)
        out["armed"] = bool(out["armed"])
        out["updated_iso"] = iso(out["updated_at"])
        out["commands"] = int(count)
        return out

    def _update(self, **fields: Any) -> dict[str, Any]:
        fields["updated_at"] = self.now()
        columns = ", ".join(f"{key} = ?" for key in fields)
        with self._open() as con:
            con.execute(f"UPDATE vehicle SET {columns} WHERE id = 1", tuple(fields.values()))
        return self.state()

    def _log(self, name: str, args: dict[str, Any], result: dict[str, Any], ok: bool = True) -> None:
        with self._open() as con:
            con.execute("INSERT INTO commands (at, name, args, result, ok) VALUES (?, ?, ?, ?, ?)",
                        (self.now(), name, json.dumps(args, ensure_ascii=False),
                         json.dumps(result, ensure_ascii=False, default=str), 1 if ok else 0))

    def _safety(self, state: dict[str, Any]) -> None:
        transport = str(self._setting("transport") or "sim").lower()
        if transport not in ("sim", "pymavlink"):
            raise MavlinkError("transport must be sim or pymavlink", reason="bad_transport")
        if transport == "pymavlink":
            try:
                import pymavlink  # noqa: F401
            except ImportError as exc:
                raise MavlinkError("pymavlink package is not installed; use transport=sim or install pymavlink",
                                   reason="pymavlink_missing") from exc

    def _battery_ok(self, state: dict[str, Any], action: str) -> None:
        failsafe = self._float("battery_failsafe_pct", 20.0, 0.0, 100.0)
        if float(state["battery_pct"]) < failsafe:
            raise MavlinkError(f"battery {state['battery_pct']:.1f}% below failsafe {failsafe:.0f}% — {action} refused",
                               reason="battery_failsafe")

    def _check_geofence(self, lat: float, lon: float, state: dict[str, Any]) -> None:
        # Enforce whenever a radius cap is configured (>0), including when home
        # is (0,0): in sim semantics (0,0) is the home pad, and for a real
        # vehicle an unset/no-fix home correctly fails closed (targets read as
        # beyond-radius and are refused) rather than failing open. Only skip
        # when no cap is configured (absent or <=0). Presence is checked
        # against the live settings service because _read_settings merges the
        # 500 m default into the cached settings, hiding whether the operator
        # actually configured a cap.
        settings = getattr(self._services, "settings", None)
        if settings is None:
            radius = self._float("geofence_radius_m", 500.0, 1.0, 100000.0)
        else:
            missing = "__mavlink_geofence_radius_unset__"
            try:
                raw = settings.get("geofence_radius_m", missing)
            except Exception:
                raw = self._setting("geofence_radius_m")
            if raw is missing or raw == missing or raw is None:
                return
            try:
                configured = float(raw)
            except (TypeError, ValueError):
                radius = self._float("geofence_radius_m", 500.0, 1.0, 100000.0)
            else:
                if configured <= 0:
                    return
                radius = max(1.0, min(configured, 100000.0))
        distance = haversine_m(state["home_lat"], state["home_lon"], lat, lon)
        if distance > radius:
            raise MavlinkError(f"position is {distance:.0f} m from home, outside geofence {radius:.0f} m",
                               reason="geofence")

    # -- commands ----------------------------------------------------------

    def status(self) -> dict[str, Any]:
        state = self.state()
        return {"ok": True, "transport": str(self._setting("transport") or "sim"),
                "connection": str(self._setting("connection") or ""), "state": state,
                "limits": {"max_altitude_m": self._float("max_altitude_m", 120.0, 1.0, 5000.0),
                           "geofence_radius_m": self._float("geofence_radius_m", 500.0, 1.0, 100000.0),
                           "battery_failsafe_pct": self._float("battery_failsafe_pct", 20.0, 0.0, 100.0)},
                "db": str(self.path)}

    def arm(self, *, arm: bool = True, confirm: bool = False) -> dict[str, Any]:
        state = self.state()
        self._safety(state)
        if arm:
            if confirm is not True:
                raise MavlinkError("confirm=true is required to arm", reason="confirm_required")
            self._battery_ok(state, "arming")
            if str(self._setting("transport") or "sim").lower() == "pymavlink":
                self._real_long_command(state, 400, 1.0)
            self._log("arm", {"arm": True, "confirm": True}, {"armed": True})
            new = self._update(armed=1)
        else:
            if str(self._setting("transport") or "sim").lower() == "pymavlink":
                self._real_long_command(state, 400, 0.0)
            self._log("arm", {"arm": False}, {"armed": False})
            new = self._update(armed=0)
        return {"ok": True, "state": new}

    def set_mode(self, *, mode: str) -> dict[str, Any]:
        state = self.state()
        self._safety(state)
        vehicle = state["vehicle_type"]
        wanted = str(mode or "").strip().upper()
        if wanted not in MODES[vehicle]:
            raise MavlinkError(f"mode must be one of {sorted(MODES[vehicle])} for {vehicle}", reason="bad_mode")
        state = self._update(mode=wanted)
        if str(self._setting("transport") or "sim").lower() == "pymavlink":
            self._real_set_mode(state, wanted)
        self._log("set_mode", {"mode": wanted}, {"mode": wanted})
        return {"ok": True, "state": state}

    def takeoff(self, *, altitude_m: float, confirm: bool = False) -> dict[str, Any]:
        state = self.state()
        self._safety(state)
        if state["vehicle_type"] != "copter":
            raise MavlinkError("takeoff is only available for copter vehicles; use drive for rovers",
                               reason="wrong_vehicle")
        if confirm is not True:
            raise MavlinkError("confirm=true is required for takeoff", reason="confirm_required")
        if not state["armed"]:
            raise MavlinkError("vehicle is not armed", reason="not_armed")
        max_alt = self._float("max_altitude_m", 120.0, 1.0, 5000.0)
        try:
            alt = float(altitude_m)
        except (TypeError, ValueError) as exc:
            raise MavlinkError("altitude_m must be a number", reason="bad_altitude") from exc
        if not 0 < alt <= max_alt:
            raise MavlinkError(f"altitude must be > 0 and <= {max_alt:.0f} m", reason="bad_altitude")
        self._battery_ok(state, "takeoff")
        if str(self._setting("transport") or "sim").lower() == "pymavlink":
            self._real_long_command(state, 22, alt)
        new = self._update(alt_m=alt, battery_pct=max(0.0, float(state["battery_pct"]) - 1.0))
        self._log("takeoff", {"altitude_m": alt}, {"alt_m": alt})
        return {"ok": True, "state": new}

    def goto(self, *, lat: float, lon: float, alt_m: float = 0.0, confirm: bool = False) -> dict[str, Any]:
        state = self.state()
        self._safety(state)
        try:
            lat, lon, alt = float(lat), float(lon), float(alt_m)
        except (TypeError, ValueError) as exc:
            raise MavlinkError("lat, lon and alt_m must be numbers", reason="bad_position") from exc
        if not -90 <= lat <= 90 or not -180 <= lon <= 180:
            raise MavlinkError("lat must be -90..90 and lon -180..180", reason="bad_position")
        if state["vehicle_type"] == "rover" and alt > 0:
            raise MavlinkError("rover goto alt_m must be 0", reason="bad_position")
        max_alt = self._float("max_altitude_m", 120.0, 1.0, 5000.0)
        if alt < 0 or alt > max_alt:
            raise MavlinkError(f"alt_m must be 0..{max_alt:.0f}", reason="bad_altitude")
        if not state["armed"]:
            raise MavlinkError("vehicle is not armed", reason="not_armed")
        if state["mode"] != "GUIDED":
            raise MavlinkError("set mode GUIDED before goto", reason="not_guided")
        self._check_geofence(lat, lon, state)
        self._battery_ok(state, "goto")
        if str(self._setting("transport") or "sim").lower() == "pymavlink":
            self._real_goto(state, lat, lon, alt)
        new = self._update(lat=lat, lon=lon, alt_m=alt, battery_pct=max(0.0, float(state["battery_pct"]) - 1.0))
        self._log("goto", {"lat": lat, "lon": lon, "alt_m": alt}, {"lat": lat, "lon": lon, "alt_m": alt})
        return {"ok": True, "state": new}

    def drive(self, *, direction: str, speed: float, duration_s: float) -> dict[str, Any]:
        state = self.state()
        self._safety(state)
        if state["vehicle_type"] != "rover":
            raise MavlinkError("drive is only for rover vehicles", reason="wrong_vehicle")
        if not state["armed"]:
            raise MavlinkError("vehicle is not armed", reason="not_armed")
        if state["mode"] not in ("MANUAL", "STEERING", "GUIDED"):
            raise MavlinkError("drive needs mode MANUAL, STEERING or GUIDED", reason="bad_mode")
        course = str(direction or "").lower()
        if course not in DIRECTIONS:
            raise MavlinkError("direction must be forward, back, left or right", reason="bad_direction")
        try:
            speed = float(speed)
            duration = float(duration_s)
        except (TypeError, ValueError) as exc:
            raise MavlinkError("speed and duration_s must be numbers", reason="bad_drive") from exc
        if not 0 < speed <= 1 or not 0 < duration <= 60:
            raise MavlinkError("speed must be 0-1 and duration_s 0.1-60", reason="bad_drive")
        self._battery_ok(state, "drive")
        distance = speed * 5.0 * duration
        heading = float(state["heading_deg"])
        bearing = {"forward": heading, "back": heading + 180, "left": heading - 90, "right": heading + 90}[course]
        rad = math.radians(bearing)
        lat = state["lat"] + (distance / 111320.0) * math.cos(rad)
        lon = state["lon"] + (distance / (111320.0 * max(0.1, math.cos(math.radians(state["lat"]))))) * math.sin(rad)
        self._check_geofence(lat, lon, state)
        new_heading = (heading + {"left": -90, "right": 90}.get(course, 0)) % 360
        self._battery_ok(state, "drive")
        new = self._update(lat=lat, lon=lon, heading_deg=new_heading,
                           battery_pct=max(0.0, float(state["battery_pct"]) - speed * duration * 0.1))
        self._log("drive", {"direction": course, "speed": speed, "duration_s": duration},
                  {"lat": lat, "lon": lon, "distance_m": round(distance, 2)})
        return {"ok": True, "distance_m": round(distance, 2), "state": new}

    def rtl(self) -> dict[str, Any]:
        state = self.state()
        self._safety(state)
        if state["vehicle_type"] == "copter" and not state["armed"]:
            raise MavlinkError("vehicle is not armed", reason="not_armed")
        if str(self._setting("transport") or "sim").lower() == "pymavlink":
            self._real_long_command(state, 20, 0)
        new = self._update(mode="RTL", lat=state["home_lat"], lon=state["home_lon"], alt_m=0.0,
                           armed=0 if state["vehicle_type"] == "rover" else state["armed"])
        self._log("rtl", {}, {"mode": "RTL", "lat": new["lat"], "lon": new["lon"]})
        return {"ok": True, "state": new}

    def land(self, *, confirm: bool = False) -> dict[str, Any]:
        state = self.state()
        self._safety(state)
        if state["vehicle_type"] != "copter":
            raise MavlinkError("land is only for copter vehicles", reason="wrong_vehicle")
        if not state["armed"]:
            raise MavlinkError("vehicle is not armed", reason="not_armed")
        if confirm is not True:
            raise MavlinkError("confirm=true is required to land", reason="confirm_required")
        if str(self._setting("transport") or "sim").lower() == "pymavlink":
            self._real_long_command(state, 21, 0)
        new = self._update(mode="LAND", alt_m=0.0, armed=0)
        self._log("land", {"confirm": True}, {"mode": "LAND", "alt_m": 0})
        return {"ok": True, "state": new}

    def commands(self, *, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 50), 500))
        with self._open() as con:
            rows = con.execute("SELECT * FROM commands ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["args"] = json.loads(item.get("args") or "{}")
            item["result"] = json.loads(item.get("result") or "{}")
            item["ok"] = bool(item["ok"])
            item["at_iso"] = iso(item["at"])
            out.append(item)
        return out

    # -- optional pymavlink adapter ---------------------------------------

    def _real_connection(self):
        try:
            from pymavlink import mavutil
        except ImportError as exc:
            raise MavlinkError("pymavlink package is not installed", reason="pymavlink_missing") from exc
        conn = mavutil.mavlink_connection(str(self._setting("connection") or "udp:127.0.0.1:14550"),
                                          source_system=255, source_component=190)
        if conn.wait_heartbeat(timeout=5) is None:
            raise MavlinkError("no MAVLink heartbeat received within 5 s", reason="no_heartbeat")
        return conn

    def _real_long_command(self, state: dict[str, Any], command: int, param1: float) -> None:
        conn = self._real_connection()
        conn.mav.command_long_send(conn.target_system or 1, conn.target_component or 1, command, 0,
                                   param1, 0, 0, 0, 0, 0, 0)

    def _real_set_mode(self, state: dict[str, Any], mode: str) -> None:
        if state.get("autopilot") != "ardupilot":
            raise MavlinkError("real PX4 mode changes are not implemented here; use the autopilot's own mode id",
                               reason="px4_mode_unsupported")
        conn = self._real_connection()
        try:
            conn.set_mode_apm(mode)
        except TypeError:
            conn.set_mode_apm(mode, 0, 0)

    def _real_goto(self, state: dict[str, Any], lat: float, lon: float, alt: float) -> None:
        conn = self._real_connection()
        mavutil = __import__("pymavlink.mavutil", fromlist=["mavutil"])
        conn.mav.set_position_target_global_int_send(
            0, conn.target_system or 1, conn.target_component or 1,
            mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT,
            0b0000111111111000, int(lat * 1e7), int(lon * 1e7), float(alt),
            0, 0, 0, 0, 0, 0, 0, 0)
