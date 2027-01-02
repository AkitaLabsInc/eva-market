"""Nearby Essentials for Eva — nearby public infrastructure via OpenStreetMap Overpass."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import NearbySearchParams

plugin = Plugin()
TOOLSET = "nearby-essentials"


@plugin.tool(toolset=TOOLSET, emoji="🧭", summary="Nearby Essentials endpoints, policy and categories")
def nearby_status(ctx: ToolCall) -> object:
    """Report Overpass endpoints, usage policy, timeout, limits and categories (no network).

    Returns {ok, plugin, version, keyless, sources, policy, categories, category_count,
    attribution, caveats, notes}. The service is keyless and sends a descriptive
    User-Agent ("Eva Nearby Essentials/0.1"); each search makes at most 2 HTTP requests
    (primary overpass-api.de plus an optional kumi.systems mirror fallback) with a 25 s
    query timeout and an 8 MiB response cap. OpenStreetMap data is ODbL 1.0. Not an
    emergency service — call local emergency numbers.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🗂️", summary="List supported nearby categories and OSM tags")
def nearby_categories(ctx: ToolCall) -> object:
    """List the supported nearby categories with their OpenStreetMap tags and notes (no network).

    Returns {ok, count, categories: [{id, label, osm_tags, note}], attribution, caveats,
    notes}. Categories: hospital (amenity=hospital), clinic (amenity=clinic), pharmacy
    (amenity=pharmacy), aed (emergency=defibrillator — verified OSM tag; emergency=aed
    has zero uses), fire_station (amenity=fire_station), police (amenity=police), toilets
    (amenity=toilets), drinking_water (amenity=drinking_water), playground
    (leisure=playground), charging_station (amenity=charging_station), shelter
    (amenity=shelter), bicycle_repair (amenity=bicycle_repair_station).
    """
    return _tools.categories(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📍", summary="Find nearby essential places from OpenStreetMap")
def nearby_search(ctx: ToolCall, args: NearbySearchParams) -> object:
    """Find nearby public infrastructure around a latitude/longitude via OpenStreetMap Overpass (keyless).

    `category` must be one supported category (single category, e.g. "pharmacy"; see
    nearby_categories). `radius_m` is 100-5000 metres (default 700) and `limit` is 1-50
    (default 20). Coordinates are validated; the Overpass QL query is built only from
    validated numbers and the allowlisted category tag filter (no caller text).

    Returns {ok, query, count, candidates, results, endpoint, fallback_used,
    http_attempts, attribution, caveats, note}. Each result is {osm_type, osm_id, name,
    category, lat, lon, address_short, phone, opening_hours, wheelchair, website,
    osm_url, distance_m}, sorted by Haversine distance and trimmed to limit (up to 50
    candidates are requested from Overpass). Ways and relations use their center point.

    Data is © OpenStreetMap contributors, ODbL 1.0; completeness varies and phone,
    opening_hours and wheelchair tags may be missing or stale. Not an emergency
    service — call local emergency numbers. Overpass is a shared service; do not poll.
    """
    return _tools.search(ctx.services, args)


_cli.register(plugin)

__all__ = [
    "TOOLSET",
    "NearbySearchParams",
    "nearby_categories",
    "nearby_search",
    "nearby_status",
    "plugin",
]
