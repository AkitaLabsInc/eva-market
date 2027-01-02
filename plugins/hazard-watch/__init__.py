"""Hazard Watch for Eva — keyless public hazard feeds (NWS, UK EA, USGS, ECCC GeoMet)."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    HazardAlertsParams,
    HazardFloodParams,
    HazardGlobalParams,
    HazardQuakesParams,
)

plugin = Plugin()
TOOLSET = "hazard-watch"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧭",
    summary="Hazard feeds status and configuration",
)
def hazard_status(ctx: ToolCall) -> object:
    """Configured keyless hazard feeds, collection names, settings and notes.

    Returns {ok, plugin, version, sources, settings, notes}. Makes no network request.
    Sources: NWS active alerts (US), Environment Agency flood warnings (England),
    USGS earthquakes (global) and ECCC GeoMet weather alerts + hydrometric stations
    (Canada; collection names weather-alerts and hydrometric-stations verified).
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="⚠️",
    summary="Active public hazard alerts for a point",
)
def hazard_alerts(ctx: ToolCall, args: HazardAlertsParams) -> object:
    """Active NWS (US) and/or ECCC GeoMet (Canada) weather/hazard alerts near a point.

    `lat`/`lon` are decimal degrees. `country` selects 'us' (api.weather.gov
    /alerts/active?point=lat,lon), 'ca' (api.weather.gc.ca GeoMet collection
    'weather-alerts' queried by a small bbox around the point) or 'all'/omitted
    (all enabled countries in settings). Non-actual NWS status entries and ended/test
    ECCC alerts are excluded and counted in `excluded_inactive`. ECCC severity is derived
    from alert_type (warning=severe, watch=moderate, advisory/statement=minor).

    Returns {ok, fetched_at, count, alerts, sources, errors, excluded_inactive, query,
    note}. Each alert is normalized to {source, id, title, severity (extreme|severe|
    moderate|minor|unknown), area, expires, url}. Deduplicated by (source, id) and
    ordered worst severity first. Partial upstream failures are reported in `errors`
    while other sources still return; ToolError only when every queried source fails.
    """
    return _tools.alerts(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌊",
    summary="Flood warnings and hydrometric stations near a point",
)
def hazard_flood(ctx: ToolCall, args: HazardFloodParams) -> object:
    """Flood warnings (UK) and hydrometric monitoring stations (Canada) near a point.

    `country` selects 'uk' (Environment Agency flood-monitoring id/floods with
    lat/long/dist), 'ca' (ECCC GeoMet collection 'hydrometric-stations' queried by
    bbox; monitoring stations, not warnings) or 'all'/omitted (enabled sources).
    EA 'Warning no longer in force' (severityLevel 4) and discontinued stations are
    excluded and counted in `excluded_inactive`.

    Returns {ok, fetched_at, count, floods, sources, errors, excluded_inactive, query,
    note}. Each item is {source, id, title, severity, area, expires, url, coords?};
    EA severity maps 1=severe, 2=moderate, 3=minor; hydrometric stations use
    severity 'unknown' and include Point coords when published.
    """
    return _tools.flood(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌋",
    summary="Recent earthquakes near a point from USGS",
)
def hazard_quakes(ctx: ToolCall, args: HazardQuakesParams) -> object:
    """Recent USGS earthquakes within a radius of a point.

    Queries the USGS FDSN event API (format=geojson, latitude, longitude,
    maxradiuskm, minmagnitude, starttime derived from `days`). `radius_km` 1-2000
    (default 100), `min_magnitude` 0-10 (default 2.5), `days` 1-90 (default 7).

    Returns {ok, fetched_at, count, quakes, sources, errors, query, note}. Each quake
    is normalized to {source, id, title, severity, area, expires (null), url, coords,
    magnitude}; severity is derived from magnitude (>=7 extreme, >=6 severe, >=4.5
    moderate, below minor; unknown when missing) and coords include lat/lon/depth_km
    when published.
    """
    return _tools.quakes(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌍",
    summary="Global disaster alerts from GDACS",
)
def hazard_global(ctx: ToolCall, args: HazardGlobalParams) -> object:
    """Global GDACS disaster alerts filtered by type, alert level and date window.

    Queries the GDACS SEARCH event list (GeoJSON FeatureCollection) for events in
    the last `days` days (1-30, default 7). `type` selects EQ (earthquake), TC
    (tropical cyclone), FL (flood), VO (volcano), WF (wildfire), DR (drought) or
    all (default). `min_alert` is Green, Orange or Red (default Orange) and
    includes that level and worse. `limit` caps results (1-25, default 25) and is
    enforced locally because GDACS may ignore the limit parameter.

    Returns {ok, fetched_at, count, alerts, sources, errors, query, note}. Each
    alert is normalized to {source: 'GDACS', id, title, severity (Red=extreme,
    Orange=severe, Green=moderate), area, expires (GDACS todate), url, coords?}
    deduplicated by (source, id) and ordered worst severity first. GDACS levels
    are model-derived global estimates; follow local emergency officials.
    """
    return _tools.global_alerts(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "HazardAlertsParams",
    "HazardFloodParams",
    "HazardGlobalParams",
    "HazardQuakesParams",
    "hazard_alerts",
    "hazard_flood",
    "hazard_global",
    "hazard_quakes",
    "hazard_status",
    "plugin",
]
