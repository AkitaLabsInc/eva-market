"""Parameter models and handlers for the robotics registry/control plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import RoboticsError, RoboticsStore

Kind = Literal["sim", "ros2", "serial", "ble", "gpio", "mavlink", "other"]


class AddParams(ToolParams):
    name: str = Field(description="Human-readable robot name.")
    kind: Kind = Field(default="sim", description="Backend kind: sim, ros2, serial, ble, gpio, mavlink or other.")
    robot_id: str = Field(default="", description="Optional explicit id (slug); derived from name when blank.")
    config_json: str = Field(default="", description="JSON object of connection references (host/port/device/topic), never secrets; use env-var references like {\"token_env\": \"EVA_EXAMPLE_TOKEN\"} if needed.")
    max_speed_mps: float | None = Field(default=None, description="Optional speed cap in m/s.")
    max_altitude_m: float | None = Field(default=None, description="Optional altitude cap in m (stored for future altitude motion).")
    geofence_radius_m: float | None = Field(default=None, description="Optional geofence radius in m around config home_x_m/home_y_m (enforced for sim moves).")
    enabled: bool = Field(default=True, description="Register enabled (can be armed).")
    live: bool = Field(default=False, description="Live flag: real backends transmit only when true. Default false (dry run).")


class RemoveParams(ToolParams):
    robot_id: str = Field(description="Robot id to remove.")


class ConfigureParams(ToolParams):
    robot_id: str = Field(description="Robot id to patch.")
    name: str | None = Field(default=None, description="New name, or null/omitted to keep.")
    enabled: bool | None = Field(default=None, description="Patch enabled; disabling also disarms. Omitted = unchanged.")
    live: bool | None = Field(default=None, description="Patch live flag. Omitted = unchanged.")
    max_speed_mps: float | None = Field(default=None, description="Patch speed cap. Omitted = unchanged.")
    max_altitude_m: float | None = Field(default=None, description="Patch altitude cap. Omitted = unchanged.")
    geofence_radius_m: float | None = Field(default=None, description="Patch geofence radius. Omitted = unchanged.")
    clear_max_speed_mps: bool = Field(default=False, description="Remove the speed cap.")
    clear_max_altitude_m: bool = Field(default=False, description="Remove the altitude cap.")
    clear_geofence_radius_m: bool = Field(default=False, description="Remove the geofence cap.")
    config_json: str | None = Field(default=None, description="JSON object shallow-merged into config (null values delete keys). Omitted = unchanged.")


class ArmParams(ToolParams):
    robot_id: str = Field(description="Robot id to arm.")
    confirm: bool = Field(default=False, description="Must be true to arm.")


class DisarmParams(ToolParams):
    robot_id: str = Field(description="Robot id to disarm.")


class MoveParams(ToolParams):
    robot_id: str = Field(description="Robot id to move.")
    direction: Literal["forward", "back", "left", "right"] = Field(description="Movement direction.")
    speed_mps: float = Field(description="Requested speed in m/s; clamped to caps.max_speed_mps when set.")
    duration_s: float = Field(default=1.0, description="Duration seconds; capped at 60.")
    confirm: bool = Field(default=False, description="Must be true to move (operator acknowledgement).")


class CommandParams(ToolParams):
    robot_id: str = Field(description="Robot id to command.")
    command: str = Field(description="Named command from the per-kind allowlist (sim: ping/stop/move; ros2: publish_twist/publish_stop; serial: ping/stop/move_json).")
    confirm: bool = Field(default=False, description="Must be true to run a command.")
    direction: str = Field(default="", description="Direction for motion commands (forward/back/left/right).")
    speed_mps: float | None = Field(default=None, description="Optional speed in m/s; clamped to caps.max_speed_mps.")
    duration_s: float | None = Field(default=None, description="Optional duration seconds; capped at 60.")


class EstopParams(ToolParams):
    robot_id: str = Field(description="Robot id to e-stop. No confirmation: always immediate.")


class EstopClearParams(ToolParams):
    robot_id: str = Field(description="Robot id whose e-stop latch to clear.")
    confirm: bool = Field(default=False, description="Must be true to clear the latch.")


class TelemetryParams(ToolParams):
    robot_id: str = Field(description="Robot id to read telemetry for.")
    echo: bool = Field(default=False, description="For ros2 robots with a configured telemetry topic, do one hard-timeout topic echo.")


def _error(exc: RoboticsError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> RoboticsStore:
    return RoboticsStore(services)


def robot_list(services: Services) -> object:
    robots = _store(services).list_robots()
    return {"count": len(robots), "robots": robots}


def robot_status(services: Services) -> object:
    try:
        return _store(services).status()
    except RoboticsError as exc:
        return _error(exc)


def robot_add(services: Services, args: AddParams) -> object:
    caps = {}
    for key in ("max_speed_mps", "max_altitude_m", "geofence_radius_m"):
        value = getattr(args, key)
        if value is not None:
            caps[key] = value
    try:
        robot = _store(services).add_robot(
            name=args.name, kind=args.kind, robot_id=args.robot_id,
            config=args.config_json, caps=caps, enabled=args.enabled, live=args.live)
        return {"ok": True, "robot": robot}
    except RoboticsError as exc:
        return _error(exc)


def robot_remove(services: Services, args: RemoveParams) -> object:
    try:
        return _store(services).remove_robot(args.robot_id)
    except RoboticsError as exc:
        return _error(exc)


def robot_configure(services: Services, args: ConfigureParams) -> object:
    caps_patch = {}
    for key in ("max_speed_mps", "max_altitude_m", "geofence_radius_m"):
        value = getattr(args, key)
        if value is not None:
            caps_patch[key] = value
    clear = []
    if args.clear_max_speed_mps:
        clear.append("max_speed_mps")
    if args.clear_max_altitude_m:
        clear.append("max_altitude_m")
    if args.clear_geofence_radius_m:
        clear.append("geofence_radius_m")
    try:
        robot = _store(services).configure_robot(
            args.robot_id, name=args.name, enabled=args.enabled, live=args.live,
            caps_patch=caps_patch, clear_caps=clear, config_patch=args.config_json)
        return {"ok": True, "robot": robot}
    except RoboticsError as exc:
        return _error(exc)


def robot_arm(services: Services, args: ArmParams) -> object:
    try:
        return _store(services).arm_robot(args.robot_id, confirm=args.confirm)
    except RoboticsError as exc:
        return _error(exc)


def robot_disarm(services: Services, args: DisarmParams) -> object:
    try:
        return _store(services).disarm_robot(args.robot_id)
    except RoboticsError as exc:
        return _error(exc)


def robot_move(services: Services, args: MoveParams) -> object:
    try:
        return _store(services).move_robot(
            args.robot_id, direction=args.direction, speed_mps=args.speed_mps,
            duration_s=args.duration_s, confirm=args.confirm)
    except RoboticsError as exc:
        return _error(exc)


def robot_command(services: Services, args: CommandParams) -> object:
    try:
        return _store(services).command_robot(
            args.robot_id, command=args.command, confirm=args.confirm,
            direction=args.direction, speed_mps=args.speed_mps, duration_s=args.duration_s)
    except RoboticsError as exc:
        return _error(exc)


def robot_estop(services: Services, args: EstopParams) -> object:
    try:
        return _store(services).estop(args.robot_id)
    except RoboticsError as exc:
        return _error(exc)


def robot_estop_clear(services: Services, args: EstopClearParams) -> object:
    try:
        return _store(services).estop_clear(args.robot_id, confirm=args.confirm)
    except RoboticsError as exc:
        return _error(exc)


def robot_telemetry(services: Services, args: TelemetryParams) -> object:
    try:
        return _store(services).telemetry(args.robot_id, echo=args.echo)
    except RoboticsError as exc:
        return _error(exc)
