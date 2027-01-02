"""IPTV Guide for Eva — searchable directory of free publicly-listed live TV streams.

Tools (toolset ``iptv-guide``):
- ``iptv_status``     sources, cache state/age, dataset counts and notes (no network)
- ``iptv_search``     search channels by query, country (ISO2) and category
- ``iptv_countries``  countries/counts from IPTV-org metadata and cached playlists
- ``iptv_channel``    channel detail with all listed streams (by id or exact name)
- ``iptv_streams``    resolve multiple stream links for a channel or search

CLI: ``eva iptv status | search | countries | channel | streams``.

Data: IPTV-org public data (https://iptv-org.github.io/) cached as JSON in the
plugin data directory; stream URLs are returned as links only and never fetched.
"""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    IptvChannelParams,
    IptvCountriesParams,
    IptvSearchParams,
    IptvStreamsParams,
)

plugin = Plugin()
TOOLSET = "iptv-guide"


@plugin.tool(
    toolset=TOOLSET,
    emoji="📺",
    summary="IPTV Guide sources, cache state and counts",
)
def iptv_status(ctx: ToolCall) -> object:
    """Report IPTV Guide sources, cache state/age, dataset counts and notes (no network).

    Returns {ok, plugin, version, directory, homepage, sources, settings, cache,
    dataset, notes, disclaimer}. `sources` lists the fixed IPTV-org URLs used:
    countries.json and categories.json (lightweight metadata), index.m3u (global
    playlist, ~2.5 MB, cached only when needed) and per-country playlists
    countries/<cc>.m3u. The large channels.json (~7.9 MB) and streams.json
    (~3.8 MB) API dumps are not downloaded. `cache` reports the plugin data
    directory, cache_ttl_hours, and metadata / global_playlist / country_playlists
    presence, freshness, age and entry counts from the local cache manifest.
    No network request is made by this tool. IPTV-org only indexes publicly
    available stream links; many are unofficial, geo-restricted, offline or low
    quality; the plugin never fetches or proxies video.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Search IPTV-org live TV channels",
)
def iptv_search(ctx: ToolCall, args: IptvSearchParams) -> object:
    """Search the IPTV-org directory for live TV channels.

    Provide at least one of `query` (all words must match channel name or id,
    case-insensitive), `country` (ISO2 code, e.g. US, CA, UK; GB is an alias for
    UK) or `category` (IPTV-org category id, e.g. news, sports, music, kids,
    documentary). With `country`, the country's own M3U playlist (~60-350 KB) is
    fetched and cached; without it, the global index.m3u (~2.5 MB, ~11k entries)
    is fetched and cached. Results are grouped by channel id (one row per
    channel, with `stream_count`), sorted by relevance then name. `limit` is
    clamped to 1-50 (default 20; the max_results setting caps it).

    Returns {ok, source, source_url, scope, query, country, category, limit,
    matched, streams_matched, returned, truncated, results, cache, notes,
    disclaimer}. Each result is {channel_id, name, country, country_name,
    category, categories, language, logo, stream_url, quality, feed, source,
    source_notes, stream_count}; `language` is null because IPTV-org M3U
    playlists carry no per-channel language. Only http/https stream URLs are
    returned; adult (xxx) entries are filtered unless include_adult is true or
    category=xxx is requested. Invalid country/category or missing filters return
    a ToolError with a reason. Stream URLs are links only and are never fetched.
    """
    return _tools.handle_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌍",
    summary="List IPTV-org countries and cached playlist counts",
)
def iptv_countries(ctx: ToolCall, args: IptvCountriesParams) -> object:
    """List IPTV-org countries sorted by name, with cached playlist counts.

    Reads IPTV-org's countries.json (~19 KB, 250 entries) and categories.json
    metadata (cached under the plugin data directory with cache_ttl_hours,
    default 24). Each country carries {code, name, flag, languages (IPTV-org
    language codes), playlist_url, cached, channel_count, playlist_not_found,
    cache_age_hours}. `channel_count` is filled from the local cache manifest
    for country playlists already fetched on this host; uncached countries show
    null. `limit` is clamped to 1-250 (default 100). United Kingdom uses code UK
    in IPTV-org data; GB is accepted as an alias by search/channel/streams.
    No playlist is downloaded by this tool. Returns {ok, source, total, limit,
    returned, truncated, countries, cache, notes, disclaimer}.
    """
    return _tools.handle_countries(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📡",
    summary="Channel detail with all listed stream links",
)
def iptv_channel(ctx: ToolCall, args: IptvChannelParams) -> object:
    """Show one IPTV-org channel and every stream link listed for it.

    Give `channel_id` (e.g. Fox.us, CBCNews.ca, optionally with a feed such as
    Fox.us@East) OR `name` (exact, case-insensitive). For a channel id, the
    country playlist derived from the id's country suffix is tried first, then
    the global index.m3u if needed; an explicit `country` scopes the lookup and
    disables the global fallback. For a name, an explicit `country` uses that
    country's playlist; otherwise the global playlist is searched. If an exact
    name matches several channels, the first is returned with `other_matches`.

    Returns {ok, source, source_url, channel_id, name, country, country_name,
    category, categories, language (null), logo, is_nsfw, stream_count, streams,
    cache, notes, disclaimer} plus `other_matches` when a name was ambiguous.
    Each stream is {tvg_id, feed, quality, stream_url, source_notes} and includes
    http_user_agent / http_referrer only when IPTV-org lists custom headers for
    it (http-referrer may be required by some players). Stream URLs are validated
    http/https links only; the plugin never fetches or proxies video. Unknown
    channels, invalid country codes and adult (xxx) channels without
    include_adult=true return a ToolError with a reason.
    """
    return _tools.handle_channel(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🎞️",
    summary="Resolve multiple stream links for a channel or search",
)
def iptv_streams(ctx: ToolCall, args: IptvStreamsParams) -> object:
    """Resolve multiple IPTV-org stream links for a channel or a search.

    Give `channel_id` (optionally with @feed) to list every stream for that
    channel, OR `query` to search channels and flatten matching stream entries.
    Optional `country` scopes to a country playlist (GB accepted for UK),
    `category` filters a query search, and `limit` is clamped to 1-50 (default
    20; capped by max_results). For channel_id resolution, the id's country
    playlist is tried first and the global index.m3u is the fallback; explicit
    country disables that fallback.

    Returns {ok, source, source_url, scope, channel_id, query, country, category,
    limit, matched, matched_channels, returned, truncated, streams, cache, notes,
    disclaimer}. Each stream is {channel_id, tvg_id, name, country, country_name,
    category, categories, language (null), logo, stream_url, quality, feed,
    source, source_notes} plus http_user_agent / http_referrer when IPTV-org
    lists custom headers for that entry. Only http/https stream links are
    returned; adult (xxx) entries are filtered unless include_adult is true or
    category=xxx is requested. Links are never fetched, validated or proxied.
    """
    return _tools.handle_streams(ctx.services, args)


_cli.register(plugin)
