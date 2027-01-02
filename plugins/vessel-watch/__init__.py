"""Vessel Watch for Eva — MarineTraffic AIS vessel lookup and area watch.

Tools (toolset ``vessel``):
- ``vessel_status``   key configuration, endpoints, limits and caveats (never the key)
- ``vessel_lookup``   look up a vessel by name, 7-digit IMO or 9-digit MMSI
- ``vessel_nearby``   vessels in a lat/lon bounding box or within a radius of a point

CLI: ``eva vessel status | lookup | nearby``.

Data comes from the MarineTraffic AIS Data API (Kpler) at
https://services.marinetraffic.com/api using the documented ``shipsearch``,
``exportvessel`` (v6) and legacy ``exportvessels`` (v8 dynamic bounding box)
services. A paid MarineTraffic API key is required, from the
``marinetraffic_api_key`` plugin setting or ``MARINETRAFFIC_API_KEY`` (environment
or profile secret); without one, lookup and nearby return a ToolError and status
reports ``configured: false``. Requests are read-only HTTPS GETs from the standard
library with a timeout and body cap; the key travels in the URL path as the API
requires and is never logged, echoed or returned.

Endpoints and response shapes follow the published OpenAPI reference
(servicedocs.marinetraffic.com) checked 2027-01-02; offline tests use fixtures,
and an unauthenticated invalid-key probe returned HTTP 401. AIS coverage is not
universal and nothing here is for navigation, search-and-rescue, safety or
operational use.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import LookupParams, NearbyParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "vessel"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚢",
    summary="Show MarineTraffic AIS configuration status",
)
def vessel_status(ctx: ToolCall) -> object:
    """Report MarineTraffic AIS key configuration, endpoints, limits and caveats.

    Returns {ok, configured, api_key_source, provider, paid_api, endpoints, limits,
    request_timeout_seconds, docs_url, verified_against, notes}. `configured` is
    true when a key is found in the `marinetraffic_api_key` plugin setting
    (`settings.marinetraffic_api_key`), the MARINETRAFFIC_API_KEY environment
    variable (`env:MARINETRAFFIC_API_KEY`) or profile secrets
    (`secrets:MARINETRAFFIC_API_KEY`); the key itself is never returned. This tool
    works with configured=false; `vessel_lookup` and `vessel_nearby` return a
    ToolError until a key is configured.

    MarineTraffic AIS API (Kpler) is a paid commercial service with contract
    limits (plus a 100 requests/minute technical cap). Endpoints were checked
    against the published AIS Data API Reference (OpenAPI 3.0.2) on 2027-01-02;
    tests are fixture-based because live calls require a key.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Look up a vessel by name, IMO or MMSI",
)
def vessel_lookup(ctx: ToolCall, args: LookupParams) -> object:
    """Look up a vessel by name, 7-digit IMO or 9-digit MMSI and get its latest position.

    `query` is a vessel name (at least 3 characters), a 7-digit IMO or a 9-digit
    MMSI; `kind='auto'` detects 7-digit IMO, 9-digit MMSI, and labels like
    'IMO 9241061' or 'MMSI 310627000', treating anything else as a name. Use
    `kind='name'|'imo'|'mmsi'` to force a kind. Name search uses MarineTraffic's
    shipsearch endpoint (active vessels only, up to 100 matches, exact matches
    first). With `include_position=true` (default) each returned match triggers
    one exportvessel position request, so a name lookup costs 1 + N API calls;
    `include_position=false` skips positions to save plan quota. `limit` defaults
    to 5 (max 50, further clamped by the plugin max_limit setting), and
    `timespan_minutes` (1-2880; omit for the API default of 5 minutes) caps how old
    a position may be.

    Returns {ok, found, query: {kind, value}, count, matched, truncated, limit,
    include_position, vessels, notes, provider, disclosure}. `matched` is the
    number of search results before `limit`; `truncated` is true when more existed.
    Each vessel is normalized to {mmsi, imo, name, flag, country, type, ship_id,
    callsign, lat, lon, speed, course, heading, destination, eta, nav_status,
    last_seen, position_source, marinetraffic_url}; fields the provider does not
    publish are null (lat/lon are null when no recent position was returned within
    the timespan), `speed` is in knots (converted from MarineTraffic's knots x10),
    and `last_seen` is the provider's UTC timestamp string. `found:false` means
    the search returned no vessel — not proof the vessel does not exist.

    A missing API key, invalid arguments, auth/rate-limit errors and provider
    failures are returned as ToolError with a scalar `reason` (missing_api_key,
    invalid_arguments, auth, rate_limited, network_error, provider_error, ...).
    AIS coverage has gaps; data is not for navigation, safety or operational use.
    """
    return _tools.handle_lookup(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗺️",
    summary="Vessels in a bounding box or within a radius of a point",
)
def vessel_nearby(ctx: ToolCall, args: NearbyParams) -> object:
    """Find vessels with recent positions in a bounding box or around a point.

    Provide either all four bounding-box bounds (`lamin`, `lomin`, `lamax`,
    `lomax`, with lamin < lamax and lomin < lomax; antimeridian crossing is not
    supported) or a centre (`lat`, `lon`) with an optional `radius_km` (default 25,
    1-250). A radius is converted to a latitude/longitude bounding box around the
    point before querying; it is a box, not a circle, and a radius whose box would
    cross the antimeridian is rejected. Do not mix the two forms. `limit` defaults
    to 25 (max 50, further clamped by the plugin max_limit setting) and
    `timespan_minutes` (1-2880; omit for the API default of 5 minutes) caps how
    old a position may be.

    The query uses MarineTraffic's documented legacy exportvessels v8 dynamic
    bounding-box endpoint with msgtype=extended (the spec marks it legacy; the
    newer Kpler endpoint requires Customer Success Manager access).

    Returns {ok, query: {mode, lat?, lon?, radius_km?, lamin, lomin, lamax, lomax,
    timespan_minutes, limit}, count, matched, truncated, limit, vessels, notes,
    provider, disclosure}. Vessels are the same normalized shape as vessel_lookup
    plus `distance_km` from the centre (the point or the bounding-box centre),
    sorted nearest first and cut to `limit`; rows without a usable position are
    skipped and counted in `notes`. `matched` is how many positioned vessels the
    provider returned before `limit`; `truncated` is true when more existed.

    A missing API key, invalid bounds/radius, auth/rate-limit errors and provider
    failures are returned as ToolError with a scalar `reason`. Area queries can be
    expensive against a paid plan; AIS coverage has gaps and nothing here is for
    navigation, search-and-rescue, safety or operational use.
    """
    return _tools.handle_nearby(ctx.services, args)


__all__ = [
    "LookupParams",
    "NearbyParams",
    "TOOLSET",
    "plugin",
    "vessel_lookup",
    "vessel_nearby",
    "vessel_status",
]
