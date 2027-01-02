"""ER Wait for Eva — Canadian emergency-room wait times and closures."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import ClosuresParams, HospitalsParams, NowParams

plugin = Plugin()
TOOLSET = "er-wait"


@plugin.tool(toolset=TOOLSET, emoji="🚑", summary="ER wait sources, coverage and disclaimers")
def er_status(ctx: ToolCall) -> object:
    """Report verified ER wait-time sources, coverage, key state and disclaimers.

    No network. Returns {ok, plugin, version, keyless, sources: {ahs, erstat,
    ontario_health}, coverage, limits, settings, timeout_seconds,
    cache_ttl_seconds, attribution, disclaimers, notes}.

    Alberta Health Services (AHS) is the official keyless Alberta feed. ERstat
    is a third-party public API: its free key covers closures/coverage, while
    live per-hospital waits need a research or commercial key (keyless probes on
    2027-01-02 returned HTTP 401 for closures/coverage and HTTP 403 for waits).
    Ontario Health's time-spent page is link-only and not scraped. Not medical
    advice — call 911 in an emergency (811 for health advice in Canada).
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🏥", summary="List ER facilities and wait times")
def er_hospitals(ctx: ToolCall, args: HospitalsParams) -> object:
    """List Canadian emergency rooms with normalized wait times and status.

    `province` is an optional two-letter code or name; `lat`/`lon` plus optional
    `radius_km` (1-100) add client-side haversine distance sorting/filtering;
    `limit` is 1-25 (default 25). Returns {ok, province, location, radius_km,
    limit, total, count, results, partial, errors, sources, attribution,
    disclaimers, notes, retrieved_at}. Each result is {province,
    facility_name, city, lat, lon, distance_km, wait_minutes, status, category,
    basis, notes, updated, source, source_url}.

    Without an ERstat key only the official AHS feed is available (Alberta) and
    `partial` is true with a note; provinces outside Alberta raise a ToolError
    (`erstat_key_missing`). Missing waits are null with a note — never invented.
    ERstat rows expose `basis` (live|predicted|typical|closed|none) so modelled
    numbers are never presented as live readings. AHS rows use category
    Emergency or Urgent Care. Not medical advice — call 911 in an emergency.
    """
    return _tools.hospitals(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📍", summary="Open ERs near a location")
def er_now(ctx: ToolCall, args: NowParams) -> object:
    """Find open ERs within a radius of a latitude/longitude, sorted by distance.

    `lat` and `lon` are required decimal degrees (a missing/invalid location is a
    ToolError `invalid_location`); `radius_km` is 1-100 (default 50); `province`
    optionally restricts results; `limit` caps each list at 1-25 (default 25).
    Returns {ok, location, radius_km, province, limit, count, total, results,
    closures, closure_count, closure_total, partial, errors, sources,
    attribution, disclaimers, notes, retrieved_at}. `results` holds non-closure
    ERs sorted by distance then wait; `closures` holds closed/disruption rows
    separately. AHS Urgent Care rows (urgent-care centres, not full ERs) are
    excluded from `results` (use er_hospitals to list them). If no wait-time
    source is available a ToolError (`source_unavailable`) is returned. Not
    medical advice — call 911.
    """
    return _tools.now(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🚧", summary="Current ER closures and disruptions")
def er_closures(ctx: ToolCall, args: ClosuresParams) -> object:
    """List current Canadian ER closures and service disruptions (ERstat).

    `province` is optional; `limit` is 1-50 (default 50). Returns {ok, province,
    limit, total, count, results, partial, errors, attribution, disclaimers,
    notes, retrieved_at, generated_at}. Each result is {facility_name, province,
    city, status (closed|disruption), details, updated, expected_reopen, source,
    source_url}. Requires an ERstat API key (free key covers /closures): a
    missing or rejected key returns a ToolError with reason `erstat_key_missing`,
    `erstat_key_invalid` or `erstat_key_insufficient`. ERstat is third-party and
    may lag — call the facility or 911 in an emergency.
    """
    return _tools.closures(ctx.services, args)


_cli.register(plugin)

__all__ = [
    "TOOLSET",
    "ClosuresParams",
    "HospitalsParams",
    "NowParams",
    "er_closures",
    "er_hospitals",
    "er_now",
    "er_status",
    "plugin",
]
