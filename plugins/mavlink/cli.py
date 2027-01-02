"""CLI for ``eva mavlink status|arm|mode|takeoff|goto|drive|rtl|land|commands``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import MavlinkError, MavlinkStore, iso

ROOT_HELP = (
    "Usage: eva mavlink status [--json]\n"
    "       eva mavlink arm [--disarm] --confirm\n"
    "       eva mavlink mode MODE\n"
    "       eva mavlink takeoff ALT --confirm\n"
    "       eva mavlink goto LAT LON [--alt M]\n"
    "       eva mavlink drive forward|back|left|right --speed F --duration S\n"
    "       eva mavlink rtl\n"
    "       eva mavlink land --confirm\n"
    "       eva mavlink commands [--limit N] [--json]"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _state_line(state: dict[str, Any]) -> str:
    return (f"armed={state['armed']} mode={state['mode']} pos=({state['lat']:.5f},{state['lon']:.5f}) "
            f"alt={state['alt_m']:.1f}m heading={state['heading_deg']:.0f} battery={state['battery_pct']:.1f}%")


def register(plugin) -> None:
    @plugin.cli_command("mavlink", "MAVLink Vehicle Control — PX4, ArduPilot, ArduRover")
    def mavlink_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command("mavlink status", "Vehicle state and limits",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def mavlink_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result = MavlinkStore(ctx.services).status()
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"[{result['transport']}] {result['state']['vehicle_type']}/"
                         f"{result['state']['autopilot']} · {_state_line(result['state'])}")

    @plugin.cli_command("mavlink arm", "Arm or disarm the vehicle",
                        arguments=(CliArgument("--disarm", "Disarm instead of arming", flag=True),
                                   CliArgument("--confirm", "Confirm arming", flag=True),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def mavlink_arm_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = MavlinkStore(ctx.services).arm(arm=not args.get("disarm"), confirm=bool(args.get("confirm")))
        except MavlinkError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ {_state_line(result['state'])}")

    @plugin.cli_command("mavlink mode", "Set mode",
                        arguments=(CliArgument("mode", "Mode name"),))
    def mavlink_mode_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = MavlinkStore(ctx.services).set_mode(mode=str(args.get("mode") or ""))
        except MavlinkError as exc:
            return _fail(exc)
        return CliResult(f"✓ {_state_line(result['state'])}")

    @plugin.cli_command("mavlink takeoff", "Take off (copter)",
                        arguments=(CliArgument("altitude", "Altitude metres", kind=float),
                                   CliArgument("--confirm", "Confirm takeoff", flag=True),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def mavlink_takeoff_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = MavlinkStore(ctx.services).takeoff(altitude_m=float(args.get("altitude") or 0),
                                                        confirm=bool(args.get("confirm")))
        except MavlinkError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ {_state_line(result['state'])}")

    @plugin.cli_command("mavlink goto", "Go to a position",
                        arguments=(CliArgument("lat", "Latitude", kind=float),
                                   CliArgument("lon", "Longitude", kind=float),
                                   CliArgument("--alt", "Altitude metres", kind=float, default=0.0),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def mavlink_goto_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = MavlinkStore(ctx.services).goto(lat=float(args.get("lat") or 0),
                                                     lon=float(args.get("lon") or 0),
                                                     alt_m=float(args.get("alt") or 0))
        except MavlinkError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ {_state_line(result['state'])}")

    @plugin.cli_command("mavlink drive", "Drive a rover",
                        arguments=(CliArgument("direction", "forward|back|left|right"),
                                   CliArgument("--speed", "Speed 0-1", kind=float, default=0.5),
                                   CliArgument("--duration", "Duration seconds", kind=float, default=1.0),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def mavlink_drive_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = MavlinkStore(ctx.services).drive(
                direction=str(args.get("direction") or ""), speed=float(args.get("speed") or 0.5),
                duration_s=float(args.get("duration") or 1.0))
        except MavlinkError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ moved {result['distance_m']} m · {_state_line(result['state'])}")

    @plugin.cli_command("mavlink rtl", "Return to home",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def mavlink_rtl_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = MavlinkStore(ctx.services).rtl()
        except MavlinkError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ {_state_line(result['state'])}")

    @plugin.cli_command("mavlink land", "Land (copter)",
                        arguments=(CliArgument("--confirm", "Confirm landing", flag=True),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def mavlink_land_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = MavlinkStore(ctx.services).land(confirm=bool(args.get("confirm")))
        except MavlinkError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ {_state_line(result['state'])}")

    @plugin.cli_command("mavlink commands", "Command log",
                        arguments=(CliArgument("--limit", "Max rows", kind=int),
                                   CliArgument("--json", "Machine-readable output", flag=True)))
    def mavlink_commands_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        rows = MavlinkStore(ctx.services).commands(
            limit=int(args["limit"]) if args.get("limit") is not None else 50)
        if args.get("json"):
            return CliResult(_json({"count": len(rows), "commands": rows}))
        if not rows:
            return CliResult("No commands.")
        return CliResult("\n".join(f"  #{c['id']} {iso(c['at'])} {c['name']} {c['args']}" for c in rows))
