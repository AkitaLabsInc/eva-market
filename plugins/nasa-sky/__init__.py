"""NASA Sky for Eva — APOD, near-Earth objects and Mars rover photos.

Tools (toolset ``nasa-sky``):
- ``nasa_status``  API key source and available services (never the key)
- ``nasa_apod``    Astronomy Picture of the Day for an optional date
- ``nasa_neos``    near-Earth objects for a date range (max 7 days)
- ``nasa_mars``    Mars rover photos for a rover and optional sol

CLI: ``eva nasa status | apod | neos | mars``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import ApodParams, MarsParams, NeosParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "nasa-sky"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚀",
    summary="Show NASA API configuration status",
)
def nasa_status(ctx: ToolCall) -> object:
    """Report the NASA API key source and available services without revealing the key.

    The key is the `api_key` setting (default DEMO_KEY), overridden by NASA_API_KEY
    when the setting is left at DEMO_KEY, then the profile's declared secrets. Returns
    {ok, configured, api_key_source, demo_key, services, rovers, default_rover,
    request_timeout_seconds, notes}; api_key_source is settings.api_key,
    env:NASA_API_KEY, secrets:NASA_API_KEY or default:DEMO_KEY.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌌",
    summary="Fetch NASA Astronomy Picture of the Day",
)
def nasa_apod(ctx: ToolCall, args: ApodParams) -> object:
    """Fetch one NASA Astronomy Picture of the Day entry.

    `date` is optional YYYY-MM-DD between 1995-06-16 and today (UTC); omit it for
    today's entry. Returns {ok, service, date, title, media_type, url, hdurl,
    thumbnail_url, copyright, explanation, explanation_truncated, service_version,
    provider}. `url` is the media URL (image or video embed); `hdurl`/`thumbnail_url`
    may be null (videos have no hdurl). `explanation` is clipped to 4000 characters
    with `explanation_truncated` set. Invalid dates and NASA errors return a tool error
    with a reason; DEMO_KEY is rate-limited.
    """
    return _tools.handle_apod(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="☄️",
    summary="Fetch near-Earth objects from NASA NeoWs",
)
def nasa_neos(ctx: ToolCall, args: NeosParams) -> object:
    """Fetch near-Earth objects (asteroids) for a date range of at most 7 days.

    `start_date` and `end_date` are optional YYYY-MM-DD; when both are omitted the
    range is today (UTC), when only one is given the range is that single day. Windows
    longer than 7 days are rejected. Returns {ok, service, start_date, end_date,
    element_count, returned, truncated, dates, objects, provider}. `dates` maps each
    day to its object count; `objects` (capped at 50, sorted by close-approach epoch)
    each carry {id, name, hazardous, diameter_min_km, diameter_max_km,
    close_approach_date, close_approach_epoch, miss_distance_km, miss_distance_lunar,
    relative_velocity_kph, orbiting_body, nasa_url}. `truncated` is true when NASA
    returned more objects than the cap. Invalid dates, range errors and NASA errors
    return a tool error with a reason.
    """
    return _tools.handle_neos(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔴",
    summary="Fetch NASA Mars rover photos",
)
def nasa_mars(ctx: ToolCall, args: MarsParams) -> object:
    """Fetch photos from a NASA Mars rover for an optional Martian sol.

    `rover` is curiosity (default), opportunity, spirit or perseverance. `sol` is an
    optional Martian solar day (0-100000); omitted requests the rover's photos
    endpoint without a sol filter. `limit` is 1-25 (default 10). Returns {ok, service,
    rover, sol, limit, count, photos, provider}. Each photo is {id, sol, earth_date,
    camera, camera_full_name, img_src, rover}. Invalid rover/sol/limit and NASA errors
    return a tool error with a reason (including rate-limit HTTP 429).
    """
    return _tools.handle_mars(ctx.services, args)


__all__ = [
    "ApodParams",
    "MarsParams",
    "NeosParams",
    "TOOLSET",
    "nasa_apod",
    "nasa_mars",
    "nasa_neos",
    "nasa_status",
    "plugin",
]
