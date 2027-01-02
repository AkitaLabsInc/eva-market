"""Dining Inspections for Eva — NYC and Chicago restaurant health inspections from open data.

Tools (toolset ``dining-inspections``):
- ``dining_status``   sources, verification notes, update lag and caveats (optional probe)
- ``dining_search``   search restaurants by name or address in NYC or Chicago
- ``dining_detail``   recent inspections and normalized violations for one establishment
- ``dining_recent``   latest inspections per establishment for a city

No API key is required. HTTP is HTTPS-only with fixed allowlisted Socrata hosts, timeout
and 8 MB body caps; no cache, telemetry or subprocess is used.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from .tools import (
    DetailParams,
    RecentParams,
    SearchParams,
    StatusParams,
    handle_detail,
    handle_recent,
    handle_search,
    handle_status,
)

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "dining-inspections"


@plugin.tool(toolset=TOOLSET, emoji="🍽️", summary="Dining inspection sources and caveats")
def dining_status(ctx: ToolCall, args: StatusParams) -> object:
    """Report supported cities (NYC, Chicago), dataset ids, verification notes, update lag and caveats.

    Without `probe` this is local only: source URLs, dataset ids, fields, observed latest
    inspection dates at verification time, update-lag notes and caveats. With `probe: true`
    it fetches the single latest row from each city's Socrata endpoint and returns
    {probe: {nyc: {reachable, latest_inspection_date?, error?}, chicago: {...}}}. Probe
    failures are reported, not raised.

    Inspection results are historical snapshots of a single visit and are not a guarantee
    of current food safety; violations and grades may be corrected or adjudicated later.
    """
    return handle_status(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔍", summary="Search restaurants by name or address")
def dining_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search NYC or Chicago restaurant inspection data by name or address substring.

    `city` is 'nyc' or 'chicago'. `query` is matched case-insensitively against the
    restaurant name and address fields (SoQL upper(...) LIKE upper('%...%'), single quotes
    escaped; %, _ and \\ are rejected). `limit` is 1-25 (default 10).

    Returns {ok, city, query, count, matched, limit, truncated, results, source,
    source_url, fetched_at, notes}. Each result is one establishment's latest inspection:
    {city, id, name, address, cuisine (NYC), facility_type (Chicago), inspection_date
    (YYYY-MM-DD), inspection_type, result, grade (NYC), score (NYC), critical,
    violation_count, latitude, longitude, url}. NYC id is the CAMIS number; Chicago id is
    the license number (null for a few rows without one). Missing grades, scores and
    coordinates are null. `critical` is true when the latest inspection has a critical
    violation (NYC critical_flag Critical) or Chicago PRIORITY VIOLATION marker, false
    when violations are explicitly non-critical, null when no violation was recorded.
    """
    return handle_search(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🧾", summary="Recent inspections and violations for one establishment")
def dining_detail(ctx: ToolCall, args: DetailParams) -> object:
    """Return recent inspections and normalized violations for one NYC or Chicago establishment.

    `city` is 'nyc' or 'chicago'. `id` is the NYC CAMIS number or the Chicago license
    number (digits only). `limit` caps returned inspections (1-20, default 5).

    Returns {ok, city, id, name, address, cuisine/facility_type, latitude, longitude, url,
    inspections, count, truncated, source, source_url, fetched_at, notes}. Each inspection
    has {date, type, result, grade, score, violations, violation_count,
    critical_violations, ...} where violations are {code, description, critical} entries
    (Chicago entries also carry classification when a PRIORITY VIOLATION, PRIORITY
    FOUNDATION VIOLATION or CORE VIOLATION marker is present). NYC rows are grouped into
    inspections and deduplicated; Chicago violations are parsed from the numbered text
    blob. Violation lists are capped at 50 entries per inspection (violations_truncated).
    Unknown establishments return a not_found tool error.
    """
    return handle_detail(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🕒", summary="Latest restaurant inspections by city")
def dining_recent(ctx: ToolCall, args: RecentParams) -> object:
    """Return the latest inspection per establishment for NYC or Chicago.

    `city` is 'nyc' or 'chicago'; `limit` is 1-25 (default 10). Returns {ok, city, count,
    matched, limit, truncated, results, source, source_url, fetched_at, notes} with the
    same result item shape as dining_search (one row per establishment, latest inspection
    first). When the underlying fetch cap is reached, rows whose latest inspection falls on
    the oldest fetched date are flagged partial=true because their violation counts may be
    incomplete.
    """
    return handle_recent(ctx.services, args)


__all__ = [
    "DetailParams",
    "RecentParams",
    "SearchParams",
    "StatusParams",
    "TOOLSET",
    "dining_detail",
    "dining_recent",
    "dining_search",
    "dining_status",
    "plugin",
]
