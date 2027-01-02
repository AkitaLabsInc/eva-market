"""Music Desk for Eva — keyless MusicBrainz metadata and Cover Art Archive URLs.

Tools (toolset ``music-desk``):
- ``music_status``    sources, rate-limit etiquette, timeout and attribution (no network)
- ``music_search``    MusicBrainz search for artists, releases or recordings
- ``music_artist``    artist lookup with url relations and release groups
- ``music_releases``  release-group search with constructed Cover Art Archive URLs

CLI: ``eva music status | search | artist | releases``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import ArtistParams, ReleasesParams, SearchParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "music-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🎵",
    summary="Show music desk sources, rate limit and attribution",
)
def music_status(ctx: ToolCall) -> object:
    """Report MusicBrainz and Cover Art Archive sources, limits and attribution.

    No network request. Returns {ok, plugin, version, toolset, keyless,
    verified_on, sources, limits, timeout_seconds, user_agent, rate_limit,
    attribution, notes}. MusicBrainz core data is CC0; cover art images are
    copyrighted by their respective owners.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔍",
    summary="Search MusicBrainz artists, releases or recordings",
)
def music_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search MusicBrainz for artists, releases or recordings.

    `query` is the search text (1-200 chars). `entity` is artist (default),
    release or recording. `limit` is 1-25 (default 10). Results are normalized:
    artists {entity, mbid, name, type, country, area, life_span, disambiguation,
    score}; releases {entity, mbid, title, artist, type, date, country, status,
    track_count, disambiguation, score}; recordings {entity, mbid, title, artist,
    type, date, country, length_ms, video, disambiguation, score}. `total` is
    MusicBrainz's reported match count. Requests are paced >=1.1s apart.
    """
    return _tools.handle_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🎤",
    summary="Look up a MusicBrainz artist and release groups",
)
def music_artist(ctx: ToolCall, args: ArtistParams) -> object:
    """Look up one MusicBrainz artist by MBID with release groups and URL links.

    `mbid` is the artist's MusicBrainz UUID. Returns {ok, plugin, mbid, name,
    sort_name, type, country, area, life_span, disambiguation, url_rels,
    release_groups, release_groups_count, release_groups_note, attribution,
    fetched_at}. Each release group is {mbid, title, type, secondary_types,
    date, disambiguation, cover_url}; sorted by first-release date and capped at
    25. cover_url is constructed as
    https://coverartarchive.org/release-group/{mbid}/front-500 and may 404 when
    no cover art exists (never fetched).
    """
    return _tools.handle_artist(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="💿",
    summary="Search MusicBrainz release groups with cover URLs",
)
def music_releases(ctx: ToolCall, args: ReleasesParams) -> object:
    """Search MusicBrainz release groups and construct Cover Art Archive URLs.

    `query` is the release-group search text (1-200 chars). `limit` is 1-25
    (default 10). Returns {ok, plugin, query, limit, count, total, results,
    notes, attribution, fetched_at}; each result is {mbid, title, artist,
    primary_type, secondary_types, first_release_date, disambiguation, score,
    cover_url}. cover_url is constructed as
    https://coverartarchive.org/release-group/{mbid}/front-500 and may 404 when
    no cover art exists; it is never fetched.
    """
    return _tools.handle_releases(ctx.services, args)


__all__ = [
    "ArtistParams",
    "ReleasesParams",
    "SearchParams",
    "TOOLSET",
    "music_artist",
    "music_releases",
    "music_search",
    "music_status",
    "plugin",
]
