"""Ontario Campsites for Eva — read-only Ontario Parks campsite availability lookup."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .store import TOOLSET
from .tools import AvailabilityParams, ParksParams

plugin = Plugin()
_cli.register(plugin)


@plugin.tool(toolset=TOOLSET, emoji="🏕️", summary="Ontario Parks campsite lookup status")
def campsites_status(ctx: ToolCall) -> object:
    """API host and verification state, cached map-tree age, rules notes and read-only safety."""
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🗺️", summary="List Ontario Parks parks and campground maps")
def campsites_parks(ctx: ToolCall, args: ParksParams) -> object:
    """List Ontario Parks parks/campground maps from the cached map tree, filterable by region or name."""
    return _tools.parks(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📅", summary="Check Ontario Parks campsite availability")
def campsites_availability(ctx: ToolCall, args: AvailabilityParams) -> object:
    """Check read-only campsite availability for a park map and date range; returns official booking links."""
    return _tools.availability(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="Ontario Parks reservation rules")
def campsites_rules(ctx: ToolCall) -> object:
    """Reservation rules from the official Ontario Parks page (with a stored concise fallback)."""
    return _tools.rules(ctx.services)
