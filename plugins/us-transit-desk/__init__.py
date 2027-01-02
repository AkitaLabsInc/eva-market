"""US Transit Desk for Eva — US transit GTFS + GTFS-Realtime, 21 agencies.

Tools (toolset ``us-transit``):

- ``transit_status``       per-agency feed reachability/verification, cache state, settings (keys never echoed)
- ``transit_routes``       list/search routes from an agency's static GTFS feed
- ``transit_stops_near``   stops near a latitude/longitude (haversine over stops.txt)
- ``transit_next``         next scheduled departures for a stop (agency feed timezone service day)
- ``transit_route_detail`` one route's stops in trip order
- ``transit_realtime``     GTFS-RT vehicle positions decoded from protobuf (+ health;
                           labelled key-missing / health-only / licence-gated results
                           where an agency has no usable keyless vehicle feed)

CLI: ``eva us-transit status|routes|stops|next|route|realtime``
(every subcommand supports ``--json``).

Agencies (all probed live 2027-01-02; see service.py verification strings):
mta-nyc, septa-bus, septa-rail, king-county-metro, la-metro-bus,
la-metro-rail, capmetro, mbta, cta, wmata-bus, wmata-rail, bart, sf-muni,
rtd-denver, dart-dallas, marta-atlanta, valley-metro-phoenix,
via-san-antonio, mts-san-diego, metro-houston, trimet-portland.
NJ Transit is omitted (daily-refresh RT tokens; no verified static zip).
Public transit information only.
"""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    NextParams,
    RealtimeParams,
    RoutesParams,
    RouteDetailParams,
    StatusParams,
    StopsNearParams,
)

plugin = Plugin()
TOOLSET = "us-transit"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧭",
    summary="US Transit per-agency feed verification, cache state and settings",
)
def transit_status(ctx: ToolCall, args: StatusParams) -> object:
    """Per-agency US Transit source status: verification, cache state, settings.

    Returns {ok, plugin, version, checked_at, toolset, verified_at,
    settings {cache_ttl_seconds, request_timeout_seconds,
    cta_api_key {present, source, setting, environment, required},
    wmata_api_key {...}, sf511_api_key {...},
    mbta_api_key {..., required=false (optional)}}, agency, agencies [...], agency_count,
    allowed_hosts, fallbacks [...], caveats, probes [...]}. Each agency entry
    carries its configured static/RT endpoints, provenance, the exact
    2027-01-02 live-verification result (bytes / parsed counts / decoded
    counts / failure seen), realtime mode (keyless | api_key_required |
    health_only | licence_gated) and cache info. API key values are never
    returned — only presence + source. With ``agency`` set and ``probe``
    (default true) that agency's static feed is loaded (download if cold)
    and its RT endpoints health-checked/decoded; without ``agency``,
    probing checks RT health + cache state for all agencies (no static
    downloads). ``probe=false`` makes no network calls. Probe failures are
    reported per-probe (ok=false) rather than failing the call.
    """
    return _tools.transit_status(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚌",
    summary="List/search an agency's routes (static GTFS)",
)
def transit_routes(ctx: ToolCall, args: RoutesParams) -> object:
    """List or search routes for one agency from its static GTFS feed.

    ``agency`` is a config key (mta-nyc, septa-bus, septa-rail,
    king-county-metro, la-metro-bus, la-metro-rail, capmetro, mbta, cta,
    wmata-bus, wmata-rail, bart, sf-muni, rtd-denver, dart-dallas,
    marta-atlanta, valley-metro-phoenix, via-san-antonio, mts-san-diego,
    metro-houston, trimet-portland; a few city aliases accepted). The feed downloads via the allow-listed transport,
    parses with stdlib csv/zipfile and caches per agency in profile plugin
    state (small tables as JSON state, stop_times.txt under the plugin data
    dir) for ``cache_ttl_seconds`` (default 86400). ``query`` matches all
    words against route_id/short/long name; ``limit`` 1-200 (default 50),
    ``offset`` pages; ``refresh`` re-downloads. WMATA static GTFS is also
    keyed: without wmata_api_key it returns a labelled key_missing error.
    Valley Metro (status-only) returns static_unavailable.

    Returns {ok, agency, label, source, feed {...counts, feed_info, agency,
    timezone, provenance}, query, total, count, offset, limit, routes [...]}.
    """
    return _tools.transit_routes(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📍",
    summary="Stops near a latitude/longitude for an agency (haversine)",
)
def transit_stops_near(ctx: ToolCall, args: StopsNearParams) -> object:
    """Find static-GTFS stops within ``radius_km`` of (lat, lon) by haversine distance.

    ``agency`` selects the feed; ``lat``/``lon`` are required decimal degrees;
    ``radius_km`` defaults to 2 (max 50); ``limit`` 1-100 (default 20);
    ``refresh`` re-downloads. Returns {ok, agency, label, source, feed,
    latitude, longitude, radius_km, total, count, limit, stops [...]}
    sorted by distance. Straight-line distances; stops without coordinates
    in stops.txt are excluded.
    """
    return _tools.transit_stops_near(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🕑",
    summary="Next scheduled departures for a stop (agency feed timezone)",
)
def transit_next(ctx: ToolCall, args: NextParams) -> object:
    """Next scheduled departures for one stop from stop_times.txt + calendar evaluation.

    ``agency`` selects the feed (its agency_timezone from the feed, else the
    configured default: America/New_York, America/Chicago,
    America/Los_Angeles, America/Denver or America/Phoenix as applicable). ``stop`` is a GTFS stop_id, stop_code,
    or stop name (exact id/code preferred, otherwise token search;
    ``matched_stops`` lists ambiguity). ``date`` (YYYY-MM-DD, default today in
    the feed timezone) selects the service day; ``limit`` 1-50 (default 10).
    calendar.txt + calendar_dates.txt exceptions are honoured and the previous
    service day is included for 24:00+ trips. Headway (frequencies.txt) trips
    are not expanded and are flagged when present. Times are scheduled, not
    realtime-adjusted.
    """
    return _tools.transit_next(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗺️",
    summary="One route's stops in trip order for an agency (static GTFS)",
)
def transit_route_detail(ctx: ToolCall, args: RouteDetailParams) -> object:
    """Stops in trip order for one route of one agency (route_id, short or long name).

    Picks a representative trip: the longest trip active on ``date`` (default
    today in the feed timezone), else the longest trip for the route in the
    feed; ``trip_active_on_date`` says which happened. Returns stops in
    stop_sequence order with stop names/coords and scheduled times.
    """
    return _tools.transit_route_detail(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📡",
    summary="Live GTFS-RT vehicle positions for an agency (protobuf decoded, or labelled health result)",
)
def transit_realtime(ctx: ToolCall, args: RealtimeParams) -> object:
    """Live vehicle positions for one agency from GTFS-Realtime protobuf.

    ``agency`` selects the feed. Keyless agencies (MTA bus via OBANYC,
    SEPTA bus/rail, King County Metro, CapMetro, MBTA, RTD Denver, MARTA,
    VIA over http) decode with the minimal protobuf wire parser
    (position lat/lon/bearing/speed, timestamp, vehicle + trip/route ids).
    CTA needs a free ``key`` query param, SF 511 an ``api_key`` query param
    and WMATA an ``api_key`` header — set the ``cta_api_key`` /
    ``sf511_api_key`` / ``wmata_api_key`` settings (or CTA_API_KEY /
    SF511_API_KEY / WMATA_API_KEY env); keys are never echoed. MBTA's
    ``mbta_api_key`` is optional (keyless standard feeds; appended and
    redacted when set). When a required key is missing, or the agency is
    health-only (LA Metro Swiftly, BART, Dallas DART, Valley Metro, MTS,
    METRO Houston, TriMet), the result is labelled
    (mode=key_missing|health_only) with endpoint health — positions are
    never invented. MTA subway VehiclePositions have no standard Position
    coordinates and are skipped as no-position (see agency rt_note). Optional ``lat``+``lon``+
    ``radius_km`` (default 2 km) proximity filter, ``route`` filter,
    ``limit`` 1-500 (default 50). Trip-updates/alerts are health-only
    (bytes + entity counts). An empty (header-only) vehiclepositions feed
    decodes to zero vehicles and says so.
    """
    return _tools.transit_realtime(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "NextParams",
    "RealtimeParams",
    "RoutesParams",
    "RouteDetailParams",
    "StatusParams",
    "StopsNearParams",
    "plugin",
    "transit_next",
    "transit_realtime",
    "transit_route_detail",
    "transit_routes",
    "transit_status",
    "transit_stops_near",
]
