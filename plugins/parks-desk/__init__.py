"""Parks Desk for Eva — US and Canadian public-lands planner.

Tools (toolset ``parks-desk``):
- ``parks_status``       providers, key configuration, limits and attribution (no network)
- ``parks_search``       NPS parks and Recreation.gov RIDB recreation areas; Parks Canada links
- ``parks_detail``       NPS park detail or RIDB recreation area/facility detail
- ``parks_alerts``       NPS alerts by state or park code; Parks Canada link-only note
- ``parks_campgrounds``  NPS campgrounds and RIDB campground-like facilities; Parks Canada links

NPS (nps_api_key / NPS_API_KEY) and RIDB (ridb_api_key / RIDB_API_KEY) need
free API keys; Parks Canada is a link-only registry because no clean official
park/campground dataset was verified. HTTPS only, fixed base URLs, timeouts,
urlencode, 4 MB body cap; keys are never echoed. No telemetry or subprocesses.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from .tools import (
    AlertsParams,
    CampgroundsParams,
    DetailParams,
    SearchParams,
    handle_alerts,
    handle_campgrounds,
    handle_detail,
    handle_search,
    handle_status,
)

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "parks-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏞️",
    summary="Parks Desk providers, keys, limits and attribution",
)
def parks_status(ctx: ToolCall) -> object:
    """Summarize parks-desk providers, key configuration, limits and attribution.

    No network request. Returns {ok, plugin, version, providers, timeout_seconds,
    limits, attribution, verified, verified_notes, notes}. providers.nps and
    providers.ridb report configured/key_source (never the key itself);
    providers.parks_canada reports link_only=true with the official links and the
    CKAN verification note.
    """
    return handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Search US parks/recreation areas or Parks Canada links",
)
def parks_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search NPS parks and Recreation.gov RIDB recreation areas, or Parks Canada links.

    `country='us'` (default) queries configured US providers. `source` is
    'all' (default; every configured provider), 'nps' or 'ridb'. `state` is an
    optional 2-letter US code; `query` is optional. `limit` is 1-25 (default 10).
    Missing key for an explicitly selected source, or for 'all' when neither
    provider is configured, returns a missing_key tool error. With
    `country='ca'`, returns link-only Parks Canada registry entries for
    pc.gc.ca/en/pn-np and reservation.pc.gc.ca (no park dataset is fabricated).

    Returns {ok, country, source, query, state, limit, count, results, providers,
    fetched_at, attribution, notes}. Each result is {source, id, name, type,
    state, country, description_short, url, lat, lon} (NPS rows add park_code).
    """
    return handle_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📍",
    summary="NPS park or RIDB recreation area/facility detail",
)
def parks_detail(ctx: ToolCall, args: DetailParams) -> object:
    """Fetch normalized details for an NPS park or a Recreation.gov RIDB record.

    `source='nps'` expects `id` to be an NPS parkCode such as 'yose' (the
    /parks/{id} path is not available; the plugin uses /parks?parkCode=).
    `source='ridb'` accepts a numeric RIDB recreation area id or facility id; the
    plugin tries /recareas/{id} first and falls back to /facilities/{id}, both with
    full=true. A missing key returns a missing_key tool error; an unknown id
    returns not_found.

    Returns {ok, source, id, name, type, state, country, description, hours, fees,
    contact, activities, url, lat, lon, fetched_at, attribution} plus extras
    (park_code/topics for NPS; facility_type/park/reservation_url for RIDB
    facilities). RIDB does not publish structured hours in the verified schema,
    so hours is null for RIDB.
    """
    return handle_detail(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="⚠️",
    summary="NPS alerts by state or park code",
)
def parks_alerts(ctx: ToolCall, args: AlertsParams) -> object:
    """Fetch NPS alerts for a US state or park code (or report Parks Canada link-only).

    For `country='us'` (default), provide `state` (2-letter code) or `park_code`
    (e.g. 'yose'); at least one is required. `limit` is 1-25 (default 10). Requires
    the NPS key (missing_key tool error if unset). `country='ca'` returns
    link_only=true with official Parks Canada links and makes no network request.

    Returns {ok, country, source, state, park_code, limit, count, total, alerts,
    fetched_at, attribution, notes}; each alert is {park_code, title, category,
    description_short, url, id?}.
    """
    return handle_alerts(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="⛺",
    summary="Search NPS and RIDB campgrounds (or Parks Canada links)",
)
def parks_campgrounds(ctx: ToolCall, args: CampgroundsParams) -> object:
    """Search NPS campgrounds and RIDB campground-like facilities.

    `country='us'` (default) queries configured providers; `source` is 'all'
    (default), 'nps' or 'ridb'; `query` and `state` (2-letter US code) are
    optional; `limit` is 1-25 (default 10). RIDB has no campground-only parameter
    in the verified schema, so facilities are filtered locally to
    FacilityTypeDescription/name containing 'camp' over up to 50 rows per query.
    Missing keys follow the same rules as parks_search. `country='ca'` returns
    link_only=true with official Parks Canada links.

    Returns {ok, country, source, query, state, limit, count, campgrounds,
    providers, fetched_at, attribution, notes}. Each campground is {source, id,
    name, park, state, country, url, reservation_url, sites, amenities_short,
    lat, lon} (RIDB rows add facility_type).
    """
    return handle_campgrounds(ctx.services, args)


__all__ = [
    "AlertsParams",
    "CampgroundsParams",
    "DetailParams",
    "SearchParams",
    "TOOLSET",
    "parks_alerts",
    "parks_campgrounds",
    "parks_detail",
    "parks_search",
    "parks_status",
    "plugin",
]
