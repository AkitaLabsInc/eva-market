"""MAVLink Vehicle Control for Eva — PX4, ArduPilot and ArduRover (simulator-first, guarded)."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import ArmParams, CommandsParams, DriveParams, GotoParams, LandParams, ModeParams, TakeoffParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "mavlink"


@plugin.tool(toolset=TOOLSET, emoji="🛩️", summary="Vehicle status and limits")
def mavlink_status(ctx: ToolCall) -> object:
    """Transport, vehicle state (armed/mode/position/battery) and safety limits."""
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🔌", summary="Arm or disarm the vehicle")
def mavlink_arm(ctx: ToolCall, args: ArmParams) -> object:
    """Arm (requires confirm=true) or disarm the vehicle; arming is blocked below battery failsafe."""
    return _tools.arm(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🎛️", summary="Set flight or drive mode")
def mavlink_set_mode(ctx: ToolCall, args: ModeParams) -> object:
    """Set a vehicle-appropriate mode (copter: GUIDED/LOITER/RTL/...; rover: MANUAL/HOLD/GUIDED/...)."""
    return _tools.set_mode(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🛫", summary="Take off (copter)")
def mavlink_takeoff(ctx: ToolCall, args: TakeoffParams) -> object:
    """Take off to altitude_m (requires armed, GUIDED, confirm=true and altitude cap)."""
    return _tools.takeoff(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📍", summary="Go to a position")
def mavlink_goto(ctx: ToolCall, args: GotoParams) -> object:
    """Move to lat/lon/alt in GUIDED mode; enforces altitude cap and geofence radius."""
    return _tools.goto(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🚙", summary="Drive a rover")
def mavlink_drive(ctx: ToolCall, args: DriveParams) -> object:
    """Drive a rover forward/back/left/right at speed for duration_s (armed, MANUAL/STEERING/GUIDED)."""
    return _tools.drive(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🏠", summary="Return to home")
def mavlink_rtl(ctx: ToolCall) -> object:
    """Switch to RTL mode and return the simulated vehicle to home."""
    return _tools.rtl(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🛬", summary="Land (copter)")
def mavlink_land(ctx: ToolCall, args: LandParams) -> object:
    """Land and disarm a copter (requires confirm=true)."""
    return _tools.land(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🧾", summary="Command log")
def mavlink_commands(ctx: ToolCall, args: CommandsParams) -> object:
    """Recent vehicle commands with arguments, results and timestamps."""
    return _tools.commands(ctx.services, args)
