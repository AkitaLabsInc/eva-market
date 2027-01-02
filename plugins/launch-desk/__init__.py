"""Launch Desk for Eva — rocket launch schedules via Launch Library 2."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import DetailParams, PreviousParams, UpcomingParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "launch-desk"


@plugin.tool(toolset=TOOLSET, emoji="🚀", summary="Launch Desk status, base and limits")
def launch_status(ctx: ToolCall) -> object:
    """Report Launch Desk base URL, rate limits, timeout and attribution (no network).

    Returns {ok, plugin, version, toolset, tools, base_url, base_source, is_dev,
    production_base_url, development_base_url, timeout_seconds, rate_limit,
    endpoints, settings, limits, attribution, docs_url, tutorials_url, notes}.
    Production LL2 allows about 15 anonymous requests per hour; the development
    API has no strict limit but may lag. ll2_base_url switches the base (HTTPS
    on ll.thespacedevs.com or lldev.thespacedevs.com only).
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📅", summary="Upcoming rocket launches")
def launch_upcoming(ctx: ToolCall, args: UpcomingParams) -> object:
    """List upcoming rocket launches from Launch Library 2.

    Calls GET {base}/launches/upcoming/?limit=<n>&format=json using the default
    (not mode=list) response so provider, rocket, pad and mission are present.
    limit is 1-15 (default 10). Optional provider and country filters are matched
    locally (case-insensitively); when a filter is active up to 50 results are
    fetched and the matches are sliced to limit. Returns {ok, source, base_url,
    base_source, is_dev, query, count, returned_by_api, api_limit, matched,
    filtered_out, skipped, total_upcoming, results, fetched_at, attribution,
    docs_url, note, notes}. Each result is normalized to {id, name, net_utc,
    net_timestamp, window_start_utc, window_end_utc, status, status_abbrev,
    provider, provider_abbrev, rocket, pad, location, country, provider_country,
    mission_name, mission_type, mission_description_short, orbit,
    livestream_url, image_url, webcast_live, last_updated, url, slug}. Times are
    UTC ISO-8601 (net_timestamp is Unix seconds); launch NET times slip often.
    HTTP 429 returns ToolError reason 'rate_limited'.
    """
    return _tools.upcoming(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🛰️", summary="Launch details by LL2 id")
def launch_detail(ctx: ToolCall, args: DetailParams) -> object:
    """Fetch full Launch Library 2 details for one launch id.

    Calls GET {base}/launches/{id}/?format=json. Returns {ok, source, base_url,
    base_source, is_dev, id, result, fetched_at, attribution, docs_url, note,
    notes}. The normalized result extends launch_upcoming fields with
    net_precision, status_description, provider_type, provider_country_code,
    rocket_family, rocket_variant, rocket_manufacturer, pad_country,
    pad_country_code, pad_latitude, pad_longitude, mission_description,
    program, livestream_urls, info_urls, infographic_url, failreason,
    probability, weather_concerns and launch_designator. Unknown ids return
    ToolError reason 'not_found'.
    """
    return _tools.detail(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🕘", summary="Recent past rocket launches")
def launch_previous(ctx: ToolCall, args: PreviousParams) -> object:
    """List recent past rocket launches from Launch Library 2.

    Calls GET {base}/launches/previous/?limit=<n>&format=json. limit is 1-10
    (default 10). Returns {ok, source, base_url, base_source, is_dev, query,
    count, returned_by_api, skipped, total_previous, results, fetched_at,
    attribution, docs_url, note, notes}; each result is normalized like
    launch_upcoming. Most recent launches come first as returned by LL2.
    """
    return _tools.previous(ctx.services, args)


__all__ = [
    "TOOLSET",
    "DetailParams",
    "PreviousParams",
    "UpcomingParams",
    "launch_detail",
    "launch_previous",
    "launch_status",
    "launch_upcoming",
    "plugin",
]
