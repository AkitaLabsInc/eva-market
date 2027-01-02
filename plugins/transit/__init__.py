"""Transit for Eva — world-wide GTFS feed discovery, departures, alerts, TTC and TfL.

Tools (toolset ``transit``):

- ``transit_feeds``       Mobility Database catalog discovery (keyless) + Transitland feed search
- ``transit_nearby``      stops near a place or coordinate (Transitland, TRANSITLAND_API_KEY)
- ``transit_departures``  departures for one stop (Transitland key, or keyless TfL arrivals)
- ``transit_ttc``         keyless TTC GTFS-RT textproto: vehicles, trips and alerts
- ``transit_alerts``      service alerts from TTC, Transitland, GO, TransLink or TfL
- ``transit_realtime``    GO (JSON), STM and TransLink (protobuf) realtime feeds

CLI: ``eva transit feeds | nearby | departures | ttc | alerts | realtime``.

Keyless sources: Mobility Database catalog JSON/CSV, TTC textproto feeds, Transport for
London Unified API line statuses and arrivals, OpenStreetMap Nominatim geocoding. Keyed
sources (declared optional_env secrets): Transitland v2 (``TRANSITLAND_API_KEY``),
GO/Metrolinx OpenDataAPI (``GO_API_KEY``), STM (``STM_API_KEY``) and TransLink
(``TRANSLINK_API_KEY``). Optional TfL ``tfl_app_key`` is a plugin setting.
"""

from __future__ import annotations

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .service import (
    AGENCIES,
    AGENCY_KINDS,
    ALERT_SOURCES,
    DEFAULT_AGENCY_LIMIT,
    DEFAULT_ALERT_LIMIT,
    DEFAULT_DEPARTURE_LIMIT,
    DEFAULT_FEED_LIMIT,
    DEFAULT_NEARBY_LIMIT,
    DEFAULT_NEXT_SECONDS,
    DEFAULT_RADIUS_M,
    DEFAULT_TTC_LIMIT,
    DEPARTURE_SOURCES,
)
from .tools import (
    TransitAlertsParams,
    TransitDeparturesParams,
    TransitFeedsParams,
    TransitNearbyParams,
    TransitRealtimeParams,
    TransitTtcParams,
)
from .ttc import TTC_KINDS

plugin = Plugin()

TOOLSET = "transit"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗂️",
    summary="Discover public transit feeds worldwide (Mobility Database catalog)",
)
def transit_feeds(ctx: ToolCall, args: TransitFeedsParams) -> object:
    """Discover GTFS schedule / GTFS-Realtime feeds worldwide from the Mobility Database catalog.

    Keyless. Filters combine with AND: `query` matches provider/location words in the
    catalog filename slug (acronyms match initials, so 'TTC' finds Toronto Transit
    Commission); `country` is a two-letter ISO code (CA, US, GB, FR...); `data_type` is
    'all', 'gtfs' (schedule) or 'gtfs_rt' (realtime); `entity_type` narrows realtime
    feeds to 'vp' (vehicle positions), 'tu' (trip updates) or 'sa' (service alerts);
    `mdb_id` is an exact Mobility Database numeric id; `status` filters to active,
    deprecated, inactive, development or future (default 'any'). `limit` (1-100, default
    20) and `offset` page results; `refresh` bypasses the cached catalog.

    Returns {attribution, catalog, total, count, offset, limit, feeds}. `total` is the
    number of matching feeds before paging. Each feed is {mdb_source_id, id, name,
    provider, country_code, subdivision, municipality, data_type ('gtfs'|'gtfs_rt'),
    entity_types (['vp','tu','sa']), status, is_official, direct_download, latest_url,
    authentication_type, authentication ('none'|'api_key_query'|'api_key_header'|'ad_hoc'),
    api_key_parameter_name, authentication_info, license_url, static_reference,
    features, note, bbox, catalog_path, catalog_url, source}. The `catalog` block is
    {source ('github_catalog_json' or 'mobility_database_csv'), fetched_at,
    cache_age_seconds, cached, stale, cache_error, notice, index_entries, candidates,
    truncated}: narrow queries read the per-feed catalog JSON files from
    raw.githubusercontent.com, broad queries switch to the Mobility Database CSV export
    (files.mobilitydatabase.org) in one request. Catalog metadata is CC0; each feed has
    its own licence (`license_url`) and may require a key (`authentication` and
    `api_key_parameter_name`).

    With source='transitland' the same tool searches Transitland's live /feeds endpoint
    instead (requires TRANSITLAND_API_KEY; supports only query, data_type and limit;
    records carry onestop_id, name, spec, urls, license and authorization)."""
    return _tools.handle_feeds(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📍",
    summary="Find transit stops and routes near a place or coordinate (Transitland)",
)
def transit_nearby(ctx: ToolCall, args: TransitNearbyParams) -> object:
    """Find transit stops within a radius of a place name or latitude/longitude (Transitland).

    Requires TRANSITLAND_API_KEY (free key from transit.land). Provide either `place`
    (geocoded with OpenStreetMap Nominatim, e.g. 'Toronto, Ontario') OR both `lat` and
    `lon` in decimal degrees. `radius_m` is 100-10000 metres (Transitland's maximum
    search radius is 10 km; default 800), `limit` is 1-50 stops (default 10). `routes`
    (default true) asks Transitland to include each stop's serving routes; `alerts`
    (default false) attaches current GTFS-RT alerts per stop. `refresh` bypasses the
    cached geocode.

    Returns {attribution, geocode_attribution, place, resolved_place, latitude,
    longitude, radius_m, total, count, limit, stops}. `resolved_place` is
    {display_name, latitude, longitude, source: 'nominatim', cached} for place lookups.
    Each stop is {stop_id, onestop_id, name, code, description, location_type,
    platform_code, wheelchair_boarding, timezone, latitude, longitude, place (country/
    state), feed_onestop_id, distance_m (straight-line), routes, alerts}. Each route is
    {route_id, onestop_id, short_name, long_name, type, type_basic, color, description,
    agency_id, agency_name}. Pass a stop's `onestop_id` (or '<feed_onestop_id>:<stop_id>')
    to transit_departures for its next departures. Transitland only indexes operators
    it has imported, so some agencies are absent; distances are straight-line, not
    walking distances."""
    return _tools.handle_nearby(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🕑",
    summary="Upcoming departures for a transit stop (Transitland or TfL)",
)
def transit_departures(ctx: ToolCall, args: TransitDeparturesParams) -> object:
    """Upcoming departures for one transit stop from Transitland (default) or TfL.

    `source='transitland'` (default) needs TRANSITLAND_API_KEY and `stop` is a Transitland
    stop key: a Onestop ID such as 's-9q9p1bc1td-lakemerritt', an internal integer id, or
    '<feed_onestop_id>:<gtfs_stop_id>'. `limit` is 1-50 (default 10), `next_seconds` the
    look-ahead window (60-86400 s, default 3600; sent as Transitland's `next`), `route`
    filters client-side by route_id or route short name (comma-separated values are OR-ed),
    `relative_date` selects a Transitland relative day label (TODAY, TOMORROW, NEXT_FRIDAY...),
    `alerts` (default true) includes GTFS-RT alerts on the stop and each route/trip.

    `source='tfl'` uses the keyless Transport for London Unified API (no API key required;
    optional `tfl_app_key` setting raises limits) and `stop` is either a TfL NaPTAN/StopPoint
    id (e.g. '940GZZLUKSX', 'HUBKGX') or a station/stop name resolved through TfL StopPoint
    search (e.g. 'Kings Cross'; hubs are excluded because hub arrivals are empty). TfL
    arrivals are live predictions only: `estimated` / `estimated_utc` come from
    `expectedArrival`, `time_to_station_seconds` from `timeToStation`, and `scheduled_*` are
    null. `next_seconds` filters by `timeToStation`, `route` matches TfL line id/name, and
    `relative_date` is not supported for TfL (invalid-argument error). TfL ignores the
    `alerts` flag and returns `stop_alerts: []`; use transit_alerts(source='tfl') for line
    statuses.

    Returns {attribution, source (TfL only), feed (TfL only), stop, stop_alerts,
    window_seconds, relative_date, route, total, count, limit, departures} (plus truncated
    and notes for TfL). `stop` is {stop_id, onestop_id, name, code, timezone, latitude,
    longitude} (TfL adds modes and resolved_from). Each departure is {trip_id,
    trip_headsign, trip_short_name, direction_id, route_id, route_short_name,
    route_long_name, route_type, route_color, agency_id, agency_name, stop_sequence,
    stop_headsign, scheduled, scheduled_utc, scheduled_local, estimated, estimated_utc,
    estimated_local, estimated_delay_seconds, delay_seconds, uncertainty_seconds,
    arrival_scheduled_utc, arrival_estimated_utc, schedule_relationship, pickup_type,
    drop_off_type, service_date, date, alert_count, alerts}, sorted by estimated (else
    scheduled) time; TfL adds vehicle_id, mode_name, time_to_station_seconds, platform_name,
    current_location, direction, destination_name, station_name and naptan_id. `estimated_*`
    values are null when no realtime estimate matched; Transitland interpolates scheduled
    times and does not derive realtime estimates from vehicle positions alone. Cancelled,
    added and skipped trips are reflected in `schedule_relationship`."""
    return _tools.handle_departures(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚇",
    summary="Keyless TTC GTFS-Realtime: vehicles, trip updates and alerts",
)
def transit_ttc(ctx: ToolCall, args: TransitTtcParams) -> object:
    """Read Toronto Transit Commission GTFS-Realtime textproto feeds (no API key).

    `kind` selects the feed: 'vehicles' (surface vehicle positions from
    gtfsrt.ttc.ca/vehicles/position?format=text), 'subway_trips' (subway trip updates
    from gtfsrt.ttc.ca/trips/subway?format=text), 'bus_trips' (surface trip updates,
    several MB), 'alerts' (all TTC alerts from gtfsrt.ttc.ca/alerts/all?format=text) or
    'bus_alerts' (surface-only alerts from bustime.ttc.ca). Filters (AND): `route` on
    route_id (comma-separated values OR-ed; e.g. '96', '1,2'), `vehicle` on vehicle
    id/label, `stop` on GTFS stop_id (vehicles' current stop, any stop_time_update,
    or alert informed entity), `lat`+`lon`+`radius_km` for a straight-line vehicle
    proximity filter (0.1-50 km, default 1.0). Alert kinds accept `query` free text over
    header/description text and ids, and `active_only` (default true; false includes
    expired/future alerts). `limit` (1-500, default 50) and `offset` page results.

    Returns {attribution, source: 'ttc', kind, feed: {endpoint, fetched_at, header},
    total, count, offset, limit, <vehicles|trip_updates|alerts>: [...]} (plus
    active_only for alert kinds). Vehicles are {entity_id, vehicle_id, label, route_id,
    trip_id, direction_id, start_date, start_time, schedule_relationship, latitude,
    longitude, bearing, speed, odometer, current_stop_sequence, current_status,
    stop_id, occupancy_status, congestion_level, timestamp, timestamp_epoch,
    age_seconds, distance_km when proximity-filtered}. Trip updates are {entity_id,
    trip_id, route_id, direction_id, start_date, start_time, schedule_relationship,
    vehicle_id, vehicle_label, timestamp, timestamp_epoch, delay, stop_time_updates:
    [{stop_sequence, stop_id, arrival_time, arrival_delay, arrival_uncertainty,
    departure_time, departure_delay, departure_uncertainty, schedule_relationship}]}.
    Alerts are {entity_id, header_text, description_text, tts_header_text,
    tts_description_text, cause, effect, severity_level, url, active_periods: [{start,
    end, start_epoch, end_epoch}], informed_entities: [{agency_id, route_id,
    route_type, direction_id, stop_id, trip_id}], active}. Times are UTC ISO 8601.
    Feeds are live snapshots fetched fresh on each call; TTC publishes only what its
    feed contains (vehicle positions for ~1,200 surface vehicles today, subway trip
    updates only for the subway, no trip updates for surface routes in subway_trips).
    TTC data is informational, not for safety-critical or legal use."""
    return _tools.handle_ttc(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📢",
    summary="Transit service alerts from TTC, Transitland, GO, TransLink or TfL",
)
def transit_alerts(ctx: ToolCall, args: TransitAlertsParams) -> object:
    """Service alerts across five sources, normalised to one alert shape.

    `source` picks the provider: 'ttc' (default; keyless TTC textproto alerts),
    'transitland' (a feed's cached GTFS-RT alerts snapshot via
    /feeds/{feed}/download_latest_rt/alerts.json; requires TRANSITLAND_API_KEY and
    `feed`), 'go' (GO Transit / Metrolinx OpenDataAPI JSON; needs GO_API_KEY),
    'translink' (TransLink Open API protobuf; needs TRANSLINK_API_KEY) or 'tfl' (keyless
    Transport for London Unified API line statuses; optional `tfl_app_key` setting).
    Filters (AND): `route` and `stop` match informed-entity route/stop ids (comma-separated
    values OR-ed), `query` matches header/description text, cause/effect and entity ids,
    `active_only` (default true) keeps alerts whose active period covers now. `limit`
    (1-200, default 25) and `offset` page results.

    For source='tfl', `mode` selects comma-separated TfL modes from tube, dlr, overground,
    elizabeth-line, tram, bus (default 'tube,dlr,overground,elizabeth-line,tram'; add bus
    explicitly). TfL line statuses come from /Line/Mode/{modes}/Status?detail=true; 'Good
    Service' (severity 10, no reason) is normal and omitted from `alerts`, while every
    queried line is summarised in `line_statuses` (line_id, name, mode, status_severity,
    status, statuses, reason, active). TfL alerts are line-level: route filters match the
    TfL line id (e.g. 'victoria'), informed entities carry route_id=line id and no stops,
    and cause/effect/severity are approximate mappings of TfL's status severity and
    category (RealTime/PlannedWork). `/Line/{id}/Disruptions` returned 404 in live
    verification; disruption text is read from the inline lineStatuses[].disruption
    objects. TfL `feed.endpoint` omits any app_key.

    Returns {attribution, source, feed: {endpoint, fetched_at, header, onestop_id for
    transitland}, active_only, total, count, offset, limit, alerts} (TfL adds mode and
    line_statuses). Each alert is {entity_id, header_text, description_text,
    tts_header_text, tts_description_text, cause, effect, severity_level, url,
    active_periods: [{start, end, start_epoch, end_epoch}], informed_entities: [{agency_id,
    route_id, route_type, direction_id, stop_id, trip_id}], active} (TfL adds line_id,
    line_name, mode, status_severity, status, disruption_category). Texts are English when
    a feed offers translations. Alerts without active periods are treated as currently
    active. A feed that serves no alerts returns an empty list, not an error. STM has no
    GTFS-RT alerts feed in this plugin (use transit_realtime for its vehicles/trip
    updates)."""
    return _tools.handle_alerts(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚌",
    summary="GO / STM / TransLink realtime vehicles, trip updates and alerts",
)
def transit_realtime(ctx: ToolCall, args: TransitRealtimeParams) -> object:
    """Realtime GTFS-RT feeds for three Canadian agencies that require an API key.

    `agency` is 'go' (GO Transit / Metrolinx OpenDataAPI JSON, GO_API_KEY in the query
    string), 'stm' (Montréal STM GTFS-RT v2 protobuf, STM_API_KEY in the apiKey
    header) or 'translink' (Metro Vancouver TransLink Open API protobuf,
    TRANSLINK_API_KEY in the query string). `kind` is 'vehicles', 'trip_updates' or
    'alerts'; STM publishes only vehicle positions and trip updates, so kind='alerts'
    with agency='stm' returns an unsupported_source error. Filters (AND): `route`
    (comma-separated route_ids OR-ed), `vehicle` (id/label), `stop` (current stop,
    stop_time_update stop, or alert informed entity), `query` (alerts only free text),
    `active_only` (alerts only, default true). `limit` (1-500, default 50) and
    `offset` page results.

    Returns {attribution, source, agency, kind, feed: {endpoint (without the key),
    fetched_at, header}, total, count, offset, limit, <vehicles|trip_updates|alerts>:
    [...]}. Vehicle, trip-update and alert records use the same fields as transit_ttc.
    Protobuf feeds are decoded by the plugin's minimal GTFS-RT reader; a malformed or
    non-GTFS-RT payload returns bad_upstream_response. Data is fetched fresh per call
    and is informational only."""
    return _tools.handle_realtime(ctx.services, args)


# ── CLI: eva transit feeds | nearby | departures | ttc | alerts | realtime ────


@plugin.cli_command(
    "transit",
    "Transit: feed discovery, nearby stops, departures, TTC realtime and alerts",
)
def transit(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "transit feeds",
    "Discover GTFS / GTFS-RT feeds worldwide (Mobility Database catalog)",
    arguments=(
        CliArgument("query", help="Free-text provider/location query", optional=True),
        CliArgument("--country", help="Two-letter ISO country code, e.g. CA, US, FR"),
        CliArgument(
            "--type",
            choices=("all", "gtfs", "gtfs_rt"),
            default="all",
            help="Feed data type: all, gtfs or gtfs_rt",
        ),
        CliArgument("--entity", choices=("vp", "tu", "sa"), help="Realtime entity filter"),
        CliArgument("--mdb-id", kind=int, help="Exact Mobility Database source id"),
        CliArgument(
            "--status",
            choices=("any", "active", "deprecated", "inactive", "development", "future"),
            default="any",
            help="Feed status filter",
        ),
        CliArgument(
            "--source",
            choices=("mobility_database", "transitland"),
            default="mobility_database",
            help="Catalog source: Mobility Database (keyless) or Transitland (key)",
        ),
        CliArgument(
            "--limit", kind=int, default=DEFAULT_FEED_LIMIT, help="Maximum feeds to show"
        ),
        CliArgument("--offset", kind=int, default=0, help="Matching feeds to skip"),
        CliArgument("--refresh", flag=True, help="Bypass cached catalog data"),
        CliArgument("--json", flag=True, help="Print JSON"),
    ),
)
def transit_feeds_cli(ctx: CliContext, args) -> CliResult:
    return _cli.feeds(ctx, args)


@plugin.cli_command(
    "transit nearby",
    "Stops within a radius of a place or coordinate (Transitland)",
    arguments=(
        CliArgument("place", help="Place name to geocode (or use --lat and --lon)", optional=True),
        CliArgument("--lat", kind=float, help="Latitude (-90 to 90)"),
        CliArgument("--lon", kind=float, help="Longitude (-180 to 180)"),
        CliArgument(
            "--radius-m",
            kind=int,
            default=DEFAULT_RADIUS_M,
            help="Search radius in metres (100-10000, default 800)",
        ),
        CliArgument(
            "--limit", kind=int, default=DEFAULT_NEARBY_LIMIT, help="Maximum stops to show"
        ),
        CliArgument("--no-routes", flag=True, help="Do not include routes per stop"),
        CliArgument("--alerts", flag=True, help="Include alerts attached to each stop"),
        CliArgument("--refresh", flag=True, help="Bypass the cached geocode"),
        CliArgument("--json", flag=True, help="Print JSON"),
    ),
)
def transit_nearby_cli(ctx: CliContext, args) -> CliResult:
    return _cli.nearby(ctx, args)


@plugin.cli_command(
    "transit departures",
    "Upcoming departures for a stop (Transitland or TfL)",
    arguments=(
        CliArgument(
            "stop",
            help=(
                "Transitland stop key (Onestop ID, integer id, feed:stop) or, with "
                "--source tfl, a TfL NaPTAN stop id or station name"
            ),
        ),
        CliArgument(
            "--source",
            choices=DEPARTURE_SOURCES,
            default="transitland",
            help="Departure provider: transitland (default, key) or tfl (keyless)",
        ),
        CliArgument(
            "--limit", kind=int, default=DEFAULT_DEPARTURE_LIMIT, help="Maximum departures"
        ),
        CliArgument(
            "--next",
            kind=int,
            default=DEFAULT_NEXT_SECONDS,
            help="Look-ahead window in seconds (60-86400, default 3600)",
        ),
        CliArgument("--route", help="Filter by route_id or short name (comma-separated)"),
        CliArgument("--relative-date", help="Transitland date label, e.g. TODAY or NEXT_FRIDAY"),
        CliArgument("--no-alerts", flag=True, help="Do not include alerts"),
        CliArgument("--json", flag=True, help="Print JSON"),
    ),
)
def transit_departures_cli(ctx: CliContext, args) -> CliResult:
    return _cli.departures(ctx, args)


@plugin.cli_command(
    "transit ttc",
    "Keyless TTC GTFS-RT: vehicles, subway/bus trips or alerts",
    arguments=(
        CliArgument(
            "kind",
            choices=TTC_KINDS,
            default="vehicles",
            optional=True,
            help="vehicles, subway_trips, bus_trips, alerts or bus_alerts",
        ),
        CliArgument("--route", help="Route id filter (comma-separated)"),
        CliArgument("--vehicle", help="Vehicle id or label filter"),
        CliArgument("--stop", help="GTFS stop_id filter"),
        CliArgument("--lat", kind=float, help="Latitude for vehicle proximity filter"),
        CliArgument("--lon", kind=float, help="Longitude for vehicle proximity filter"),
        CliArgument(
            "--radius-km", kind=float, help="Proximity radius in km (default 1.0)"
        ),
        CliArgument("--query", help="Free-text filter for alerts"),
        CliArgument("--all", flag=True, help="Include expired/future alerts (active_only off)"),
        CliArgument("--limit", kind=int, default=DEFAULT_TTC_LIMIT, help="Maximum items"),
        CliArgument("--offset", kind=int, default=0, help="Matching items to skip"),
        CliArgument("--json", flag=True, help="Print JSON"),
    ),
)
def transit_ttc_cli(ctx: CliContext, args) -> CliResult:
    return _cli.ttc(ctx, args)


@plugin.cli_command(
    "transit alerts",
    "Service alerts from TTC, Transitland, GO, TransLink or TfL",
    arguments=(
        CliArgument(
            "--source",
            choices=ALERT_SOURCES,
            default="ttc",
            help="Alert source: ttc, transitland, go, translink or tfl",
        ),
        CliArgument("--feed", help="Transitland feed key (required for source=transitland)"),
        CliArgument(
            "--mode",
            help="TfL modes, comma-separated (tube,dlr,overground,elizabeth-line,tram,bus)",
        ),
        CliArgument("--route", help="Route id filter (comma-separated)"),
        CliArgument("--stop", help="Stop id filter (comma-separated)"),
        CliArgument("--query", help="Free-text filter over alert text"),
        CliArgument("--all", flag=True, help="Include expired/future alerts (active_only off)"),
        CliArgument("--limit", kind=int, default=DEFAULT_ALERT_LIMIT, help="Maximum alerts"),
        CliArgument("--offset", kind=int, default=0, help="Matching alerts to skip"),
        CliArgument("--json", flag=True, help="Print JSON"),
    ),
)
def transit_alerts_cli(ctx: CliContext, args) -> CliResult:
    return _cli.alerts(ctx, args)


@plugin.cli_command(
    "transit realtime",
    "GO / STM / TransLink realtime vehicles, trip updates and alerts",
    arguments=(
        CliArgument("agency", choices=AGENCIES, help="Agency: go, stm or translink"),
        CliArgument(
            "kind",
            choices=AGENCY_KINDS,
            default="vehicles",
            optional=True,
            help="vehicles, trip_updates or alerts",
        ),
        CliArgument("--route", help="Route id filter (comma-separated)"),
        CliArgument("--vehicle", help="Vehicle id or label filter"),
        CliArgument("--stop", help="Stop id filter"),
        CliArgument("--query", help="Free-text filter for alerts"),
        CliArgument("--all", flag=True, help="Include expired/future alerts (active_only off)"),
        CliArgument("--limit", kind=int, default=DEFAULT_AGENCY_LIMIT, help="Maximum items"),
        CliArgument("--offset", kind=int, default=0, help="Matching items to skip"),
        CliArgument("--json", flag=True, help="Print JSON"),
    ),
)
def transit_realtime_cli(ctx: CliContext, args) -> CliResult:
    return _cli.realtime(ctx, args)


__all__ = [
    "AGENCIES",
    "AGENCY_KINDS",
    "ALERT_SOURCES",
    "DEPARTURE_SOURCES",
    "TTC_KINDS",
    "TOOLSET",
    "TransitAlertsParams",
    "TransitDeparturesParams",
    "TransitFeedsParams",
    "TransitNearbyParams",
    "TransitRealtimeParams",
    "TransitTtcParams",
    "plugin",
    "transit",
    "transit_alerts",
    "transit_alerts_cli",
    "transit_departures",
    "transit_departures_cli",
    "transit_feeds",
    "transit_feeds_cli",
    "transit_nearby",
    "transit_nearby_cli",
    "transit_realtime",
    "transit_realtime_cli",
    "transit_ttc",
    "transit_ttc_cli",
]
