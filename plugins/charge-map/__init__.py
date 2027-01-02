"""Charge Map for Eva — EV charging station lookup via the OpenChargeMap API v3."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import DetailParams, NearbyParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "charge-map"


@plugin.tool(toolset=TOOLSET, emoji="🔌", summary="Charge Map status and limits")
def charge_status(ctx: ToolCall) -> object:
    """OpenChargeMap API key configuration, endpoint, limits and notes."""
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🔍", summary="Find EV chargers nearby")
def charge_nearby(ctx: ToolCall, args: NearbyParams) -> object:
    """Find EV charging stations within a radius of a latitude/longitude."""
    return _tools.nearby(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="EV charger station details")
def charge_detail(ctx: ToolCall, args: DetailParams) -> object:
    """Fetch one OpenChargeMap POI (charging station) by its OCM id."""
    return _tools.detail(ctx.services, args)
