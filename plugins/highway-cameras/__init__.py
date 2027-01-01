"""Highway Cameras for Eva — Ontario 511 camera search, proximity lookup, info and snapshots.

Tools (toolset ``cameras``):
- ``cameras_search``    search Ontario 511 camera sites by roadway, location words or free text
- ``cameras_near``      cameras within a radius of a place name (Nominatim geocode) or lat/lon
- ``camera_snapshot``   download one camera view as a JPEG into the plugin data directory
- ``camera_info``       full details and views for one camera (id, source id, image id or name)

CLI: ``eva highway-cameras search | near | info | snapshot``.

Data comes from Ontario 511's public camera feed (``https://511on.ca``): the keyless paged
``List/GetData/Cameras`` JSON list, or the documented ``/api/v2/get/cameras`` endpoint when
the optional ``ONTARIO_511_API_KEY`` is set. Place names are geocoded with OpenStreetMap
Nominatim only when asked. Every result carries the required Ontario 511 attribution; no
logo is used or bundled.
"""

from __future__ import annotations

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .service import (
    DEFAULT_NEAR_LIMIT,
    DEFAULT_RADIUS_KM,
    DEFAULT_SEARCH_LIMIT,
)
from .tools import (
    CameraInfoParams,
    CameraNearParams,
    CameraSearchParams,
    CameraSnapshotParams,
)

plugin = Plugin()

TOOLSET = "cameras"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Search Ontario 511 highway cameras",
)
def cameras_search(ctx: ToolCall, args: CameraSearchParams) -> object:
    """Search Ontario 511 highway camera sites by roadway, location words or free text.

    Filters (all optional, combined with AND): `query` is free text matched against a
    camera's location, roadway, source id, county, region, feed source and view
    descriptions (ranked by match strength); `roadway` matches roadway names such as
    'Highway 401', '401', 'QEW' or 'Gardiner Expressway'; `location` requires every word
    to appear in the location text; `region` is one of Central, Eastern, Northeastern,
    Northwestern or Southwestern; `county` requires every word to appear in the county
    name. With no filters it lists cameras in catalogue order. `limit` (1-200, default 25)
    and `offset` page through matches; `refresh` bypasses the cached catalogue.

    Returns {attribution, catalog, total_catalog, total, count, offset, limit, cameras}.
    `total` counts all matching cameras before limit/offset; `count` is len(cameras).
    `catalog` is {source ('public_list' or 'api_v2'), fetched_at, cache_age_seconds,
    cached, stale, cache_error, notice, record_count, skipped_records}. Each camera is
    {id, source_id, source, type, roadway, direction, location, county, region, latitude,
    longitude, view_count, available_view_count, default_image_id, views}. Each view is
    {image_id, description, image_url (https://511on.ca/map/Cctv/<image_id>), available,
    disabled, blocked}. `id` is the camera-site id to pass to camera_info or
    camera_snapshot; `image_id` selects one view (some cameras have several, e.g. 'Looking
    North' / 'Looking South' / 'Toronto Bound').

    Ontario 511 publishes `direction` as 'Unknown' and `city` empty for every camera today,
    so use county/region for geography. Listings reflect the feed's state as of `fetched_at`
    (cached for catalog_cache_ttl_seconds, default 6 h); cameras may be offline, missing or
    stale, and a snapshot image is only fetched by camera_snapshot. Contains information
    licensed under the Open Government Licence - Ontario; attribution: Ontario 511
    (https://511on.ca)."""
    return _tools.handle_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📍",
    summary="Ontario 511 cameras near a place or coordinate",
)
def cameras_near(ctx: ToolCall, args: CameraNearParams) -> object:
    """Ontario 511 highway cameras within a radius of a place name or latitude/longitude.

    Provide either `place` (a place name geocoded through OpenStreetMap Nominatim, e.g.
    'Barrie, Ontario' — Ontario is searched first, then worldwide if nothing matches in
    Canada) OR both `lat` and `lon` in decimal degrees. `radius_km` is the great-circle
    radius (0.5-500 km, default 25) and `limit` caps the nearest results returned (1-200,
    default 20). `refresh` bypasses the cached camera catalogue and cached geocode.

    Returns {attribution, geocode_attribution, catalog, place, resolved_place, latitude,
    longitude, radius_km, total_catalog, total, count, cameras}. Each camera has the same
    fields as cameras_search plus `distance_km` (rounded to 2 decimals, nearest first).
    `resolved_place` is {display_name, latitude, longitude, source: 'nominatim', cached}
    when `place` was used and null for explicit coordinates. Geocoding is approximate to
    the place's mapped centre, and distances are straight-line, not driving distance.
    When `place` is used the result also carries the OpenStreetMap attribution
    '© OpenStreetMap contributors (Nominatim, ODbL)'. Ontario 511 data: Open Government
    Licence - Ontario."""
    return _tools.handle_near(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📷",
    summary="Download one Ontario 511 camera snapshot JPEG",
)
def camera_snapshot(ctx: ToolCall, args: CameraSnapshotParams) -> object:
    """Download the current JPEG snapshot for one Ontario 511 camera view.

    `camera` accepts a camera-site id (e.g. 157 or '157'), a source id (e.g. 'CR-1'), a
    view image id when no camera-site id matches, or a name/location fragment such as
    'Highway 401 near Quinte West RR 33' / 'QEW West of Thompson Road'. A bare number is
    first matched to camera-site ids, then to view image ids. Many cameras have multiple
    views; pass `image_id` (exact, from camera_info views[].image_id) or `view` (a
    description fragment such as 'Looking North', 'Looking West', 'Toronto Bound') to
    choose one — otherwise the first available view is fetched (from the feed, which is
    often 'Looking Down', not a highway direction). `image_id` and `view` are mutually
    exclusive.

    The JPEG is written to <plugin data directory>/snapshots/ as
    camera-<camera_id>-view-<image_id>-<UTC timestamp>.jpg (atomically, one file per call)
    and the absolute file path is returned in `path`. The response is rejected unless it
    is a JPEG (magic bytes and content type checked).

    Returns {attribution, catalog, camera_id, source_id, roadway, location, county,
    region, matched_by, image_id, view_description, image_url, path, bytes, content_type,
    fetched_at}. The snapshot is whatever Ontario 511 was serving at fetched_at — images
    can be dark, occluded, stale or offline, and are not suitable for safety-critical or
    legal use. Source: Ontario 511 (https://511on.ca), Open Government Licence - Ontario."""
    return _tools.handle_snapshot(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🛣️",
    summary="Details and views for one Ontario 511 camera",
)
def camera_info(ctx: ToolCall, args: CameraInfoParams) -> object:
    """Full details and view list for one Ontario 511 camera.

    `camera` accepts a camera-site id (e.g. 157 or '157'), a source id (e.g. 'CR-1'), a
    view image id when no camera-site id matches, or a name/location fragment such as 'QEW
    West of Thompson Road'. A bare number is matched to camera-site ids first, then view
    image ids. Names that match several cameras equally well return an `ambiguous` tool
    error listing the closest candidates — pass a full location name or a numeric id
    instead. Unknown names return `not_found`.

    Returns {attribution, catalog, matched_by (site_id | source_id | image_id | name),
    id, source_id, source, type, roadway, direction, location, county, region, state,
    country, latitude, longitude, last_updated, view_count, available_view_count,
    default_image_id, views}. Each view has {image_id, description, image_url, available,
    disabled, blocked}; view descriptions are often empty in the feed. Pass a camera ref
    and optionally a view to camera_snapshot to download the image. Data is as published by
    Ontario 511 (https://511on.ca) under the Open Government Licence - Ontario."""
    return _tools.handle_info(ctx.services, args)


# ── CLI: eva highway-cameras search | near | info | snapshot ───────────────────


@plugin.cli_command(
    "highway-cameras",
    "Ontario 511 highway cameras: search, near, info, snapshot",
)
def highway_cameras(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "highway-cameras search",
    "Search Ontario 511 cameras by roadway, location or free text",
    arguments=(
        CliArgument("query", help="Free-text query (optional)", optional=True),
        CliArgument("--roadway", help="Roadway filter, e.g. 'Highway 401' or 'QEW'"),
        CliArgument("--location", help="Words that must appear in the location"),
        CliArgument(
            "--region",
            help="Region: Central, Eastern, Northeastern, Northwestern or Southwestern",
        ),
        CliArgument("--county", help="Words that must appear in the county name"),
        CliArgument(
            "--limit", kind=int, default=DEFAULT_SEARCH_LIMIT, help="Maximum cameras to show"
        ),
        CliArgument("--offset", kind=int, default=0, help="Matching cameras to skip"),
        CliArgument("--refresh", flag=True, help="Bypass the cached camera catalogue"),
        CliArgument("--json", flag=True, help="Print JSON"),
    ),
)
def highway_cameras_search(ctx: CliContext, args) -> CliResult:
    return _cli.search(ctx, args)


@plugin.cli_command(
    "highway-cameras near",
    "Cameras near a place name or latitude/longitude",
    arguments=(
        CliArgument("place", help="Place name to geocode (or use --lat and --lon)", optional=True),
        CliArgument("--lat", kind=float, help="Latitude (-90 to 90)"),
        CliArgument("--lon", kind=float, help="Longitude (-180 to 180)"),
        CliArgument(
            "--radius-km",
            kind=float,
            default=DEFAULT_RADIUS_KM,
            help="Search radius in kilometres (default 25)",
        ),
        CliArgument(
            "--limit", kind=int, default=DEFAULT_NEAR_LIMIT, help="Maximum cameras to show"
        ),
        CliArgument("--refresh", flag=True, help="Bypass cached catalogue and geocode"),
        CliArgument("--json", flag=True, help="Print JSON"),
    ),
)
def highway_cameras_near(ctx: CliContext, args) -> CliResult:
    return _cli.near(ctx, args)


@plugin.cli_command(
    "highway-cameras info",
    "Details and views for one camera",
    arguments=(
        CliArgument("camera", help="Camera site id, source id, image id or name"),
        CliArgument("--refresh", flag=True, help="Bypass the cached camera catalogue"),
        CliArgument("--json", flag=True, help="Print JSON"),
    ),
)
def highway_cameras_info(ctx: CliContext, args) -> CliResult:
    return _cli.info(ctx, args)


@plugin.cli_command(
    "highway-cameras snapshot",
    "Download one camera view as a JPEG",
    arguments=(
        CliArgument("camera", help="Camera site id, source id, image id or name"),
        CliArgument("--image-id", kind=int, help="Exact view image id to fetch"),
        CliArgument("--view", help="View description fragment, e.g. 'Looking North'"),
        CliArgument("--refresh", flag=True, help="Bypass the cached camera catalogue"),
        CliArgument("--json", flag=True, help="Print JSON"),
    ),
)
def highway_cameras_snapshot(ctx: CliContext, args) -> CliResult:
    return _cli.snapshot(ctx, args)


__all__ = [
    "CameraInfoParams",
    "CameraNearParams",
    "CameraSearchParams",
    "CameraSnapshotParams",
    "TOOLSET",
    "camera_info",
    "camera_snapshot",
    "cameras_near",
    "cameras_search",
    "highway_cameras",
    "highway_cameras_info",
    "highway_cameras_near",
    "highway_cameras_search",
    "highway_cameras_snapshot",
    "plugin",
]
