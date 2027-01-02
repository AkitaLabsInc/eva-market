"""Flightradar for Eva — live aircraft from free community ADS-B feeds.

Tools (toolset ``flights``):
- ``flights_near``       aircraft within a radius (km) of a latitude/longitude
- ``flights_box``        aircraft inside a lat/lon bounding box
- ``flight_lookup``      live aircraft by ICAO hex, callsign or registration
- ``flights_military``   military-flagged aircraft worldwide or near a point
- ``flight_airport``     aircraft around an airport code (IATA or ICAO)

CLI: ``eva flightradar near|box|lookup|military|airport``.

Sources: adsb.lol v2 (api.adsb.lol: ``/v2/point``, ``/v2/hex``, ``/v2/callsign``,
``/v2/reg``, ``/v2/mil``) is primary; OpenSky's ``/api/states/all`` supplies bounding-box
queries and acts as fallback for point searches. Optional OAuth client credentials
(``EVA_OPENSKY_CLIENT_ID`` / ``EVA_OPENSKY_CLIENT_SECRET``) and an optional adsb.lol API key
(``EVA_ADSB_LOL_API_KEY``) are read from Eva secrets and never logged or echoed. Responses are
cached in one SQLite file under ``services.data_dir``.

Community ADS-B coverage is uneven: aircraft can be missing, stale or misattributed. Nothing
here is for operational, navigation, or safety use. FlightRadar24's API is not free and is not
used.
"""

from __future__ import annotations

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import AirportParams, BoxParams, LookupParams, MilitaryParams, NearParams

plugin = Plugin()

TOOLSET = "flights"


@plugin.tool(
    toolset=TOOLSET,
    emoji="✈️",
    summary="Live aircraft near a latitude/longitude",
)
def flights_near(ctx: ToolCall, args: NearParams) -> object:
    """Find aircraft currently broadcasting near a latitude/longitude point.

    `radius_km` defaults to 50 and may not exceed 463 km (250 nm, adsb.lol's /v2/point
    limit). `source='auto'` asks adsb.lol first and falls back to OpenSky if adsb.lol fails;
    'adsb.lol' or 'opensky' forces one source. Aircraft are sorted nearest first and cut to
    `limit` (default 25, max 200).

    Returns {query, count, matched, total_reported, truncated, limit, aircraft, source,
    source_time, fetched_at, cached, rate_limit_remaining, notes, disclosure}. `count` is
    the number of rows in `aircraft`; `matched` is how many met the query before `limit`;
    `total_reported` is the source's own pre-filter count; `source_time` is the snapshot
    timestamp reported by the source (UTC ISO); `fetched_at` is when this plugin fetched or
    cached it; `cached` is true when served from the local cache; `notes` records fallbacks
    or warnings.

    Each aircraft is {hex, callsign, registration, aircraft_type, category, lat, lon,
    alt_baro_ft, alt_geom_ft, on_ground, ground_speed_kt, track_deg, vertical_rate_fpm,
    squawk, emergency, military, spi, origin_country, seen_pos_seconds, seen_seconds,
    position_source, source, distance_km, bearing_deg}. Fields a source does not publish are
    null (for example OpenSky has no registration or aircraft type). Distance and bearing
    are relative to the requested point.

    Data comes from community ADS-B feeds (adsb.lol and OpenSky — not FlightRadar24):
    coverage varies by region and time, aircraft may be missing, stale or misattributed,
    and nothing here is for operational, navigation, emergency or safety use."""
    return _tools.handle_near(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="✈️",
    summary="Live aircraft inside a lat/lon bounding box",
)
def flights_box(ctx: ToolCall, args: BoxParams) -> object:
    """Find aircraft currently inside a latitude/longitude bounding box.

    Bounds must satisfy lamin < lamax and lomin < lomax; boxes that cross the antimeridian
    are not supported (split them or use flights_near). `source='auto'` asks OpenSky first
    (native bounding-box support) and falls back to adsb.lol only when the box fits inside
    adsb.lol's 250 nm circle; forcing 'adsb.lol' on a larger box is an invalid-argument
    error. Aircraft are sorted by distance from the box centre and cut to `limit`
    (default 50, max 200).

    Returns the same envelope as flights_near: {query (with lamin/lomin/lamax/lomax and
    centre), count, matched, total_reported, truncated, limit, aircraft, source, source_time,
    fetched_at, cached, rate_limit_remaining, notes, disclosure}. Aircraft carry the same
    normalized fields; distance_km and bearing_deg are relative to the box centre. OpenSky
    rows have null registration/aircraft_type; adsb.lol rows include them.

    Community ADS-B feeds only (not FlightRadar24): coverage gaps are normal and data is
    not for operational, navigation, or safety use."""
    return _tools.handle_box(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Look up live aircraft by hex, callsign or registration",
)
def flight_lookup(ctx: ToolCall, args: LookupParams) -> object:
    """Look up currently broadcasting aircraft by exactly one identifier.

    Provide exactly one of `hex` (6 hex characters, e.g. '406947'), `callsign` (e.g.
    'BAW15') or `registration` (e.g. 'G-STBG' or 'N12345'). The three values are
    case-insensitive. `provider` chooses the feed: 'adsb' (adsb.lol, the default), 'opensky'
    (OpenSky `/api/states/all` state vectors) or 'auto' (adsb.lol first, OpenSky on failure).
    Omit it to use the `flight_provider` plugin setting (default 'adsb', preserving the
    original adsb.lol-only behaviour). OpenSky hex lookups send `icao24`; OpenSky has no
    callsign filter, so callsign lookups scan all current state vectors (a larger request and
    more credits), and OpenSky state vectors carry no registration — requesting
    provider='opensky' with registration, or auto fallback for a registration lookup, returns
    an error explaining that.

    Returns {query: {kind, value, source_requested}, found, count, matched, total_reported,
    truncated (always false — every match is returned), aircraft, source, source_time,
    fetched_at, cached, rate_limit_remaining, notes, disclosure}. `found` is false and
    `aircraft` is empty when nothing is currently broadcasting that identifier — that is a
    normal result, not an error. Matching can return more than one aircraft (for example a
    reused callsign); aircraft without a current position still appear with null lat/lon.
    Fields are the same normalized shape as flights_near (distance_km and bearing_deg are
    null). OpenSky rows have null registration, aircraft_type, category and emergency, and
    `origin_country` is filled; adsb.lol rows include registration and type.

    Community ADS-B feeds (adsb.lol / OpenSky; not FlightRadar24): an absent result does not
    prove an aircraft is not there — receivers may simply not cover it. OpenSky is an
    anonymous community feed, not official radar. Not for operational or safety use."""
    return _tools.handle_lookup(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🪖",
    summary="Military-flagged aircraft from adsb.lol",
)
def flights_military(ctx: ToolCall, args: MilitaryParams) -> object:
    """List military-flagged aircraft currently tracked by adsb.lol (/v2/mil).

    Omit lat/lon for the worldwide list (sorted by hex), or give both lat and lon to keep
    only aircraft within `radius_km` of that point (default radius 100 km; max 463 km) —
    those are sorted nearest first and cut to `limit` (default 50, max 200). radius_km
    without lat/lon is an invalid-argument error. OpenSky has no military flag, so there is
    no fallback source; if adsb.lol is unavailable the tool returns an error.

    Returns the same envelope shape as flights_near, with query {lat, lon, radius_km,
    limit, source_requested} and normalized aircraft records (source 'adsb.lol',
    military=true). The flag comes from adsb.lol's aircraft database (dbFlags bit 1), so
    markings are incomplete: some military or state operators are unflagged and some flagged
    aircraft are not military.

    Community ADS-B feeds only (not FlightRadar24); coverage varies. Not for operational,
    navigation, or safety use."""
    return _tools.handle_military(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🛬",
    summary="Live aircraft around an airport code",
)
def flight_airport(ctx: ToolCall, args: AirportParams) -> object:
    """Find aircraft currently near an airport, given its IATA or ICAO code.

    `airport` accepts a 3-letter IATA code ('LHR') or 4-letter ICAO code ('EGLL'),
    case-insensitive. The code is resolved against a bundled OurAirports-derived table of
    3,264 scheduled-service airports (no network request for the code itself); an unknown or
    malformed code is an error. Aircraft within `radius_km` (default 15, max 463) are
    fetched with the same source policy as flights_near: 'auto' tries adsb.lol then OpenSky,
    and 'adsb.lol'/'opensky' force one source. Sorted nearest first, cut to `limit`
    (default 25, max 200).

    Returns {airport: {icao, iata, name, city, country, lat, lon, elevation_ft,
    matched_code, code_kind}, query, count, matched, total_reported, truncated, limit,
    aircraft, source, source_time, fetched_at, cached, rate_limit_remaining, notes,
    disclosure}. Aircraft fields match flights_near; distance_km and bearing_deg are
    relative to the airport coordinates.

    Community ADS-B feeds (adsb.lol / OpenSky; not FlightRadar24): coverage gaps are normal
    and nothing here is for operational, navigation, or safety use."""
    return _tools.handle_airport(ctx.services, args)


# ── CLI: eva flightradar near | box | lookup | military | airport ─────────────


@plugin.cli_command("flightradar", "Live aircraft from community ADS-B feeds")
def flightradar(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "flightradar near",
    "Aircraft within a radius (km) of a latitude/longitude",
    arguments=(
        CliArgument("lat", kind=float, help="Centre latitude in decimal degrees (-90 to 90)"),
        CliArgument("lon", kind=float, help="Centre longitude in decimal degrees (-180 to 180)"),
        CliArgument("--radius-km", kind=float, default=50.0, help="Search radius in km (default 50, max 463)"),
        CliArgument("--limit", kind=int, default=25, help="Maximum aircraft to show (default 25, max 200)"),
        CliArgument(
            "--source",
            choices=("auto", "adsb.lol", "opensky"),
            default="auto",
            help="Source policy (default auto: adsb.lol then OpenSky)",
        ),
        CliArgument("--json", flag=True, help="Print JSON instead of a table"),
    ),
)
def flightradar_near(ctx: CliContext, args) -> CliResult:
    return _cli.near(ctx, args)


@plugin.cli_command(
    "flightradar box",
    "Aircraft inside a lat/lon bounding box",
    arguments=(
        CliArgument("lamin", kind=float, help="Southern latitude bound (-90 to 90)"),
        CliArgument("lomin", kind=float, help="Western longitude bound (-180 to 180)"),
        CliArgument("lamax", kind=float, help="Northern latitude bound (-90 to 90)"),
        CliArgument("lomax", kind=float, help="Eastern longitude bound (-180 to 180)"),
        CliArgument("--limit", kind=int, default=50, help="Maximum aircraft to show (default 50, max 200)"),
        CliArgument(
            "--source",
            choices=("auto", "adsb.lol", "opensky"),
            default="auto",
            help="Source policy (default auto: OpenSky then adsb.lol if the box fits)",
        ),
        CliArgument("--json", flag=True, help="Print JSON instead of a table"),
    ),
)
def flightradar_box(ctx: CliContext, args) -> CliResult:
    return _cli.box(ctx, args)


@plugin.cli_command(
    "flightradar lookup",
    "Live aircraft by ICAO hex, callsign or registration",
    arguments=(
        CliArgument("value", help="Hex address, callsign or registration to look up"),
        CliArgument(
            "--kind",
            choices=("auto", "hex", "callsign", "registration"),
            default="auto",
            help="Identifier kind (default auto: 6 hex chars = hex, hyphen = registration, else callsign)",
        ),
        CliArgument(
            "--provider",
            choices=("adsb", "opensky", "auto"),
            help="Lookup provider (default: flight_provider setting, initially adsb)",
        ),
        CliArgument("--json", flag=True, help="Print JSON instead of a table"),
    ),
)
def flightradar_lookup(ctx: CliContext, args) -> CliResult:
    return _cli.lookup(ctx, args)


@plugin.cli_command(
    "flightradar military",
    "Military-flagged aircraft worldwide or near a point (adsb.lol)",
    arguments=(
        CliArgument("--lat", kind=float, help="Optional centre latitude for a radius filter"),
        CliArgument("--lon", kind=float, help="Optional centre longitude for a radius filter"),
        CliArgument("--radius-km", kind=float, help="Filter radius in km with --lat/--lon (default 100)"),
        CliArgument("--limit", kind=int, default=50, help="Maximum aircraft to show (default 50, max 200)"),
        CliArgument("--json", flag=True, help="Print JSON instead of a table"),
    ),
)
def flightradar_military(ctx: CliContext, args) -> CliResult:
    return _cli.military(ctx, args)


@plugin.cli_command(
    "flightradar airport",
    "Aircraft around an airport code (IATA or ICAO)",
    arguments=(
        CliArgument("code", help="IATA (3-letter) or ICAO (4-letter) airport code, e.g. LHR or EGLL"),
        CliArgument("--radius-km", kind=float, default=15.0, help="Search radius in km (default 15, max 463)"),
        CliArgument("--limit", kind=int, default=25, help="Maximum aircraft to show (default 25, max 200)"),
        CliArgument(
            "--source",
            choices=("auto", "adsb.lol", "opensky"),
            default="auto",
            help="Source policy (default auto: adsb.lol then OpenSky)",
        ),
        CliArgument("--json", flag=True, help="Print JSON instead of a table"),
    ),
)
def flightradar_airport(ctx: CliContext, args) -> CliResult:
    return _cli.airport(ctx, args)


__all__ = [
    "AirportParams",
    "BoxParams",
    "LookupParams",
    "MilitaryParams",
    "NearParams",
    "TOOLSET",
    "flight_airport",
    "flight_lookup",
    "flights_box",
    "flights_military",
    "flights_near",
    "flightradar",
    "flightradar_airport",
    "flightradar_box",
    "flightradar_lookup",
    "flightradar_military",
    "flightradar_near",
    "plugin",
]
