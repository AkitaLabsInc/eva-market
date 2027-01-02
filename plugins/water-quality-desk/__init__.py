"""Water Quality Desk for Eva — EPA/USGS Water Quality Portal stations and results."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import ResultsParams, SearchParams, StationsParams

plugin = Plugin()
TOOLSET = "water-quality-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="💧",
    summary="WQP source, coverage, limits and caveats",
)
def water_quality_status(ctx: ToolCall) -> object:
    """Water Quality Portal (WQP) source, coverage, limits and caveats (no network).

    Returns {ok, plugin, version, verified_at, checked_at, coverage, sources,
    limits, settings, caveats, disclaimers}. Verified 2027-01-02:
    - wqp: keyless EPA/USGS Water Quality Portal. WQP JSON downloads are retired
      (mimeType=json -> HTTP 406). Station/search returns GeoJSON with
      mimeType=geojson&zip=no; Result/search returns a 63-column CSV with
      mimeType=csv&zip=no&sorted=no. Legacy WQP serves WQX 2.2 profiles and omits
      USGS data added after 2024-03-11 (WQX 3.0 beta at waterqualitydata.us/beta).
    - usgs_ogc: USGS Water Data OGC API (40 collections) has no discrete
      water-quality chemistry results collection; not used.
    - wqx3_beta: link-only.
    WQP aggregates EPA, USGS and 400+ contributors; volunteer/agency data are often
    unscreened, sampling dates vary, and results are not drinking-water compliance —
    official advisories always prevail.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Nearby WQP stations and recent matching results",
)
def wq_search(ctx: ToolCall, args: SearchParams) -> object:
    """Find WQP monitoring stations near a point, optionally with recent results.

    Converts `lat`, `lon`, `radius_m` (1-25000, default 5000) to a small WQP bBox,
    queries Station/search with mimeType=geojson&zip=no, then filters with a Haversine
    distance and sorts nearest first. Optional `characteristic` filters stations that
    measured it; when provided, the nearest up to 3 stations are also queried with
    Result/search (CSV) for that characteristic and the newest matches are returned.

    Returns {ok, fetched_at, source, query, station_count, retrieved, total_in_radius,
    truncated, stations, result_count, result_retrieved, result_truncated, results,
    result_query?, result_error?, note}. Station items: {site_id, name, organization,
    organization_name, lat, lon, county, state, url, type, provider, result_count,
    activity_count, distance_km}. Result items: {site_id, date, characteristic, value,
    unit, result_status, organization, provider, fraction, media, activity_type,
    detection_condition, qualifier, url}. Values/units are as reported; data may be
    unscreened volunteer/agency data; official advisories prevail.
    """
    return _tools.search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📍",
    summary="WQP monitoring stations near a point",
)
def wq_stations(ctx: ToolCall, args: StationsParams) -> object:
    """WQP monitoring stations within a radius of lat/lon, nearest first.

    `lat` (-90..90), `lon` (-180..180), `radius_m` 1-25000 (default 5000),
    optional `characteristic` (Station/search characteristicName filter) and `limit`
    (1-25, default 10). Converts the radius to a small WQP bBox, calls
    /data/Station/search with mimeType=geojson&zip=no, filters by Haversine distance
    and returns {ok, fetched_at, source, query, count, retrieved, total_in_radius,
    truncated, stations, note}. Each station: {site_id, name, organization,
    organization_name, lat, lon, county, state, url, type, provider, result_count,
    activity_count, distance_km}. WQP station coordinates are as reported; legacy WQP
    omits USGS data after 2024-03-11; not drinking-water compliance.
    """
    return _tools.stations(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧪",
    summary="WQP sample results for one site",
)
def wq_results(ctx: ToolCall, args: ResultsParams) -> object:
    """WQP sample results for one monitoring site, newest first.

    `site_id` is an exact WQP MonitoringLocationIdentifier (from wq_stations or
    wq_search). Optional `characteristic` (WQP characteristicName, e.g.
    'Escherichia coli', 'Nitrate', 'pH'), optional `start_date`/`end_date`
    (YYYY-MM-DD) and `limit` (1-25, default 10). Queries /data/Result/search with
    mimeType=csv&zip=no&sorted=no (WQP retired JSON with HTTP 406; query date filters
    are MM-DD-YYYY while CSV ActivityStartDate values are YYYY-MM-DD).

    Returns {ok, fetched_at, source, site_id, query, count, retrieved, truncated,
    results, note}. Each result: {site_id, date, characteristic, value, unit,
    result_status, organization, provider, fraction, media, activity_type,
    detection_condition, qualifier, url}. `value` is the reported string (None when
    blank, e.g. Not Detected — check detection_condition); units are as reported.
    Sampling dates vary; data may be unscreened volunteer/agency data; not a
    drinking-water compliance determination — official advisories prevail.
    """
    return _tools.results(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "ResultsParams",
    "SearchParams",
    "StationsParams",
    "plugin",
    "wq_results",
    "wq_search",
    "wq_stations",
    "water_quality_status",
]
