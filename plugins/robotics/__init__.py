"""robotics for Eva — general robot registry with safety-gated control (sim-first)."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    AddParams,
    ArmParams,
    CommandParams,
    ConfigureParams,
    DisarmParams,
    EstopClearParams,
    EstopParams,
    MoveParams,
    RemoveParams,
    TelemetryParams,
)

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "robotics"


@plugin.tool(toolset=TOOLSET, emoji="🤖", summary="List registered robots")
def robot_list(ctx: ToolCall) -> object:
    """List every robot in the registry with kind, config, caps and safety state."""
    return _tools.robot_list(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="Registry counts and backend availability")
def robot_status(ctx: ToolCall) -> object:
    """Registry counts, e-stop count and backend availability (ros2 CLI present?,
    pyserial importable?; mavlink tools live in the separate mavlink plugin)."""
    return _tools.robot_status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="➕", summary="Register a robot")
def robot_add(ctx: ToolCall, args: AddParams) -> object:
    """Register a robot (kind sim/ros2/serial/ble/gpio/mavlink/other) with generic
    connection config (env-var references only, never secrets), optional caps and
    enabled/live flags. New robots start disarmed, live=false unless set true."""
    return _tools.robot_add(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="➖", summary="Remove a robot")
def robot_remove(ctx: ToolCall, args: RemoveParams) -> object:
    """Remove a robot and its recorded events from the registry."""
    return _tools.robot_remove(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="⚙️", summary="Patch a robot")
def robot_configure(ctx: ToolCall, args: ConfigureParams) -> object:
    """Patch caps/config/enabled/live (and name) on a registered robot. Config JSON
    shallow-merges (null deletes a key); clear_* flags remove a cap. Disabling disarms."""
    return _tools.robot_configure(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔌", summary="Arm a robot")
def robot_arm(ctx: ToolCall, args: ArmParams) -> object:
    """Arm a robot (requires confirm=true; blocked when e-stop is latched or the
    robot is disabled). Arming records local gate state; it transmits nothing in v1."""
    return _tools.robot_arm(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="⏏️", summary="Disarm a robot")
def robot_disarm(ctx: ToolCall, args: DisarmParams) -> object:
    """Disarm a robot. Always allowed once the robot exists."""
    return _tools.robot_disarm(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🚙", summary="Move a robot")
def robot_move(ctx: ToolCall, args: MoveParams) -> object:
    """Move an armed, enabled robot (requires confirm=true; blocked by a latched
    e-stop). Speed is clamped to caps.max_speed_mps (reported via clamped) and
    duration capped at 60 s. sim advances the stored pose; ros2/serial transmit
    only when live=true, else the intent is recorded as a dry run with zero
    backend calls. mavlink-kind robots are refused — use the mavlink_* tools."""
    return _tools.robot_move(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🎛️", summary="Run an allowlisted robot command")
def robot_command(ctx: ToolCall, args: CommandParams) -> object:
    """Run a named command from the per-kind allowlist (sim: ping/stop/move;
    ros2: publish_twist/publish_stop via the ros2 CLI argv-list; serial:
    ping/stop/move_json as JSON-lines over pyserial). Same confirm/live/caps
    gates as robot_move; unknown commands are rejected."""
    return _tools.robot_command(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🛑", summary="E-stop a robot (immediate, no confirm)")
def robot_estop(ctx: ToolCall, args: EstopParams) -> object:
    """Latch the e-stop immediately — no confirmation ever required. Disarms the
    robot and records the event. Blocks arming and motion until cleared."""
    return _tools.robot_estop(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="✅", summary="Clear a latched e-stop")
def robot_estop_clear(ctx: ToolCall, args: EstopClearParams) -> object:
    """Clear a latched e-stop (requires confirm=true). The robot stays disarmed
    and must be re-armed explicitly afterwards."""
    return _tools.robot_estop_clear(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📡", summary="Robot telemetry and recent outcomes")
def robot_telemetry(ctx: ToolCall, args: TelemetryParams) -> object:
    """Telemetry for a robot: sim returns the stored/synthetic pose; other kinds
    return last recorded command outcomes plus backend status. With echo=true a
    ros2 robot with a configured telemetry topic gets one hard-timeout echo
    (soft-fails honestly when the backend is absent)."""
    return _tools.robot_telemetry(ctx.services, args)
