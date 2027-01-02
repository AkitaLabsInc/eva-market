"""Robotics registry store: robots, safety gates and backend adapters in local SQLite.

One ``robots.db`` under the plugin data directory holds every registered robot
(kind, generic connection config, capability caps, enabled/live/armed state,
e-stop latch, pose/telemetry) plus an event log of command outcomes.

Safety model (mirrors the mavlink plugin): arming and every motion/command
require ``confirm=true`` by the operator, an e-stop latch blocks arming and
motion until explicitly cleared with confirmation, motion is refused while a
robot is disabled or not armed, speed is clamped to ``caps.max_speed_mps`` and
duration is capped at 60 s. The e-stop itself needs no confirmation and is
always allowed immediately. Real backends (ROS 2 CLI, serial JSON-lines) only
transmit when the robot's ``live`` flag is true *and* the call is confirmed;
otherwise the intent is recorded as a dry run with zero backend calls. The
``sim`` backend advances the stored pose deterministically in the local DB.
MAVLink robots are never driven here: they raise an honest error pointing at
the separate ``mavlink`` plugin's tools.
"""
from __future__ import annotations

import json
import math
import re
import shutil
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

KINDS = ("sim", "ros2", "serial", "ble", "gpio", "mavlink", "other")
DIRECTIONS = ("forward", "back", "left", "right")
CAP_KEYS = ("max_speed_mps", "max_altitude_m", "geofence_radius_m")
DEFAULT_POSE = {"x_m": 0.0, "y_m": 0.0, "z_m": 0.0, "heading_deg": 0.0}
MAX_DURATION_S = 60.0
DEFAULT_TWIST_TOPIC = "/cmd_vel"
# Per-kind robot_command allowlist. Kinds absent here (ble/gpio/other) have no
# commands in v1; mavlink is delegated to the mavlink plugin before this table.
COMMAND_ALLOWLIST: dict[str, tuple[str, ...]] = {
    "sim": ("ping", "stop", "move"),
    "ros2": ("publish_twist", "publish_stop"),
    "serial": ("ping", "stop", "move_json"),
}
_SECRET_TOKENS = ("password", "passwd", "secret", "token", "api_key", "apikey",
                  "private_key", "credential")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")


class RoboticsError(RuntimeError):
    """An expected failure reported to the model or CLI (never raised raw)."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso(ts: int | float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(value or "").strip().lower()).strip("-")
    if not slug:
        raise RoboticsError("name needs at least one letter or digit", reason="bad_name")
    return slug[:64]


# -- pure caps / geometry math (unit-tested directly) -----------------------

def clamp_speed(speed_mps: float, cap_mps: float | None) -> tuple[float, bool]:
    """Clamp a requested speed to a cap. Returns ``(effective, clamped)``."""
    speed = float(speed_mps)
    if cap_mps is None:
        return speed, False
    cap = float(cap_mps)
    if speed > cap:
        return cap, True
    return speed, False


def clamp_duration(duration_s: float) -> tuple[float, bool]:
    """Cap a duration at 60 s. Returns ``(effective, capped)``."""
    duration = float(duration_s)
    if duration > MAX_DURATION_S:
        return MAX_DURATION_S, True
    return duration, False


def advance_pose(pose: dict[str, Any], direction: str, distance_m: float) -> dict[str, float]:
    """Advance a planar pose deterministically. Heading 0 deg points along +x;
    left is +y at heading 0. Heading itself never changes (strafe model)."""
    current = dict(DEFAULT_POSE)
    current.update(pose or {})
    heading = math.radians(float(current.get("heading_deg", 0.0)))
    forward = (math.cos(heading), math.sin(heading))
    left = (-math.sin(heading), math.cos(heading))
    vectors = {
        "forward": forward,
        "back": (-forward[0], -forward[1]),
        "left": left,
        "right": (-left[0], -left[1]),
    }
    if direction not in vectors:
        raise RoboticsError("direction must be forward, back, left or right", reason="bad_direction")
    vx, vy = vectors[direction]
    distance = float(distance_m)
    return {
        "x_m": round(float(current.get("x_m", 0.0)) + vx * distance, 6),
        "y_m": round(float(current.get("y_m", 0.0)) + vy * distance, 6),
        "z_m": float(current.get("z_m", 0.0)),
        "heading_deg": float(current.get("heading_deg", 0.0)) % 360.0,
    }


def twist_for(direction: str, speed_mps: float) -> dict[str, Any]:
    """Build a geometry_msgs/Twist-shaped dict for a planar move."""
    speed = float(speed_mps)
    linear = {
        "forward": {"x": speed, "y": 0.0, "z": 0.0},
        "back": {"x": -speed, "y": 0.0, "z": 0.0},
        "left": {"x": 0.0, "y": speed, "z": 0.0},
        "right": {"x": 0.0, "y": -speed, "z": 0.0},
    }
    if direction not in linear:
        raise RoboticsError("direction must be forward, back, left or right", reason="bad_direction")
    return {"linear": linear[direction], "angular": {"x": 0.0, "y": 0.0, "z": 0.0}}


def ros2_publish_argv(topic: str, twist: dict[str, Any]) -> list[str]:
    """Argv-list (never a shell string) for a one-shot Twist publish."""
    return ["ros2", "topic", "pub", "--once", str(topic),
            "geometry_msgs/msg/Twist", json.dumps(twist)]


def ros2_echo_argv(topic: str) -> list[str]:
    return ["ros2", "topic", "echo", "--once", str(topic)]


# -- backend runners (module-level so tests patch them with fakes) ----------

def run(argv: list[str], timeout: float = 5.0):
    """Run one argv-list subprocess. The only subprocess path in the plugin."""
    import subprocess
    return subprocess.run([str(item) for item in argv], capture_output=True,
                          text=True, timeout=timeout, check=False)


def serial_write(device: str, baudrate: int, line: str, timeout: float = 2.0) -> dict[str, Any]:
    """Write one JSON line over pyserial. Raises RoboticsError if unavailable."""
    try:
        import serial  # optional dependency, imported lazily
    except ImportError as exc:
        raise RoboticsError(
            "pyserial is not installed; serial robots need pyserial plus a reachable device",
            reason="pyserial_missing") from exc
    payload = (line + "\n").encode("utf-8")
    with serial.Serial(str(device), int(baudrate), timeout=timeout) as port:
        written = port.write(payload)
        port.flush()
    return {"bytes_written": int(written or 0), "device": str(device)}


def ros2_available() -> str | None:
    return shutil.which("ros2")


def pyserial_available() -> bool:
    try:
        import importlib.util
        return importlib.util.find_spec("serial") is not None
    except (ImportError, ValueError):
        return False


def backend_availability() -> dict[str, Any]:
    """Honest per-backend availability. Never raises on a missing backend."""
    ros2_path = None
    try:
        ros2_path = ros2_available()
    except Exception:  # availability probing must never break a read path
        ros2_path = None
    try:
        serial_ok = bool(pyserial_available())
    except Exception:
        serial_ok = False
    return {
        "sim": {"implemented": True, "available": True,
                "note": "local deterministic simulator in robots.db"},
        "ros2": {"implemented": True, "available": ros2_path is not None,
                 "cli_present": ros2_path is not None, "cli_path": ros2_path,
                 "note": "transmits only when a robot is live=true and the call is confirmed"},
        "serial": {"implemented": True, "available": serial_ok,
                   "pyserial_importable": serial_ok,
                   "note": "JSON-lines over pyserial; needs a reachable device"},
        "ble": {"implemented": False, "available": False, "note": "future backend (v1: registry only)"},
        "gpio": {"implemented": False, "available": False, "note": "future backend (v1: registry only)"},
        "mavlink": {"implemented": False, "available": False,
                    "delegated_to_plugin": "mavlink",
                    "tools": ["mavlink_status", "mavlink_arm", "mavlink_takeoff", "mavlink_goto",
                              "mavlink_drive", "mavlink_rtl", "mavlink_land", "mavlink_commands"],
                    "note": "this plugin never speaks MAVLink; use the mavlink plugin tools / `eva mavlink` CLI"},
        "other": {"implemented": False, "available": False, "note": "future backend (v1: registry only)"},
    }


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _clean_caps(raw: Any) -> dict[str, float]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RoboticsError("caps must be an object", reason="bad_caps")
    unknown = set(raw) - set(CAP_KEYS)
    if unknown:
        raise RoboticsError(f"unknown caps keys: {', '.join(sorted(unknown))}", reason="bad_caps")
    out: dict[str, float] = {}
    for key, value in raw.items():
        if value is None:
            continue
        if not _is_number(value) or float(value) <= 0:
            raise RoboticsError(f"caps.{key} must be a positive number", reason="bad_caps")
        out[key] = float(value)
    return out


def _parse_config(raw: Any) -> dict[str, Any]:
    """Accept a dict or a JSON string. Reject secret-looking keys outright:
    config may hold connection *references* (e.g. ``token_env`` naming an
    environment variable) but never secret values themselves."""
    if raw is None or raw == "":
        return {}
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError as exc:
            raise RoboticsError("config must be valid JSON object text", reason="bad_config") from exc
    elif isinstance(raw, dict):
        parsed = dict(raw)
    else:
        raise RoboticsError("config must be a JSON object", reason="bad_config")
    if not isinstance(parsed, dict):
        raise RoboticsError("config must be a JSON object", reason="bad_config")
    for key in parsed:
        lowered = str(key).lower()
        if lowered.endswith("_env"):
            continue
        if any(token in lowered for token in _SECRET_TOKENS):
            raise RoboticsError(
                f"config key {key!r} looks like a secret; store only an env-var reference "
                "(e.g. {\"token_env\": \"EVA_EXAMPLE_TOKEN\"}), never a secret value",
                reason="secret_in_config")
    try:
        json.dumps(parsed)
    except (TypeError, ValueError) as exc:
        raise RoboticsError("config must be JSON-serialisable", reason="bad_config") from exc
    return parsed


def _clean_pose(raw: Any) -> dict[str, float]:
    pose = dict(DEFAULT_POSE)
    if isinstance(raw, dict):
        for key in DEFAULT_POSE:
            if _is_number(raw.get(key)):
                pose[key] = float(raw[key])
    return pose


class RoboticsStore:
    """SQLite-backed robot registry for one Eva profile."""

    def __init__(self, services: Any, *, clock=time.time) -> None:
        self._services = services
        self._clock = clock
        data_dir = getattr(services, "data_dir", None)
        if not data_dir:
            home = getattr(services, "profile_home", None) or (Path.home() / ".hermes")
            data_dir = Path(home) / "plugin-data" / "robotics"
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "robots.db"
        self._init()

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
                CREATE TABLE IF NOT EXISTS robots (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    config TEXT NOT NULL DEFAULT '{}',
                    caps TEXT NOT NULL DEFAULT '{}',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    live INTEGER NOT NULL DEFAULT 0,
                    armed INTEGER NOT NULL DEFAULT 0,
                    estop_latched INTEGER NOT NULL DEFAULT 0,
                    pose TEXT NOT NULL DEFAULT '{}',
                    telemetry TEXT NOT NULL DEFAULT '{}',
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    at INTEGER NOT NULL,
                    robot_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    args TEXT NOT NULL DEFAULT '{}',
                    result TEXT NOT NULL DEFAULT '{}',
                    ok INTEGER NOT NULL DEFAULT 1,
                    transmitted INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS events_robot ON events(robot_id, id);
                """
            )

    # -- row helpers ---------------------------------------------------------

    def _row(self, row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["config"] = json.loads(out.get("config") or "{}")
        out["caps"] = json.loads(out.get("caps") or "{}")
        out["pose"] = _clean_pose(json.loads(out.get("pose") or "{}"))
        out["telemetry"] = json.loads(out.get("telemetry") or "{}")
        for key in ("enabled", "live", "armed", "estop_latched"):
            out[key] = bool(out[key])
        out["created_iso"] = iso(out["created_at"])
        out["updated_iso"] = iso(out["updated_at"])
        return out

    def _fetch(self, robot_id: str) -> dict[str, Any] | None:
        ident = str(robot_id or "").strip()
        if not ident:
            return None
        with self._open() as con:
            row = con.execute("SELECT * FROM robots WHERE id = ?", (ident,)).fetchone()
        return self._row(row) if row is not None else None

    def get_robot(self, robot_id: str) -> dict[str, Any]:
        robot = self._fetch(robot_id)
        if robot is None:
            raise RoboticsError(f"no such robot {robot_id!r}", reason="not_found")
        return robot

    def _update(self, robot_id: str, **fields: Any) -> dict[str, Any]:
        fields["updated_at"] = self.now()
        columns = ", ".join(f"{key} = ?" for key in fields)
        with self._open() as con:
            con.execute(f"UPDATE robots SET {columns} WHERE id = ?", (*fields.values(), robot_id))
        return self.get_robot(robot_id)

    def _log(self, robot_id: str, name: str, args: dict[str, Any], result: dict[str, Any],
             *, ok: bool = True, transmitted: bool = False) -> None:
        with self._open() as con:
            con.execute(
                "INSERT INTO events (at, robot_id, name, args, result, ok, transmitted) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (self.now(), str(robot_id), name, json.dumps(args, default=str),
                 json.dumps(result, default=str), 1 if ok else 0, 1 if transmitted else 0))

    def _recent_events(self, robot_id: str, limit: int = 10) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 10), 100))
        with self._open() as con:
            rows = con.execute(
                "SELECT * FROM events WHERE robot_id = ? ORDER BY id DESC LIMIT ?",
                (str(robot_id), limit)).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["args"] = json.loads(item.get("args") or "{}")
            item["result"] = json.loads(item.get("result") or "{}")
            item["ok"] = bool(item["ok"])
            item["transmitted"] = bool(item["transmitted"])
            item["at_iso"] = iso(item["at"])
            out.append(item)
        return out

    # -- registry CRUD ---------------------------------------------------------

    def list_robots(self) -> list[dict[str, Any]]:
        with self._open() as con:
            rows = con.execute("SELECT * FROM robots ORDER BY id").fetchall()
        return [self._row(row) for row in rows]

    def status(self) -> dict[str, Any]:
        robots = self.list_robots()
        by_kind: dict[str, int] = {}
        for robot in robots:
            by_kind[robot["kind"]] = by_kind.get(robot["kind"], 0) + 1
        with self._open() as con:
            events = con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        estop_count = sum(1 for robot in robots if robot["estop_latched"])
        return {
            "ok": True,
            "robots": len(robots),
            "by_kind": by_kind,
            "enabled": sum(1 for robot in robots if robot["enabled"]),
            "live": sum(1 for robot in robots if robot["live"]),
            "armed": sum(1 for robot in robots if robot["armed"]),
            "estop_latched": estop_count,
            "estop_count": estop_count,
            "events": int(events),
            "backends": backend_availability(),
            "db": str(self.path),
        }

    def add_robot(self, *, name: str, kind: str = "sim", robot_id: str = "",
                  config: Any = None, caps: Any = None,
                  enabled: bool = True, live: bool = False) -> dict[str, Any]:
        clean_name = str(name or "").strip()
        if not clean_name:
            raise RoboticsError("robot name is required", reason="bad_robot")
        clean_kind = str(kind or "sim").strip().lower()
        if clean_kind not in KINDS:
            raise RoboticsError(f"kind must be one of {list(KINDS)}", reason="bad_kind")
        ident = _slugify(robot_id) if str(robot_id or "").strip() else _slugify(clean_name)
        if not _SLUG.match(ident):
            raise RoboticsError("robot id must be lowercase letters, digits, dots, dashes or underscores",
                                reason="bad_robot_id")
        clean_config = _parse_config(config)
        clean_caps = _clean_caps(caps)
        now = self.now()
        with self._open() as con:
            if con.execute("SELECT 1 FROM robots WHERE id = ?", (ident,)).fetchone():
                raise RoboticsError(f"robot {ident!r} already exists", reason="robot_exists")
            con.execute(
                "INSERT INTO robots (id, name, kind, config, caps, enabled, live, armed, "
                "estop_latched, pose, telemetry, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?)",
                (ident, clean_name, clean_kind, json.dumps(clean_config), json.dumps(clean_caps),
                 1 if enabled else 0, 1 if live else 0, json.dumps(dict(DEFAULT_POSE)),
                 json.dumps({}), now, now))
        robot = self.get_robot(ident)
        self._log(ident, "add", {"name": clean_name, "kind": clean_kind},
                  {"id": ident, "kind": clean_kind})
        return robot

    def remove_robot(self, robot_id: str) -> dict[str, Any]:
        ident = str(robot_id or "").strip()
        with self._open() as con:
            cursor = con.execute("DELETE FROM robots WHERE id = ?", (ident,))
            if cursor.rowcount:
                con.execute("DELETE FROM events WHERE robot_id = ?", (ident,))
        if not cursor.rowcount:
            raise RoboticsError(f"no such robot {robot_id!r}", reason="not_found")
        return {"ok": True, "removed": ident}

    def configure_robot(self, robot_id: str, *, name: str | None = None,
                        enabled: bool | None = None, live: bool | None = None,
                        caps_patch: dict[str, Any] | None = None,
                        clear_caps: Any = (), config_patch: Any = None) -> dict[str, Any]:
        robot = self.get_robot(robot_id)
        fields: dict[str, Any] = {}
        if name is not None:
            if not str(name).strip():
                raise RoboticsError("name must not be blank", reason="bad_robot")
            fields["name"] = str(name).strip()
        if enabled is not None:
            fields["enabled"] = 1 if enabled else 0
            if not enabled and robot["armed"]:
                fields["armed"] = 0  # disabling always disarms
        if live is not None:
            fields["live"] = 1 if live else 0
        caps = dict(robot["caps"])
        if caps_patch:
            caps.update(_clean_caps(caps_patch))
        for key in clear_caps or ():
            if key not in CAP_KEYS:
                raise RoboticsError(f"unknown cap {key!r}", reason="bad_caps")
            caps.pop(key, None)
        fields["caps"] = json.dumps(caps)
        if config_patch is not None:
            merged = dict(robot["config"])
            for key, value in _parse_config(config_patch).items():
                if value is None:
                    merged.pop(key, None)
                else:
                    merged[key] = value
            fields["config"] = json.dumps(merged)
        return self._update(robot["id"], **fields)

    # -- safety gates ------------------------------------------------------------

    def _mavlink_check(self, robot: dict[str, Any]) -> None:
        if robot["kind"] == "mavlink":
            raise RoboticsError(
                "MAVLink robots are controlled by the separate mavlink plugin — use "
                "mavlink_status / mavlink_arm / mavlink_takeoff / mavlink_goto / mavlink_drive "
                "tools or the `eva mavlink` CLI; this plugin never duplicates the MAVLink protocol",
                reason="mavlink_delegated")

    def _gate_motion(self, robot: dict[str, Any], *, confirm: bool) -> None:
        if robot["estop_latched"]:
            raise RoboticsError(
                f"robot {robot['id']!r} has a latched e-stop; clear it with robot_estop_clear first",
                reason="estop_latched")
        if not robot["enabled"]:
            raise RoboticsError(f"robot {robot['id']!r} is disabled", reason="robot_disabled")
        if confirm is not True:
            raise RoboticsError("confirm=true is required", reason="confirm_required")
        if not robot["armed"]:
            raise RoboticsError(f"robot {robot['id']!r} is not armed", reason="not_armed")

    def _numbers(self, *, speed_mps: Any, duration_s: Any) -> tuple[float, float]:
        if isinstance(speed_mps, bool) or isinstance(duration_s, bool):
            raise RoboticsError("speed_mps and duration_s must be numbers", reason="bad_move")
        try:
            speed = float(speed_mps)
            duration = float(duration_s)
        except (TypeError, ValueError) as exc:
            raise RoboticsError("speed_mps and duration_s must be numbers", reason="bad_move") from exc
        if speed <= 0:
            raise RoboticsError("speed_mps must be > 0", reason="bad_move")
        if duration <= 0:
            raise RoboticsError("duration_s must be > 0", reason="bad_move")
        return speed, duration

    def _sim_advance(self, robot: dict[str, Any], direction: str,
                     distance_m: float) -> dict[str, float]:
        new_pose = advance_pose(robot["pose"], direction, distance_m)
        cap = robot["caps"].get("geofence_radius_m")
        if cap is not None:
            try:
                home_x = float(robot["config"].get("home_x_m", 0.0))
                home_y = float(robot["config"].get("home_y_m", 0.0))
            except (TypeError, ValueError):
                home_x, home_y = 0.0, 0.0
            distance_home = math.hypot(new_pose["x_m"] - home_x, new_pose["y_m"] - home_y)
            if distance_home > float(cap):
                raise RoboticsError(
                    f"move would put the robot {distance_home:.1f} m from home, outside the "
                    f"{float(cap):.1f} m geofence cap; pose unchanged",
                    reason="geofence")
        return new_pose

    def _transmit_ros2(self, robot: dict[str, Any], argv: list[str]) -> dict[str, Any]:
        if ros2_available() is None:
            raise RoboticsError(
                "ros2 CLI is not present on this host; this robot stays a dry run until "
                "ROS 2 is installed and sourced (see README NetBSD notes)",
                reason="backend_missing")
        try:
            completed = run(argv, timeout=5.0)
        except RoboticsError:
            raise
        except Exception as exc:
            raise RoboticsError(f"ros2 backend call failed: {exc}", reason="backend_error") from exc
        if int(getattr(completed, "returncode", 1)) != 0:
            detail = str(getattr(completed, "stderr", "") or "").strip()[:300]
            raise RoboticsError(f"ros2 command failed (rc={getattr(completed, 'returncode', '?')}): {detail}",
                                reason="backend_error")
        return {"argv": argv, "returncode": 0,
                "stdout": str(getattr(completed, "stdout", "") or "")[:500]}

    def _transmit_serial(self, robot: dict[str, Any], line: str) -> dict[str, Any]:
        device = robot["config"].get("device") or robot["config"].get("port")
        if not device:
            raise RoboticsError(
                "serial robot config names no device (set config device/port to a neutral "
                "device path, e.g. /dev/example0)", reason="backend_missing")
        if not pyserial_available():
            raise RoboticsError(
                "pyserial is not importable on this host; install it or keep this robot a dry run",
                reason="backend_missing")
        try:
            baud = int(robot["config"].get("baudrate", 115200))
        except (TypeError, ValueError):
            baud = 115200
        try:
            outcome = serial_write(str(device), baud, line)
        except RoboticsError:
            raise
        except Exception as exc:
            raise RoboticsError(f"serial backend call failed: {exc}", reason="backend_error") from exc
        if isinstance(outcome, dict):
            return {"device": str(device), "baudrate": baud, "line": line, **outcome}
        return {"device": str(device), "baudrate": baud, "line": line, "result": str(outcome)}

    def _topic_cmd(self, robot: dict[str, Any]) -> str:
        config = robot["config"]
        for key in ("topic_cmd", "cmd_topic", "topic"):
            if config.get(key):
                return str(config[key])
        return DEFAULT_TWIST_TOPIC

    # -- arm / disarm --------------------------------------------------------------

    def arm_robot(self, robot_id: str, *, confirm: bool = False) -> dict[str, Any]:
        robot = self.get_robot(robot_id)
        if robot["estop_latched"]:
            raise RoboticsError(
                f"robot {robot['id']!r} has a latched e-stop; clear it with robot_estop_clear first",
                reason="estop_latched")
        if not robot["enabled"]:
            raise RoboticsError(f"robot {robot['id']!r} is disabled", reason="robot_disabled")
        if confirm is not True:
            raise RoboticsError("confirm=true is required to arm", reason="confirm_required")
        updated = self._update(robot["id"], armed=1)
        self._log(robot["id"], "arm", {"confirm": True}, {"armed": True})
        return {"ok": True, "armed": True, "robot": updated}

    def disarm_robot(self, robot_id: str) -> dict[str, Any]:
        robot = self.get_robot(robot_id)
        updated = self._update(robot["id"], armed=0)
        self._log(robot["id"], "disarm", {}, {"armed": False})
        return {"ok": True, "armed": False, "robot": updated}

    # -- move -------------------------------------------------------------------------

    def move_robot(self, robot_id: str, *, direction: str, speed_mps: float,
                   duration_s: float = 1.0, confirm: bool = False) -> dict[str, Any]:
        robot = self.get_robot(robot_id)
        self._mavlink_check(robot)
        course = str(direction or "").strip().lower()
        if course not in DIRECTIONS:
            raise RoboticsError("direction must be forward, back, left or right", reason="bad_direction")
        speed, duration = self._numbers(speed_mps=speed_mps, duration_s=duration_s)
        self._gate_motion(robot, confirm=confirm)
        effective_speed, clamped = clamp_speed(speed, robot["caps"].get("max_speed_mps"))
        effective_duration, duration_capped = clamp_duration(duration)
        distance = round(effective_speed * effective_duration, 6)
        base: dict[str, Any] = {
            "ok": True, "robot_id": robot["id"], "kind": robot["kind"], "direction": course,
            "speed_mps": effective_speed, "requested_speed_mps": speed, "clamped": clamped,
            "duration_s": effective_duration, "requested_duration_s": duration,
            "duration_capped": duration_capped, "distance_m": distance,
        }
        args = {"direction": course, "speed_mps": effective_speed, "duration_s": effective_duration}
        if robot["kind"] == "sim":
            new_pose = self._sim_advance(robot, course, distance)
            updated = self._update(robot["id"], pose=json.dumps(new_pose),
                                   telemetry=json.dumps({"last_move": {**args, "distance_m": distance}}))
            result = {**base, "backend": "sim", "dry_run": False, "transmitted": False,
                      "executed": True, "pose": new_pose, "robot": updated}
            self._log(robot["id"], "move", args, {k: result[k] for k in
                                                  ("direction", "speed_mps", "distance_m", "pose")})
            return result
        if robot["kind"] in ("ros2", "serial"):
            if not robot["live"]:
                result = {**base, "backend": robot["kind"], "dry_run": True, "transmitted": False,
                          "executed": False, "pose": robot["pose"], "robot": robot,
                          "note": "live=false: intent recorded as a dry run, zero backend calls"}
                self._log(robot["id"], "move", args, {"dry_run": True, "distance_m": distance})
                return result
            if robot["kind"] == "ros2":
                argv = ros2_publish_argv(self._topic_cmd(robot), twist_for(course, effective_speed))
                backend = self._transmit_ros2(robot, argv)
            else:
                line = json.dumps({"cmd": "move", "direction": course,
                                   "speed_mps": effective_speed, "duration_s": effective_duration})
                backend = self._transmit_serial(robot, line)
            updated = self._update(
                robot["id"],
                telemetry=json.dumps({**robot["telemetry"], "last_move": {**args, "distance_m": distance}}))
            result = {**base, "backend": robot["kind"], "dry_run": False, "transmitted": True,
                      "executed": True, "backend_result": backend, "robot": updated}
            self._log(robot["id"], "move", args,
                      {"transmitted": True, "distance_m": distance}, transmitted=True)
            return result
        raise RoboticsError(
            f"{robot['kind']} robots are registry-only in v1 (future backend); use a sim robot "
            "or a ros2/serial robot for motion, or the mavlink plugin for MAVLink vehicles",
            reason="backend_not_implemented")

    # -- generic named commands ---------------------------------------------------------

    def command_robot(self, robot_id: str, *, command: str, confirm: bool = False,
                      direction: str = "", speed_mps: float | None = None,
                      duration_s: float | None = None) -> dict[str, Any]:
        robot = self.get_robot(robot_id)
        self._mavlink_check(robot)
        cmd = str(command or "").strip()
        kind = robot["kind"]
        if kind in ("ble", "gpio", "other"):
            raise RoboticsError(
                f"{kind} robots are registry-only in v1 (future backend); no commands are "
                "implemented for this kind yet", reason="backend_not_implemented")
        allowed = COMMAND_ALLOWLIST.get(kind, ())
        if cmd not in allowed:
            raise RoboticsError(
                f"unknown command {cmd!r} for kind {kind!r}; allowed: {sorted(allowed)}",
                reason="unknown_command")
        self._gate_motion(robot, confirm=confirm)
        course = str(direction or "").strip().lower()
        needs_move = cmd in ("publish_twist", "move", "move_json")
        if needs_move and course not in DIRECTIONS:
            raise RoboticsError(
                f"command {cmd!r} needs direction forward/back/left/right", reason="bad_direction")
        speed = 0.5 if speed_mps is None else speed_mps
        duration = 1.0 if duration_s is None else duration_s
        if cmd in ("publish_stop", "stop", "ping"):
            effective_speed, clamped = 0.0, False
            effective_duration, duration_capped = float(duration), False
            if _is_number(duration) and float(duration) > MAX_DURATION_S:
                effective_duration, duration_capped = clamp_duration(float(duration))
        else:
            speed, duration = self._numbers(speed_mps=speed, duration_s=duration)
            effective_speed, clamped = clamp_speed(speed, robot["caps"].get("max_speed_mps"))
            effective_duration, duration_capped = clamp_duration(duration)
        base: dict[str, Any] = {
            "ok": True, "robot_id": robot["id"], "kind": kind, "command": cmd,
            "direction": course or None, "speed_mps": effective_speed, "clamped": clamped,
            "duration_s": effective_duration, "duration_capped": duration_capped,
        }
        args = {"command": cmd, "direction": course, "speed_mps": effective_speed,
                "duration_s": effective_duration}
        distance = round(effective_speed * effective_duration, 6)

        def finish(result: dict[str, Any], *, transmitted: bool = False,
                   log_args: dict[str, Any] | None = None, log_result: dict[str, Any] | None = None,
                   updated: dict[str, Any] | None = None) -> dict[str, Any]:
            out = {**base, **result, "robot": updated or robot}
            self._log(robot["id"], "command", log_args or args, log_result or {"command": cmd},
                      transmitted=transmitted)
            return out

        if kind == "sim":
            if cmd == "move":
                new_pose = self._sim_advance(robot, course, distance)
                updated = self._update(
                    robot["id"], pose=json.dumps(new_pose),
                    telemetry=json.dumps({"last_command": {**args, "distance_m": distance}}))
                return finish({"backend": "sim", "dry_run": False, "transmitted": False,
                               "executed": True, "pose": new_pose},
                              log_result={"command": cmd, "pose": new_pose}, updated=updated)
            detail = {"pong": True} if cmd == "ping" else {"stopped": True}
            return finish({"backend": "sim", "dry_run": False, "transmitted": False,
                           "executed": True, "detail": detail},
                          log_result={"command": cmd, **detail})
        if kind == "ros2":
            twist = ({"linear": {"x": 0.0, "y": 0.0, "z": 0.0},
                      "angular": {"x": 0.0, "y": 0.0, "z": 0.0}}
                     if cmd == "publish_stop" else twist_for(course, effective_speed))
            argv = ros2_publish_argv(self._topic_cmd(robot), twist)
            if not robot["live"]:
                return finish({"backend": "ros2", "dry_run": True, "transmitted": False,
                               "executed": False, "intended_argv": argv,
                               "note": "live=false: intent recorded as a dry run, zero backend calls"},
                              log_result={"command": cmd, "dry_run": True, "argv": argv})
            backend = self._transmit_ros2(robot, argv)
            updated = self._update(
                robot["id"],
                telemetry=json.dumps({**robot["telemetry"], "last_command": args}))
            return finish({"backend": "ros2", "dry_run": False, "transmitted": True,
                           "executed": True, "backend_result": backend},
                          transmitted=True,
                          log_result={"command": cmd, "transmitted": True}, updated=updated)
        # serial
        payloads = {
            "ping": {"cmd": "ping"},
            "stop": {"cmd": "stop"},
            "move_json": {"cmd": "move", "direction": course,
                          "speed_mps": effective_speed, "duration_s": effective_duration},
        }
        line = json.dumps(payloads[cmd])
        if not robot["live"]:
            return finish({"backend": "serial", "dry_run": True, "transmitted": False,
                           "executed": False, "intended_line": line,
                           "note": "live=false: intent recorded as a dry run, zero backend calls"},
                          log_result={"command": cmd, "dry_run": True, "line": line})
        backend = self._transmit_serial(robot, line)
        updated = self._update(
            robot["id"],
            telemetry=json.dumps({**robot["telemetry"], "last_command": args}))
        return finish({"backend": "serial", "dry_run": False, "transmitted": True,
                       "executed": True, "backend_result": backend},
                      transmitted=True,
                      log_result={"command": cmd, "transmitted": True}, updated=updated)

    # -- e-stop -------------------------------------------------------------------------

    def estop(self, robot_id: str) -> dict[str, Any]:
        """Always allowed immediately: no confirm, no enabled/armed prerequisites."""
        robot = self.get_robot(robot_id)
        updated = self._update(robot["id"], estop_latched=1, armed=0)
        self._log(robot["id"], "estop", {}, {"estop_latched": True, "armed": False})
        return {"ok": True, "estop_latched": True, "armed": False, "robot": updated}

    def estop_clear(self, robot_id: str, *, confirm: bool = False) -> dict[str, Any]:
        robot = self.get_robot(robot_id)
        if confirm is not True:
            raise RoboticsError("confirm=true is required to clear a latched e-stop",
                                reason="confirm_required")
        updated = self._update(robot["id"], estop_latched=0)
        self._log(robot["id"], "estop_clear", {"confirm": True}, {"estop_latched": False})
        return {"ok": True, "estop_latched": False, "armed": False, "robot": updated}

    # -- telemetry ------------------------------------------------------------------------

    def telemetry(self, robot_id: str, *, echo: bool = False) -> dict[str, Any]:
        robot = self.get_robot(robot_id)
        result: dict[str, Any] = {
            "ok": True, "robot_id": robot["id"], "kind": robot["kind"],
            "enabled": robot["enabled"], "live": robot["live"], "armed": robot["armed"],
            "estop_latched": robot["estop_latched"], "pose": robot["pose"],
            "telemetry": robot["telemetry"], "source": "stored",
            "last_commands": self._recent_events(robot["id"], limit=10),
            "backends": backend_availability(),
        }
        if robot["kind"] == "sim":
            result["source"] = "sim-stored"
        if echo:
            result["echo"] = self._echo_once(robot)
        return result

    def _echo_once(self, robot: dict[str, Any]) -> dict[str, Any]:
        """One-shot ROS 2 topic echo. Honest soft-failure dict, never raises."""
        if robot["kind"] != "ros2":
            return {"requested": True, "ok": False,
                    "error": "topic echo is only implemented for ros2 robots in v1"}
        config = robot["config"]
        topic = None
        for key in ("topic_telemetry", "telemetry_topic", "topic"):
            if config.get(key):
                topic = str(config[key])
                break
        if not topic:
            return {"requested": True, "ok": False,
                    "error": "no telemetry topic configured (set config topic_telemetry)"}
        if ros2_available() is None:
            return {"requested": True, "ok": False,
                    "error": "ros2 CLI is not present on this host"}
        argv = ros2_echo_argv(topic)
        try:
            completed = run(argv, timeout=3.0)
        except Exception as exc:  # a missing/timed-out backend is data, not a crash
            return {"requested": True, "ok": False, "topic": topic, "argv": argv,
                    "error": str(exc)[:300]}
        return {"requested": True, "ok": int(getattr(completed, "returncode", 1)) == 0,
                "topic": topic, "argv": argv,
                "returncode": int(getattr(completed, "returncode", 1)),
                "stdout": str(getattr(completed, "stdout", "") or "")[:2000],
                "stderr": str(getattr(completed, "stderr", "") or "")[:500]}
