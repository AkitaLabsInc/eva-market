"""Podcast Scout for Eva — podcast discovery via Apple iTunes Search + RSS episodes."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    PodcastEpisodesParams,
    PodcastSearchParams,
    PodcastTrendingParams,
)

plugin = Plugin()
TOOLSET = "podcast-scout"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🎧",
    summary="Podcast Scout providers, limits and attribution",
)
def podcast_status(ctx: ToolCall) -> object:
    """Report Podcast Scout providers, credentials presence, limits and notes (no network).

    Returns {ok, plugin, version, keyless, itunes_keyless, podcast_index_configured,
    providers, limits, settings, timeout_seconds, terms_urls, attribution, caveats,
    notes}. Apple iTunes Search is always configured and keyless. Podcast Index is
    optional and configured only when both an API key and secret are present; the
    status never echoes credential values. No network request is made.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Search podcasts via Apple iTunes and optional Podcast Index",
)
def podcast_search(ctx: ToolCall, args: PodcastSearchParams) -> object:
    """Search podcasts by keyword, with Apple iTunes Search as the keyless primary source.

    Queries https://itunes.apple.com/search with media=podcast, entity=podcast and
    limit (max 25; Apple allows up to 50). When Podcast Index credentials are
    configured, /search/byterm results are also fetched and merged, deduped by
    canonical feed URL; an Apple row matched by Podcast Index is marked
    source="apple+podcastindex". When credentials are missing, search still works
    through Apple and the result notes explain that Podcast Index was skipped. A
    Podcast Index failure does not discard Apple results; if Apple fails and
    Podcast Index is configured, Podcast Index results are returned with a note.

    Returns {ok, query, limit, count, results, providers, attribution, terms_urls,
    notes}. Each result is {id, title, artist, feed_url, artwork, genres,
    episode_count, source} where source is "apple", "podcastindex" or
    "apple+podcastindex". Empty results are normal. Pass a result's feed_url (or
    Apple id) to podcast_episodes. Apple Search API promotional-content terms and
    Podcast Index terms apply; attribute the sources when presenting results.
    """
    return _tools.search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📻",
    summary="Latest episodes from a podcast RSS feed",
)
def podcast_episodes(ctx: ToolCall, args: PodcastEpisodesParams) -> object:
    """Return the latest episodes from a podcast's RSS feed.

    Provide feed_url (from podcast_search) or a numeric Apple podcast_id (resolved
    via https://itunes.apple.com/lookup?id=&entity=podcast to its feedUrl), not
    both. The feed URL must be absolute http/https without embedded credentials;
    it is fetched with the standard library, a per-request timeout, a descriptive
    User-Agent and a 4 MiB cap, then parsed with xml.etree.ElementTree. Audio and
    enclosure URLs are returned as metadata only and are never fetched.

    Returns {ok, feed_url, podcast_title, count, limit, total_items, skipped_items,
    episodes, resolved_via, attribution, notes}. Episodes are sorted newest-first
    when pubDate is parseable (undated items follow in feed order) and capped at
    limit (1-25, default from settings). Each episode is {title, published,
    duration_seconds, episode_url, audio_url, description_short}: published is UTC
    ISO 8601 or null, duration accepts seconds/MM:SS/HH:MM:SS or null,
    description_short is tag-stripped plain text truncated near 240 chars.
    Private/removed feeds return honest ToolErrors (HTTP 401/403 -> reason "http",
    404 -> reason "not_found", oversized -> "too_large", malformed XML ->
    "bad_upstream_response").
    """
    return _tools.episodes(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📈",
    summary="Trending podcasts from Podcast Index",
)
def podcast_trending(ctx: ToolCall, args: PodcastTrendingParams) -> object:
    """Return trending podcasts from Podcast Index (/podcasts/trending?max=).

    Requires both podcast_index_api_key and podcast_index_api_secret settings, or
    PODCASTINDEX_API_KEY and PODCASTINDEX_API_SECRET environment variables. Without
    both, returns a ToolError with reason "missing_key" and setup guidance;
    podcast_search and podcast_episodes remain available keylessly via Apple.

    Requests are signed with X-Auth-Key, X-Auth-Date (epoch seconds) and
    Authorization = sha1(api_key + api_secret + date). Returns {ok, source, limit,
    count, results, attribution, terms_url, notes}. Each result uses the podcast
    search shape {id, title, artist, feed_url, artwork, genres, episode_count,
    source} plus trend_score. Credentials are never echoed in output or errors.
    """
    return _tools.trending(ctx.services, args)


_cli.register(plugin)

__all__ = [
    "TOOLSET",
    "PodcastEpisodesParams",
    "PodcastSearchParams",
    "PodcastTrendingParams",
    "podcast_episodes",
    "podcast_search",
    "podcast_status",
    "podcast_trending",
    "plugin",
]
