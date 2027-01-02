"""Maps Dispatch for Eva — Mapbox geocoding and driving directions.

Tools (toolset ``maps-dispatch``):
- ``maps_status``   whether a Mapbox token is configured (never the token)
- ``maps_geocode``  forward-geocode a place name or address
- ``maps_route``    driving distance and duration between coordinates or places

CLI: ``eva maps-dispatch status | geocode QUERY | route ORIGIN DESTINATION``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import GeocodeParams, RouteParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "maps-dispatch"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗺️",
    summary="Show Mapbox configuration status",
)
def maps_status(ctx: ToolCall) -> object:
    """Report whether a Mapbox access token is configured, without revealing it.

    The token resolves from the `mapbox_token` plugin setting first, then the
    MAPBOX_TOKEN or MAPBOX_ACCESS_TOKEN environment variable, then the profile's declared
    secrets. Returns {ok, configured, token_present, token_source, services, profile,
    default_geocode_limit, max_geocode_limit, request_timeout_seconds, endpoints,
    privacy}; token_source is settings.mapbox_token, env:<NAME>, secrets:<NAME> or null.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📍",
    summary="Geocode a place with Mapbox",
)
def maps_geocode(ctx: ToolCall, args: GeocodeParams) -> object:
    """Forward-geocode a place name or address with Mapbox geocoding.

    `query` is the place text; `limit` is 1-10 (default 5). Returns {ok, query, count,
    places, provider}. Each place is {id, name, full_name, address, lat, lon, place_type,
    relevance}, converted from Mapbox's [lon, lat] centre to explicit lat/lon numbers.
    A missing token, blank query, invalid limit, provider HTTP error (auth/rate limit)
    or malformed response returns a tool error with a reason; errors never include the
    token.
    """
    return _tools.handle_geocode(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧭",
    summary="Driving distance and time with Mapbox",
)
def maps_route(ctx: ToolCall, args: RouteParams) -> object:
    """Return Mapbox driving distance and duration between two points.

    `origin` and `destination` each accept a 'lat,lon' string (latitude first, e.g.
    '43.6532,-79.3832') or a place name/address, which is geocoded with Mapbox (top
    match). Returns {ok, profile, origin, destination, distance_km, duration_min,
    distance_m, duration_s, geometry, provider}. `origin`/`destination` objects carry
    {input, name, lat, lon, resolved} plus place_id/place_type when geocoded.
    `geometry` is null because the directions request uses overview=false (no route
    GeoJSON is fetched). Driving profile only. Missing token, ambiguous/not-found place
    (place_not_found), invalid coordinates, no route and provider errors return a tool
    error with a reason.
    """
    return _tools.handle_route(ctx.services, args)


__all__ = [
    "GeocodeParams",
    "RouteParams",
    "TOOLSET",
    "maps_geocode",
    "maps_route",
    "maps_status",
    "plugin",
]
