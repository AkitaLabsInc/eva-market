"""Storm Belt for Eva — NOAA/NHC tropical cyclone monitoring (keyless public feeds)."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    StormActiveParams,
    StormAlertsParams,
    StormOutlookParams,
    StormTrackParams,
)

plugin = Plugin()
TOOLSET = "storm-belt"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌀",
    summary="Storm feeds status, active count and season",
)
def storm_status(ctx: ToolCall) -> object:
    """NHC/NOAA feed status, active tropical cyclone count, data freshness and season note.

    Fetches NHC CurrentStorms.json (https://www.nhc.noaa.gov/CurrentStorms.json) and,
    best-effort, the Atlantic GIS RSS feed (https://www.nhc.noaa.gov/gis-at.xml) for
    its pubDate. Returns {ok, plugin, version, fetched_at, active_count,
    active_by_basin, active_storms, data_freshness, season, season_note, feeds,
    settings, errors, notes}. An empty active list is normal off-season (Atlantic
    Jun 1-Nov 30; Eastern Pacific May 15-Nov 30; Central Pacific Jun 1-Nov 30).
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌪️",
    summary="Active NHC tropical cyclones by basin",
)
def storm_active(ctx: ToolCall, args: StormActiveParams) -> object:
    """Active tropical cyclones currently listed in NHC CurrentStorms.json.

    `basin` optionally filters to 'atlantic', 'east_pacific' or 'central_pacific';
    omit it for all basins. Returns {ok, fetched_at, basin, count, total_active,
    storms, season, source, note}. Each storm is normalized to {id, name, basin,
    bin_number, classification, classification_name, intensity_kt, pressure_mb,
    movement ({direction_deg, direction, speed_mph, text} or null), position ({lat,
    lon, label} or null), advisory_time, last_update, public_advisory_url,
    forecast_advisory_url, discussion_url, wind_probabilities_url, graphics_url,
    forecast_track ({adv_num, issuance, zip_url, kmz_url} or null), track_cone}.
    Movement speed is miles per hour as published by NHC. Off-season empty results
    are normal; no coordinates are invented.
    """
    return _tools.active(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📍",
    summary="Forecast track points for an active storm",
)
def storm_track(ctx: ToolCall, args: StormTrackParams) -> object:
    """Forecast track points for an active storm, resolved by id or name.

    Looks up the storm in CurrentStorms.json and fetches the forecast-track KMZ
    named by forecastTrack.kmzFile (NHC HTTPS hosts only). Parses the KML Point
    placemarks into forecast points {hour, valid_at, lat, lon, max_wind_kt,
    wind_gust_kt}. Returns {ok, fetched_at, query, storm, links, disclosure,
    track_available, point_count, forecast_points, kmz_url, zip_url, advisory,
    track_cone, meta, message?}. valid_at is NHC's local-time label as printed, not
    converted to UTC. If CurrentStorms lists no KMZ, returns track_available false
    with message and links instead of inventing coordinates. ToolError if no storms
    are active, the name/id is not found, or the upstream KMZ cannot be parsed.
    """
    return _tools.track(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗺️",
    summary="NHC Tropical Weather Outlook text",
)
def storm_outlook(ctx: ToolCall, args: StormOutlookParams) -> object:
    """Official NHC Tropical Weather Outlook text for a basin.

    `basin` is 'atlantic' (MIATWOAT, default), 'east_pacific' (MIATWOEP) or
    'central_pacific' (HFOTWOCP). Fetches the fixed NHC text-product page and
    extracts the <pre> product text. Returns {ok, basin, product, source_url,
    fetched_at, wmo_header, awips_id, headline, office, scope, issued_text,
    issued_date, off_season, text, note}. Off-season pages may show the last
    scheduled outlook or a Special Tropical Weather Outlook; check issued_text.
    """
    return _tools.outlook(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="⚠️",
    summary="NWS tropical watches and warnings",
)
def storm_alerts(ctx: ToolCall, args: StormAlertsParams) -> object:
    """Active US NWS tropical cyclone watches/warnings by state or point.

    Provide `state` (two-letter US state/territory code, e.g. 'FL') OR both `lat`
    and `lon`. Queries api.weather.gov/alerts/active once and filters to Hurricane,
    Tropical Storm and Storm Surge Watches/Warnings. Returns {ok, fetched_at,
    count, alerts, sources, errors, excluded_inactive, ignored_non_tropical,
    query, note}. Each alert is normalized to {id, event, severity, headline, area,
    issued, expires, url}. US-only; general hazards are covered by hazard-watch.
    """
    return _tools.alerts(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "StormActiveParams",
    "StormAlertsParams",
    "StormOutlookParams",
    "StormTrackParams",
    "plugin",
    "storm_active",
    "storm_alerts",
    "storm_outlook",
    "storm_status",
    "storm_track",
]
