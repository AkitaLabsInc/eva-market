"""Fire Watch for Eva — active wildfires (NIFC WFIGS, BC Wildfire) and NASA FIRMS hotspots."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import FireActiveParams, FireFirmsParams

plugin = Plugin()
TOOLSET = "fire-watch"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔥",
    summary="Fire source status, keys and limits",
)
def fire_status(ctx: ToolCall) -> object:
    """Fire-watch source configuration, verification notes and limits.

    Offline metadata (no network call): NIFC WFIGS incident layer (keyless),
    BC Wildfire Service WFS layer (keyless), and NASA FIRMS area CSV (requires
    a free MAP_KEY from https://firms.modaps.eosdis.nasa.gov/api/map_key/ set
    as `firms_map_key` or env `FIRMS_MAP_KEY`; status shows only
    configured/key_source, never the key). Includes verified-live notes from
    2027-01-02, limits (fire_active limit<=50, FIRMS days<=5, detections
    limit<=200, radius<=1000 km) and informational-only caveats.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗺️",
    summary="Active wildfires from NIFC/BC and FIRMS hotspots",
)
def fire_active(ctx: ToolCall, args: FireActiveParams) -> object:
    """Current wildfires from NIFC WFIGS and BC Wildfire Service, optionally FIRMS.

    `source` is 'nifc', 'bc', 'nasa' or 'all' (default). NIFC queries current
    WFIGS incident locations where IncidentTypeCategory='WF' (prescribed RX
    excluded); BC queries DataBC WFS PROT_CURRENT_FIRE_PNTS_SP with
    FIRE_STATUS<>'Out'. With `lat` and `lon` (radius_km 1-1000, default 50),
    results are filtered by great-circle distance and NASA FIRMS (24h
    VIIRS_SNPP_NRT) is included when a MAP_KEY is configured and the location
    is given; without a location or key NASA is listed in `skipped` for
    source='all'. `limit` is 1-50 (default 50), newest discovered first.
    Returns {ok, fetched_at, source, sources_requested, sources_succeeded,
    count, total_before_limit, by_source, fires, errors, skipped, source_meta,
    query, attribution, note}. Each fire: {source, kind ('incident' or
    'satellite_detection'), id, name, lat, lon, brightness, confidence, frp,
    area_acres, area_ha, containment_percent, status, status_derived,
    discovered_at, updated_at, url, ...}. NIFC publishes acres and BC
    hectares; the other unit is derived. Satellite detections are hotspots,
    not official perimeters. ToolError if no requested source succeeds or a
    single source fails (e.g. source='nasa' without key/location).
    """
    return _tools.active(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🛰️",
    summary="NASA FIRMS satellite hotspot detections",
)
def fire_firms(ctx: ToolCall, args: FireFirmsParams) -> object:
    """NASA FIRMS active fire detections (VIIRS_SNPP_NRT or MODIS_NRT) via area CSV.

    Requires a free MAP_KEY from https://firms.modaps.eosdis.nasa.gov/api/map_key/
    set as `firms_map_key` or env `FIRMS_MAP_KEY`; without one returns a
    ToolError (reason 'missing_key'). Provide `bbox` as
    'west,south,east,north' OR `lat`/`lon` (with optional radius_km 1-1000,
    default 50), not both. `days` is 1-5 (default 1); `limit` is 1-200 (default
    100), newest acquisition first. Returns {ok, fetched_at, source 'nasa',
    dataset, count, total_detections, limit, truncated, detections, query,
    source_meta, source_url, attribution, note}. Each detection: {source,
    kind 'satellite_detection', id, name, lat, lon, brightness (K),
    confidence (VIIRS L/N/H or MODIS 0-100), frp (MW), area_acres, area_ha,
    containment_percent, status, discovered_at (UTC), updated_at, url,
    dataset, satellite, instrument, daynight}. Satellite detections are
    thermal hotspots, not official fire perimeters or evacuation information.
    The country endpoint is not available per FIRMS docs, so bbox or lat/lon
    is required. ToolError on missing/invalid key, bad bbox/days or upstream
    failure; the key is never echoed.
    """
    return _tools.firms(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "FireActiveParams",
    "FireFirmsParams",
    "TOOLSET",
    "fire_active",
    "fire_firms",
    "fire_status",
    "plugin",
]
