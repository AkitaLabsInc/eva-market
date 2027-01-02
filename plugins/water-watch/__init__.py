"""Water Watch for Eva — keyless USGS, ECCC and NOAA NDBC water observations."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import GaugeParams, MarineParams, NearbyParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "water-watch"


@plugin.tool(toolset=TOOLSET, emoji="🌊", summary="Water Watch sources and caveats")
def water_status(ctx: ToolCall) -> object:
    """Verified sources, USGS parameter codes and units, limits, NDBC format note and data caveats."""
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📏", summary="Latest gauge reading")
def water_gauge(ctx: ToolCall, args: GaugeParams) -> object:
    """Latest normalized values for one USGS site (00060 cfs / 00065 ft) or ECCC station (m / m3/s)."""
    return _tools.gauge(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📍", summary="Find nearby water gauges")
def water_nearby(ctx: ToolCall, args: NearbyParams) -> object:
    """Find USGS and/or ECCC gauges within radius_km (<=100) of lat/lon with latest values where available."""
    return _tools.nearby(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="⚓", summary="Latest NDBC marine observation")
def water_marine(ctx: ToolCall, args: MarineParams) -> object:
    """Latest NOAA NDBC buoy observation: wind, gust, waves, period, pressure, air/water temperature."""
    return _tools.marine(ctx.services, args)
