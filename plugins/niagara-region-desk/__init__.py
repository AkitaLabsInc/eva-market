"""Niagara Region Desk for Eva — Niagara Region Transit, waste, open data and news.

Tools (toolset ``niagara-region``):

- ``region_status``        feed reachability/sizes/dates, cache state, settings
- ``transit_routes``       list/search routes from the static GTFS feed
- ``transit_stops_near``   stops near a latitude/longitude (haversine over stops.txt)
- ``transit_next``         next scheduled departures for a stop today (America/Toronto)
- ``transit_route_detail`` one route's stops in trip order
- ``transit_realtime``     GTFS-RT vehicle positions decoded from protobuf (+ health)
- ``waste_lookup``         guide-based Week A/B garbage cycle (2027 Waste Collection Guide)
- ``opendata_search``      Niagara Open Data CKAN package_search
- ``region_news``          latest posts from the Region news-and-notices listing

CLI: ``eva niagara-region status|routes|stops|next|route|realtime|waste|opendata|news``
(every subcommand supports ``--json``).

Sources live-verified 2027-01-02: static GTFS at
``http://68.71.24.110/gtfs/GTFSExport.zip`` (99 routes, 1892 stops parsed in the
downloaded snapshot), GTFS-RT at ``gtfs.niagaratransit.ca`` (vehiclepositions
decoded: 93 vehicles), CKAN at ``niagaraopendata.ca``, and
``www.niagararegion.ca`` news/waste pages. Public municipal information only.
"""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    NewsParams,
    NextParams,
    OpendataParams,
    RealtimeParams,
    RoutesParams,
    RouteDetailParams,
    StatusParams,
    StopsNearParams,
    WasteParams,
)

plugin = Plugin()
TOOLSET = "niagara-region"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧭",
    summary="Niagara Region feed reachability, sizes, dates, cache state and settings",
)
def region_status(ctx: ToolCall, args: StatusParams) -> object:
    """Niagara Region sources: reachability, sizes, dates, cache state and settings.

    Returns {ok, plugin, version, checked_at, toolset, timezone, verified,
    verified_at, settings {cache_ttl_seconds, request_timeout_seconds},
    settings_errors, cache {present, fresh, fetched_at, age_seconds,
    ttl_seconds, source_url, counts, zip_bytes, stop_times_bytes,
    has_stop_times_file, feed_info, agency}, sources [...], allowed_hosts,
    waste {week_a, week_b, finder_url, guide_url, app_package}, probes [...],
    caveats}. With ``probe`` (default true) every source is checked live:
    static GTFS via the cache/download path, GTFS-RT vehiclepositions /
    tripupdates / alerts health (bytes + entity counts, VP also decoded), CKAN
    organization count, parsed news-post count, and waste-finder widget
    presence. Probe failures are reported per-probe (ok=false) rather than
    failing the whole call. ``probe=false`` makes no network calls.
    """
    return _tools.region_status(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚌",
    summary="List/search Niagara Region Transit routes (static GTFS)",
)
def transit_routes(ctx: ToolCall, args: RoutesParams) -> object:
    """List or search Niagara Region Transit routes from the static GTFS feed.

    Downloads ``http://68.71.24.110/gtfs/GTFSExport.zip`` (historic mirror
    ``maps.niagararegion.ca`` as fallback) via the allow-listed transport, parses
    it with stdlib csv/zipfile and caches it in profile plugin state (small
    tables as JSON state, stop_times.txt under the plugin data dir) for
    ``cache_ttl_seconds`` (default 86400). ``query`` matches all words against
    route_id/short/long name; ``limit`` 1-200 (default 50), ``offset`` pages;
    ``refresh`` re-downloads.

    Returns {ok, source, feed {source_url, fetched_at, cached, cache_age_seconds,
    zip_bytes, counts, feed_info, agency, timezone}, query, total, count, offset,
    limit, routes [{route_id, agency_id, route_short_name, route_long_name,
    route_desc, route_type, route_url, route_color}]}.
    """
    return _tools.transit_routes(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📍",
    summary="Stops near a latitude/longitude (haversine over static GTFS stops)",
)
def transit_stops_near(ctx: ToolCall, args: StopsNearParams) -> object:
    """Find static-GTFS stops within ``radius_km`` of (lat, lon) by haversine distance.

    ``lat``/``lon`` are required decimal degrees; ``radius_km`` defaults to 2
    (max 50); ``limit`` 1-100 (default 20); ``refresh`` re-downloads the feed.
    Returns {ok, source, feed, latitude, longitude, radius_km, total, count,
    limit, stops [{stop_id, stop_code, stop_name, stop_desc, latitude, longitude,
    zone_id, wheelchair_boarding, distance_km}]} sorted by distance. Distances
    are straight-line, not walking distances; stops without coordinates in
    stops.txt are excluded.
    """
    return _tools.transit_stops_near(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🕑",
    summary="Next scheduled departures for a stop today (America/Toronto service day)",
)
def transit_next(ctx: ToolCall, args: NextParams) -> object:
    """Next scheduled departures for one stop from stop_times.txt + calendar evaluation.

    ``stop`` is a GTFS stop_id, stop_code, or stop name (exact id/code preferred,
    otherwise case-insensitive name/token search; ``matched_stops`` lists the
    ambiguity when several stops match). ``date`` (YYYY-MM-DD, default today in
    America/Toronto) selects the service day; ``limit`` 1-50 (default 10).
    Service-day evaluation honours calendar.txt weekday/date ranges and
    calendar_dates.txt exceptions, and includes the previous service day so
    trips scheduled at 24:00+ appear after midnight.

    Returns {ok, source, feed, stop, matched_stops, matched_stop_count, date,
    timezone, reference_now, count, limit, departures [{trip_id, route_id,
    route_short_name, route_long_name, trip_headsign, direction_id, service_id,
    service_date, scheduled_departure, scheduled_time_local, arrival_time,
    departure_time, stop_sequence, in_minutes}], note}. Times are scheduled,
    not realtime-adjusted.
    """
    return _tools.transit_next(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗺️",
    summary="One route's stops in trip order (static GTFS)",
)
def transit_route_detail(ctx: ToolCall, args: RouteDetailParams) -> object:
    """Stops in trip order for one route (route_id, short name or long name).

    Picks a representative trip: the longest trip active on ``date`` (default
    today, America/Toronto), else the longest trip for the route in the feed;
    ``trip_active_on_date`` says which happened. Returns {ok, source, feed,
    route, matched_routes, date, trip_id, trip_headsign, direction_id,
    service_id, trip_active_on_date, count, stops [{stop_sequence, stop_id,
    stop_name, stop_code, latitude, longitude, arrival_time, departure_time}],
    note} with stops in stop_sequence order.
    """
    return _tools.transit_route_detail(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📡",
    summary="Live GTFS-RT vehicle positions near a point (protobuf decoded)",
)
def transit_realtime(ctx: ToolCall, args: RealtimeParams) -> object:
    """Live Niagara Region Transit vehicle positions from GTFS-Realtime protobuf.

    Fetches ``https://gtfs.niagaratransit.ca/vehiclepositions`` and decodes it
    with a minimal protobuf wire parser (FeedEntity.vehicle -> VehiclePosition:
    position lat/lon/bearing/speed floats, timestamp, VehicleDescriptor id,
    TripDescriptor trip_id/route_id) verified live on 2027-01-02 (93 vehicles).
    Optional ``lat``+``lon``+``radius_km`` (default 2 km) proximity filter adds
    ``distance_km``; ``route`` filters by route_id/trip text; ``limit`` 1-500
    (default 50). Trip-updates and alerts endpoints are reported health-only
    (bytes + entity counts).

    Returns {ok, decoded, source, fetched_at, gtfs_realtime_version,
    vehiclepositions {endpoint, ok, status, bytes, entities, error},
    tripupdates {...}, alerts {...}, route, near, total, skipped, count, limit,
    vehicles [{entity_id, vehicle_id, trip_id, route_id, latitude, longitude,
    bearing, speed, timestamp, timestamp_iso, age_seconds, distance_km?}],
    note, caveats}. If decoding fails, ``decoded`` is false and only endpoint
    health/byte counts are returned — positions are never invented.
    """
    return _tools.transit_realtime(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="♻️",
    summary="Waste collection Week A/B cycle for a municipality (guide-based)",
)
def waste_lookup(ctx: ToolCall, args: WasteParams) -> object:
    """Niagara waste collection cycle for a municipality or address (guide-based).

    The Region's address finder is the JS ReCollect widget (area
    ``NiagaraRegionON``, assets.ca.recollect.net) with no clean keyless
    address endpoint verified on 2027-01-02, so this returns the 2027 Waste
    Collection Guide mapping instead of inventing a per-address day. Pass
    ``municipality`` (e.g. 'St. Catharines') or an ``address`` naming one.
    Week A garbage: Fort Erie, Niagara-on-the-Lake, Pelham, St. Catharines,
    Thorold, Wainfleet, West Lincoln. Week B: Grimsby, Lincoln, Niagara Falls,
    Port Colborne, Welland. Green bin (organics) is weekly; curb by 7 a.m.

    Returns {ok, mode: 'guide_based', source (guide PDF), address, municipality
    {name, garbage_week, garbage_cycle, matched_via} | null, week_a, week_b,
    rules, finder_url, guide_url, app {name, package
    ca.niagararegion.recollect.waste, note}, verification, note, caveats}. An
    unrecognised explicit ``municipality`` is an error listing the known names.
    """
    return _tools.waste_lookup(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗄️",
    summary="Search Niagara Open Data (CKAN package_search)",
)
def opendata_search(ctx: ToolCall, args: OpendataParams) -> object:
    """Search datasets on the Niagara Open Data CKAN portal (niagaraopendata.ca).

    Sends ``package_search`` with ``q`` (optional ``query``), ``rows`` (``limit``
    1-100, default 10), ``start`` (``offset``) and, when ``org`` is given,
    ``fq=organization:<org>`` (e.g. org='niagara-region'). Returns {ok, source,
    query, org, total, count, offset, limit, datasets [{name, title, notes
    (capped 300 chars), organization, organization_title, num_resources,
    license_title, metadata_created, metadata_modified, resources [{name,
    format, url}]}], source_url, caveats}. Some datasets are historical and
    unmaintained — check metadata_modified.
    """
    return _tools.opendata_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📰",
    summary="Latest Niagara Region news posts",
)
def region_news(ctx: ToolCall, args: NewsParams) -> object:
    """Latest posts from the Region of Niagara news-and-notices listing page.

    GETs ``https://www.niagararegion.ca/news-and-notices/`` and parses post
    links (``/news-and-notices/posts/...`` anchors, deduplicated, in page
    order). No RSS feed was present on that page on 2027-01-02; article bodies
    are not fetched. ``limit`` 1-50 (default 10). Returns {ok, source,
    fetched_at, bytes, total_on_page, count, limit, posts [{title, url}], note,
    caveats}.
    """
    return _tools.region_news(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "NewsParams",
    "NextParams",
    "OpendataParams",
    "RealtimeParams",
    "RoutesParams",
    "RouteDetailParams",
    "StatusParams",
    "StopsNearParams",
    "WasteParams",
    "opendata_search",
    "plugin",
    "region_news",
    "region_status",
    "transit_next",
    "transit_realtime",
    "transit_route_detail",
    "transit_routes",
    "transit_stops_near",
    "waste_lookup",
]
