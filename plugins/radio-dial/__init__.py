"""Radio Dial for Eva — live internet radio directory via the keyless Radio Browser API.

Tools (toolset ``radio-dial``):
- ``radio_status``   base URL, mirrors, timeout and limits (no network)
- ``radio_search``   search stations by name, country, tag, language
- ``radio_top``      most-clicked stations, optionally by country
- ``radio_station``  station details with a validated http/https stream URL

CLI: ``eva radio status | search | top | station``.
"""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    RadioSearchParams,
    RadioStationParams,
    RadioTopParams,
)

plugin = Plugin()
TOOLSET = "radio-dial"


@plugin.tool(
    toolset=TOOLSET,
    emoji="📻",
    summary="Radio Dial base URL, mirrors, timeout and limits",
)
def radio_status(ctx: ToolCall) -> object:
    """Report Radio Browser base URL, mirrors, timeout, limits and etiquette notes.

    No network request. Returns {ok, configured, plugin, version, key_required,
    base_url, default_base_url, mirrors, mirrors_note, sources,
    request_timeout_seconds, timeouts, limits, user_agent, notes, note}. The
    default verified mirror is https://all.api.radio-browser.info; configure
    base_url to use another HTTPS mirror. No API key is required, but Radio
    Browser requires a descriptive User-Agent. The plugin never proxies or plays
    audio streams.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔍",
    summary="Search Radio Browser stations",
)
def radio_search(ctx: ToolCall, args: RadioSearchParams) -> object:
    """Search Radio Browser stations by optional name, country, tag and language.

    Arguments: optional query (station name text), country (ISO 3166-1 alpha-2
    code), tag, language; limit (1-50, default 20). Calls
    {base_url}/json/stations/search with name, countrycode, tag, language,
    limit, hidebroken=true, order=clickcount and reverse=true. Returns {ok,
    plugin, service, base_url, query, name, country, countrycode, tag, language,
    limit, count, matched, total, skipped, stations, items, source, fetched_at,
    note}. Each station is {uuid, name, country, countrycode, language, tags,
    codec, bitrate, homepage, favicon, stream_url, votes, clickcount};
    stream_url comes from url_resolved and is returned only when it is a valid
    http/https URL. Streams are never fetched or auto-played. Stations are
    community-maintained and may be offline or geo-restricted.
    """
    return _tools.search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏆",
    summary="Top-clicked Radio Browser stations",
)
def radio_top(ctx: ToolCall, args: RadioTopParams) -> object:
    """List most-clicked Radio Browser stations, optionally filtered by country.

    Arguments: optional country (ISO 3166-1 alpha-2 code), limit (1-50, default
    20). Without country calls {base_url}/json/stations/topclick/{limit}; with a
    country calls /json/stations/search?countrycode=XX&limit=N&hidebroken=true&
    order=clickcount&reverse=true because the topclick endpoint ignores
    countrycode. Returns {ok, plugin, service, base_url, country, countrycode,
    limit, count, matched, total, skipped, order, stations, items, source,
    fetched_at, note} sorted by clickcount then votes. Stream URLs are validated
    http/https directory data and are never fetched, proxied or auto-played.
    """
    return _tools.top(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📡",
    summary="Radio Browser station details and stream URL",
)
def radio_station(ctx: ToolCall, args: RadioStationParams) -> object:
    """Fetch one Radio Browser station by UUID, including its stream URL.

    Argument: uuid (canonical 8-4-4-4-12 hex). Calls
    {base_url}/json/stations/byuuid/{uuid}. Returns {ok, plugin, service,
    base_url, uuid, station, stream_url, source, fetched_at, note}; stream_url
    is also present on station and is validated as http/https. The plugin never
    fetches, proxies or auto-plays audio; pass stream_url to the operator's own
    player. Unknown UUIDs return a ToolError with reason not_found; invalid
    UUIDs return reason invalid_uuid without a network request. Stations are
    community-maintained and may be offline or geo-restricted.
    """
    return _tools.station(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "RadioSearchParams",
    "RadioStationParams",
    "RadioTopParams",
    "plugin",
    "radio_search",
    "radio_station",
    "radio_status",
    "radio_top",
]
