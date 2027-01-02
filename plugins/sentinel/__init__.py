"""Sentinel for Eva — source-agnostic events, zones, rules, incidents and notifications."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (EmitParams, EventsParams, IncidentsParams, NotificationsParams,
                    RulesParams, ZonesParams)

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "sentinel"


@plugin.tool(toolset=TOOLSET, emoji="🛰️", summary="Record a sentinel event")
def sentinel_emit(ctx: ToolCall, args: EmitParams) -> object:
    """Record an event from any source and evaluate active rules.

    The event is stored with `source`, `kind`, `summary`, `severity`, optional `zone`,
    `details` and timestamp. Active rules matching it may open an incident and queue
    notifications (returned as `rules_fired`, `incident_ids`, `notification_ids`).
    Identical `dedupe_key` repeats inside the dedupe window collapse into the first event
    (`deduplicated: true`).
    """
    return _tools.emit(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📜", summary="Query sentinel events")
def sentinel_events(ctx: ToolCall, args: EventsParams) -> object:
    """Query stored events by time range, source, kind, zone, severity or text."""
    return _tools.events(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🗺️", summary="Manage sentinel zones")
def sentinel_zones(ctx: ToolCall, args: ZonesParams) -> object:
    """List/get/add/remove zones or find zones containing a lat/lon point.

    Zones are circles (`lat`, `lon`, `radius_m`), polygons (`points` as [lat, lon] pairs) or
    simple tags. `action='match'` returns every geometric zone containing the point.
    """
    return _tools.zones(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="⚙️", summary="Manage sentinel rules")
def sentinel_rules(ctx: ToolCall, args: RulesParams) -> object:
    """List/get/add/remove/enable/disable event rules.

    `match` supports sources, kinds (glob patterns), zones, severities/min_severity,
    text_any and details. `actions` can raise an incident (`incident`: {title, severity,
    tags, notes}) and queue notifications (`notify`: [{channel, to, subject, body}]).
    Templates may use {source}, {kind}, {severity}, {zone}, {summary}, {at} and detail keys.
    """
    return _tools.rules(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🚨", summary="Manage sentinel incidents")
def sentinel_incidents(ctx: ToolCall, args: IncidentsParams) -> object:
    """List, view, open, update or resolve incidents and their linked event timeline."""
    return _tools.incidents(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📨", summary="List or ack sentinel notifications")
def sentinel_notifications(ctx: ToolCall, args: NotificationsParams) -> object:
    """List queued/acked notifications for transports, or acknowledge them."""
    return _tools.notifications(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="Sentinel status")
def sentinel_status(ctx: ToolCall) -> object:
    """Counts of events, incidents, zones, rules and queued notifications plus the DB path."""
    return _tools.status(ctx.services)
