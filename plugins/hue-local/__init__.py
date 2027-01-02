"""Hue Local for Eva — private-network-only control of Philips Hue lights (v1 LAN API)."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import ControlParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "hue-local"


@plugin.tool(toolset=TOOLSET, emoji="💡", summary="Hue Local status and guard policy")
def hue_status(ctx: ToolCall) -> object:
    """Bridge configured state, private-network guard, timeout, dry_run and discovery note (username never shown)."""
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="List Hue lights")
def hue_lights(ctx: ToolCall) -> object:
    """List normalized lights: id, name, on, brightness_pct, reachable, type, model."""
    return _tools.lights(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🎛️", summary="Control a Hue light")
def hue_control(ctx: ToolCall, args: ControlParams) -> object:
    """State-changing: set on, brightness 0-100, rgb [r,g,b] or color_temp_kelvin (one or more), then re-read the light."""
    return _tools.control(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🗂️", summary="List Hue groups")
def hue_groups(ctx: ToolCall) -> object:
    """List normalized groups: id, name, lights, on, brightness_pct."""
    return _tools.groups(ctx.services)
