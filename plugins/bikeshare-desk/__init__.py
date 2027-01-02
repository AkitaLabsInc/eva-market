"""Bike Share Desk for Eva — public GBFS feeds and the TfL BikePoint API."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import BikeshareStationParams, BikeshareStationsParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "bikeshare-desk"


@plugin.tool(toolset=TOOLSET, emoji="🚲", summary="Bike Share Desk sources, feeds and caveats")
def bikeshare_status(ctx: ToolCall) -> object:
    """Bike Share Desk sources, verified cities, feed versions, cache TTL note and caveats (no network).

    Returns {ok, plugin, version, keyless, verified_date, coverage, cities, cache,
    timeout_seconds, gbfs_docs, caveats, notes}. `cities` lists each supported city key
    with name, operator, source (gbfs or tfl), discovery_url, feed_version,
    stations_observed, feed_ttl_observed_seconds and notes. Verified live 2027-01-02:
    NYC Citi Bike (GBFS 1.1), Toronto Bike Share (GBFS 2.3), Montréal BIXI (discovery
    omits version), Chicago Divvy (GBFS 1.1), Vancouver Mobi by Rogers (GBFS 2.2 at
    gbfs.kappa.fifteen.eu) and London Santander Cycles (TfL BikePoint API).

    Caveats: availability changes minute by minute; e-bike counts are optional and
    omitted when a feed does not report them; data comes from the third-party system
    operators and can lag; feeds are fetched live per call (no cache — respect each
    GBFS feed's ttl). bikeshare_status itself makes no network request.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🏙️", summary="List supported bike-share cities")
def bikeshare_cities(ctx: ToolCall) -> object:
    """List the bike-share cities this plugin supports (offline; no network).

    Returns {ok, count, verified_date, cities, note}. Each city is {key, name, operator,
    source, discovery_url, feed_version, stations_observed,
    feed_ttl_observed_seconds, site_url, verified, notes}. Supported keys: nyc
    (Citi Bike), toronto (Bike Share Toronto), montreal (BIXI), chicago (Divvy),
    vancouver (Mobi by Rogers), london (Santander Cycles / TfL BikePoint).
    """
    return _tools.cities(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📍", summary="List bike-share stations and availability")
def bikeshare_stations(ctx: ToolCall, args: BikeshareStationsParams) -> object:
    """List station availability for a supported city, with optional name search and nearby filter.

    `city` is required (nyc, toronto, montreal, chicago, vancouver, london). Optional
    `query` matches a case-insensitive substring of the station name. Optional `lat` and
    `lon` (decimal degrees, both required together) add `distance_m` to every station and
    sort nearest-first; `radius_m` (1-100000, requires lat/lon) keeps only stations within
    that distance. `limit` is 1-30 (default 10; larger values are capped at 30).

    Fetches live: the city's GBFS discovery file, station_information and station_status
    (plus vehicle_types when e-bike counts need it), or the full TfL /BikePoint/ list for
    London. Returns {ok, city, city_name, operator, source, feed_version, query, lat, lon,
    radius_m, limit, count, matched, stations, feed_ttl_seconds, feed_last_updated,
    ebikes_source, retrieved_at, note}. Each station is {city, station_id, name, lat, lon,
    bikes_available?, ebikes_available?, docks_available?, capacity?, renting?,
    returning?, last_reported?, distance_m?} where last_reported is ISO 8601 UTC and
    optional fields are omitted when the feed does not report them. `matched` counts
    stations before limit; an empty list is a normal result with `empty_note`.

    Errors (ToolError): unknown_city, invalid_coordinates, invalid_radius, invalid_limit,
    network, http, not_found, rate_limited, bad_upstream_response, too_large.
    Availability changes minute by minute — never promise a bike or dock will be there.
    """
    return _tools.stations(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🚴", summary="One bike-share station's availability")
def bikeshare_station(ctx: ToolCall, args: BikeshareStationParams) -> object:
    """Fetch one bike-share station's normalized availability for a supported city.

    `city` is required. `station_id` is a station id from bikeshare_stations; for London
    use a TfL BikePoint id such as BikePoints_1 (the bare number 1 is accepted too). GBFS
    station ids are case-sensitive.

    Returns {ok, city, city_name, operator, source, feed_version, station, retrieved_at,
    note} (plus feed_ttl_seconds, feed_last_updated and ebikes_source for GBFS cities).
    `station` is the same normalized record as bikeshare_stations:
    {city, station_id, name, lat, lon, bikes_available?, ebikes_available?,
    docks_available?, capacity?, renting?, returning?, last_reported?, distance_m?}.
    A missing station or unknown TfL BikePoint id returns ToolError `not_found`.
    """
    return _tools.station(ctx.services, args)


__all__ = [
    "TOOLSET",
    "BikeshareStationParams",
    "BikeshareStationsParams",
    "plugin",
    "bikeshare_cities",
    "bikeshare_station",
    "bikeshare_stations",
    "bikeshare_status",
]
