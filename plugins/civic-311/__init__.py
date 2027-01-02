"""Civic 311 for Eva — Open511 road events and Open311 city 311 service requests."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import RequestsParams, RoadEventsParams, ServicesParams

plugin = Plugin()
TOOLSET = "civic-311"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏛️",
    summary="Civic 311 registry, endpoints and timeout",
)
def civic_status(ctx: ToolCall) -> object:
    """Configured Open511 and Open311 endpoints, city registry and settings.

    Returns {ok, plugin, version, checked_at, open511, cities, verified_cities,
    link_only_cities, unavailable_cities, settings, timeout_seconds,
    settings_errors, notes}. Makes no network request. Each city carries status
    (verified|link_only|unavailable), verified flag, verified_at, base_url (only
    when verified), portal_url and notes. The built-in registry marks Boston,
    Chicago and San Francisco verified; Montreal and Vancouver link_only; Ottawa,
    Surrey and Toronto unavailable because their previously listed Open311
    endpoints failed a live check.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚧",
    summary="Open511 road events (DriveBC by default)",
)
def civic_road_events(ctx: ToolCall, args: RoadEventsParams) -> object:
    """Active road events from Open511, DriveBC (British Columbia) by default.

    Queries {open511_base}/events?format=json&status=ACTIVE&limit=N with an
    optional jurisdiction filter and bbox. `jurisdiction` defaults to 'bc'
    (DriveBC jurisdiction id 'drivebc.ca'); 'all' omits the filter; any other
    value must be an Open511 jurisdiction id. With a custom open511_base and
    jurisdiction omitted no jurisdiction filter is sent. `bbox` is
    'min_lon,min_lat,max_lon,max_lat'. `limit` is 1-50 (default 20).

    Returns {ok, fetched_at, source, base_url, jurisdiction, count, retrieved,
    skipped, events, query, note}. Each event is normalized to {id, road, title,
    description, status, severity, event_type?, lat, lon, updated, url}. Status
    and severity are lower-cased; title is the published headline; LineString
    and Polygon events use their bounding-box centre for lat/lon. Deduplicated
    by id and sorted worst severity first, then most recently updated.
    """
    return _tools.road_events(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📋",
    summary="Open311 service types for a city",
)
def civic_311_services(ctx: ToolCall, args: ServicesParams) -> object:
    """Open311 GeoReport v2 service list (GET /services.json) for one city.

    `city` is a registry key or alias. Built-in verified cities are Boston,
    Chicago and San Francisco. Returns {ok, fetched_at, source, city, label,
    count, services, skipped, source_url, note}; each service is
    {service_code, name, description, group?, type?, metadata?, keywords?}.
    Returns a ToolError with reason link_only, unavailable or no_endpoint when
    the city has no confirmed Open311 endpoint (e.g. Montreal and Vancouver are
    link_only; Toronto, Ottawa and Surrey are unavailable) — never an invented
    URL.
    """
    return _tools.services_lookup(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📞",
    summary="Open311 service requests for a city",
)
def civic_311_requests(ctx: ToolCall, args: RequestsParams) -> object:
    """Open311 GeoReport v2 service requests (GET /requests.json) for one city.

    Query parameters sent: status (default 'open'; 'closed' or 'all' to omit),
    optional service_code, page=1 and page_size=limit (1-50, default 20).
    Returns {ok, fetched_at, source, city, label, count, retrieved, skipped,
    status, requests, query, source_url, note}. Each request is normalized to
    {id, service_code, status, address, lat, lon, requested_at, updated_at,
    description, service_name?}; missing coordinates are null. Deduplicated by
    id and sliced to limit. Returns a ToolError for link_only/unavailable
    cities or upstream Open311 errors.
    """
    return _tools.requests_lookup(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "RequestsParams",
    "RoadEventsParams",
    "ServicesParams",
    "civic_311_requests",
    "civic_311_services",
    "civic_road_events",
    "civic_status",
    "plugin",
]
