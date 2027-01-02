"""Local IoT for Eva — registry-only control of Tasmota, Shelly and WLED LAN devices."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    BrightnessParams,
    ColorParams,
    DeviceParams,
    DevicesParams,
    PowerParams,
)

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "local-iot"


@plugin.tool(toolset=TOOLSET, emoji="🏠", summary="Local IoT status and safety policy")
def iot_status(ctx: ToolCall) -> object:
    """Configured device count/ids/kinds, timeout, dry-run and private-network policy."""
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="List configured local IoT devices")
def iot_devices(ctx: ToolCall, args: DevicesParams) -> object:
    """List registry devices; with probe=true read each device's state (errors isolated)."""
    return _tools.devices(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Read one local device's state")
def iot_state(ctx: ToolCall, args: DeviceParams) -> object:
    """Normalized power/brightness/color/effect for one registry device id."""
    return _tools.state(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔌", summary="Turn a local device on or off")
def iot_power(ctx: ToolCall, args: PowerParams) -> object:
    """State-changing: set power on/off for one registry device id."""
    return _tools.power(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="💡", summary="Set local device brightness")
def iot_brightness(ctx: ToolCall, args: BrightnessParams) -> object:
    """State-changing: set brightness 0-100 (Tasmota Dimmer, Shelly Light, WLED bri)."""
    return _tools.brightness(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🎨", summary="Set WLED color and optional effect")
def iot_color(ctx: ToolCall, args: ColorParams) -> object:
    """State-changing: set RGB color (and optional effect id) on a WLED device."""
    return _tools.color(ctx.services, args)
