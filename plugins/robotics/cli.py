"""CLI for ``eva robot list|status|add|remove|configure|arm|disarm|move|command|estop|estop-clear|telemetry``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import RoboticsError, RoboticsStore

ROOT_HELP = (
    "Usage: eva robot list [--json]\n"
    "       eva robot status [--json]\n"
    "       eva robot add NAME [--kind sim|ros2|serial|ble|gpio|mavlink|other] [--id ID] "
    "[--config JSON] [--max-speed M] [--max-altitude M] [--geofence M] [--live] [--disabled] [--json]\n"
    "       eva robot remove ROBOT [--json]\n"
    "       eva robot configure ROBOT [--config JSON] [--enabled|--disabled] [--live|--no-live] "
    "[--max-speed M] [--max-altitude M] [--geofence M] [--clear-max-speed] [--clear-max-altitude] "
    "[--clear-geofence] [--json]\n"
    "       eva robot arm ROBOT --confirm [--json]\n"
    "       eva robot disarm ROBOT [--json]\n"
    "       eva robot move ROBOT forward|back|left|right --speed M [--duration S] --confirm [--json]\n"
    "       eva robot command ROBOT CMD [--direction D] [--speed M] [--duration S] --confirm [--json]\n"
    "       eva robot estop ROBOT [--json]            (immediate, never needs --confirm)\n"
    "       eva robot estop-clear ROBOT --confirm [--json]\n"
    "       eva robot telemetry ROBOT [--echo] [--json]"
)

JSON_ARG = CliArgument("--json", "Machine-readable output", flag=True)
CONFIRM_ARG = CliArgument("--confirm", "Operator confirmation (required for motion/arming)", flag=True)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    reason = f" [{exc.reason}]" if isinstance(exc, RoboticsError) else ""
    return CliResult(f"✗ {exc}{reason}", 1)


def _robot_line(robot: dict[str, Any]) -> str:
    return (f"{robot['id']} ({robot['kind']}) enabled={robot['enabled']} live={robot['live']} "
            f"armed={robot['armed']} estop={robot['estop_latched']} "
            f"pose=({robot['pose']['x_m']:.2f},{robot['pose']['y_m']:.2f})")


def _enabled_arg(args: Mapping[str, Any]) -> bool | None:
    if args.get("disabled") or args.get("no_enabled"):
        return False
    if args.get("enabled"):
        return True
    return None


def _live_arg(args: Mapping[str, Any]) -> bool | None:
    if args.get("no_live") or args.get("no-live"):
        return False
    if args.get("live"):
        return True
    return None


def register(plugin) -> None:
    @plugin.cli_command("robot", "Robotics registry and safety-gated control")
    def robot_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command("robot list", "List registered robots",
                        arguments=(JSON_ARG,))
    def robot_list_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        robots = RoboticsStore(ctx.services).list_robots()
        if args.get("json"):
            return CliResult(_json({"count": len(robots), "robots": robots}))
        if not robots:
            return CliResult("No robots registered. Add one: eva robot add NAME --kind sim")
        return CliResult("\n".join(f"  {_robot_line(robot)}" for robot in robots))

    @plugin.cli_command("robot status", "Registry counts and backend availability",
                        arguments=(JSON_ARG,))
    def robot_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result = RoboticsStore(ctx.services).status()
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"robots={result['robots']} by_kind={result['by_kind']} enabled={result['enabled']} "
            f"live={result['live']} armed={result['armed']} estop_latched={result['estop_latched']} "
            f"events={result['events']}",
        ]
        for kind, backend in result["backends"].items():
            lines.append(f"  {kind}: available={backend['available']} — {backend['note']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command("robot add", "Register a robot",
                        arguments=(
                            CliArgument("name", "Robot name"),
                            CliArgument("--id", "Explicit robot id (slug); derived from name by default"),
                            CliArgument("--kind", "Backend kind", choices=(
                                "sim", "ros2", "serial", "ble", "gpio", "mavlink", "other"), default="sim"),
                            CliArgument("--config", "Connection JSON object {device/topic/...}, env-var references only, no secrets"),
                            CliArgument("--max-speed", "Speed cap m/s", kind=float),
                            CliArgument("--max-altitude", "Altitude cap m", kind=float),
                            CliArgument("--geofence", "Geofence radius m", kind=float),
                            CliArgument("--live", "Mark live (real backends may transmit when confirmed)", flag=True),
                            CliArgument("--disabled", "Register disabled", flag=True),
                            JSON_ARG,
                        ))
    def robot_add_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        caps = {}
        for arg_key, cap_key in (("max_speed", "max_speed_mps"), ("max_altitude", "max_altitude_m"),
                                 ("geofence", "geofence_radius_m")):
            if args.get(arg_key) is not None:
                caps[cap_key] = float(args[arg_key])
        try:
            robot = RoboticsStore(ctx.services).add_robot(
                name=str(args.get("name") or ""), kind=str(args.get("kind") or "sim"),
                robot_id=str(args.get("id") or ""), config=args.get("config"),
                caps=caps, enabled=not args.get("disabled"), live=bool(args.get("live")))
        except RoboticsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json({"ok": True, "robot": robot}))
        return CliResult(f"✓ added {_robot_line(robot)}")

    @plugin.cli_command("robot remove", "Remove a robot",
                        arguments=(CliArgument("robot_id", "Robot id"), JSON_ARG))
    def robot_remove_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RoboticsStore(ctx.services).remove_robot(str(args.get("robot_id") or ""))
        except RoboticsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ removed {result['removed']}")

    @plugin.cli_command("robot configure", "Patch caps/config/enabled/live on a robot",
                        arguments=(
                            CliArgument("robot_id", "Robot id"),
                            CliArgument("--config", "Config JSON object to shallow-merge (null deletes a key)"),
                            CliArgument("--enabled", "Enable the robot", flag=True),
                            CliArgument("--disabled", "Disable the robot (also disarms)", flag=True),
                            CliArgument("--live", "Mark live", flag=True),
                            CliArgument("--no-live", "Mark not live (dry run)", flag=True),
                            CliArgument("--max-speed", "Speed cap m/s", kind=float),
                            CliArgument("--max-altitude", "Altitude cap m", kind=float),
                            CliArgument("--geofence", "Geofence radius m", kind=float),
                            CliArgument("--clear-max-speed", "Remove the speed cap", flag=True),
                            CliArgument("--clear-max-altitude", "Remove the altitude cap", flag=True),
                            CliArgument("--clear-geofence", "Remove the geofence cap", flag=True),
                            JSON_ARG,
                        ))
    def robot_configure_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        caps_patch = {}
        for arg_key, cap_key in (("max_speed", "max_speed_mps"), ("max_altitude", "max_altitude_m"),
                                 ("geofence", "geofence_radius_m")):
            if args.get(arg_key) is not None:
                caps_patch[cap_key] = float(args[arg_key])
        clear_caps = []
        if args.get("clear_max_speed"):
            clear_caps.append("max_speed_mps")
        if args.get("clear_max_altitude"):
            clear_caps.append("max_altitude_m")
        if args.get("clear_geofence"):
            clear_caps.append("geofence_radius_m")
        try:
            robot = RoboticsStore(ctx.services).configure_robot(
                str(args.get("robot_id") or ""), enabled=_enabled_arg(args), live=_live_arg(args),
                caps_patch=caps_patch, clear_caps=clear_caps,
                config_patch=args.get("config"))
        except RoboticsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json({"ok": True, "robot": robot}))
        return CliResult(f"✓ {_robot_line(robot)}")

    @plugin.cli_command("robot arm", "Arm a robot (requires --confirm)",
                        arguments=(CliArgument("robot_id", "Robot id"), CONFIRM_ARG, JSON_ARG))
    def robot_arm_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RoboticsStore(ctx.services).arm_robot(
                str(args.get("robot_id") or ""), confirm=bool(args.get("confirm")))
        except RoboticsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ {_robot_line(result['robot'])}")

    @plugin.cli_command("robot disarm", "Disarm a robot",
                        arguments=(CliArgument("robot_id", "Robot id"), JSON_ARG))
    def robot_disarm_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RoboticsStore(ctx.services).disarm_robot(str(args.get("robot_id") or ""))
        except RoboticsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ {_robot_line(result['robot'])}")

    @plugin.cli_command("robot move", "Move a robot (requires --confirm)",
                        arguments=(
                            CliArgument("robot_id", "Robot id"),
                            CliArgument("direction", "forward|back|left|right"),
                            CliArgument("--speed", "Speed m/s (clamped to caps.max_speed_mps)", kind=float, default=0.5),
                            CliArgument("--duration", "Duration seconds (capped at 60)", kind=float, default=1.0),
                            CONFIRM_ARG, JSON_ARG))
    def robot_move_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RoboticsStore(ctx.services).move_robot(
                str(args.get("robot_id") or ""), direction=str(args.get("direction") or ""),
                speed_mps=float(args.get("speed") or 0.5),
                duration_s=float(args.get("duration") or 1.0),
                confirm=bool(args.get("confirm")))
        except RoboticsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        mode = "dry-run" if result.get("dry_run") else "moved"
        return CliResult(f"✓ {mode} {result['distance_m']:.2f} m · {_robot_line(result['robot'])}")

    @plugin.cli_command("robot command", "Run an allowlisted command (requires --confirm)",
                        arguments=(
                            CliArgument("robot_id", "Robot id"),
                            CliArgument("cmd", "Allowlisted command name"),
                            CliArgument("--direction", "forward|back|left|right for motion commands"),
                            CliArgument("--speed", "Speed m/s", kind=float),
                            CliArgument("--duration", "Duration seconds", kind=float),
                            CONFIRM_ARG, JSON_ARG))
    def robot_command_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RoboticsStore(ctx.services).command_robot(
                str(args.get("robot_id") or ""), command=str(args.get("cmd") or ""),
                confirm=bool(args.get("confirm")),
                direction=str(args.get("direction") or ""),
                speed_mps=args.get("speed"), duration_s=args.get("duration"))
        except RoboticsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        mode = "dry-run" if result.get("dry_run") else "ok"
        return CliResult(f"✓ {mode} {result['command']} · {_robot_line(result['robot'])}")

    @plugin.cli_command("robot estop", "Latch the e-stop immediately (no --confirm needed)",
                        arguments=(CliArgument("robot_id", "Robot id"), JSON_ARG))
    def robot_estop_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RoboticsStore(ctx.services).estop(str(args.get("robot_id") or ""))
        except RoboticsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"🛑 e-stop latched on {result['robot']['id']} (disarmed)")

    @plugin.cli_command("robot estop-clear", "Clear a latched e-stop (requires --confirm)",
                        arguments=(CliArgument("robot_id", "Robot id"), CONFIRM_ARG, JSON_ARG))
    def robot_estop_clear_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RoboticsStore(ctx.services).estop_clear(
                str(args.get("robot_id") or ""), confirm=bool(args.get("confirm")))
        except RoboticsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ e-stop cleared on {result['robot']['id']} (still disarmed)")

    @plugin.cli_command("robot telemetry", "Pose/telemetry and recent command outcomes",
                        arguments=(
                            CliArgument("robot_id", "Robot id"),
                            CliArgument("--echo", "One-shot ros2 topic echo when a topic is configured", flag=True),
                            JSON_ARG))
    def robot_telemetry_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RoboticsStore(ctx.services).telemetry(
                str(args.get("robot_id") or ""), echo=bool(args.get("echo")))
        except RoboticsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['robot_id']} ({result['kind']}) source={result['source']} "
            f"enabled={result['enabled']} live={result['live']} armed={result['armed']} "
            f"estop={result['estop_latched']} pose={result['pose']}",
        ]
        for event in result["last_commands"][:5]:
            lines.append(f"  #{event['id']} {event['name']} ok={event['ok']} transmitted={event['transmitted']}")
        if result.get("echo") is not None:
            echo = result["echo"]
            lines.append(f"  echo ok={echo['ok']}: {echo.get('error') or 'received'}")
        return CliResult("\n".join(lines))
