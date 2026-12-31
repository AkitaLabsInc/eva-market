"""Spotify for Eva — playback, search, playlists and library tools.

Sign-in belongs to Eva's OAuth service: the ``oauth:`` block in ``plugin.yaml`` declares the
``spotify`` client (the user's own Spotify developer app, PKCE loopback on port 43827) and the
host stores the grant, refreshes it under a lock and attaches the bearer for ``api.spotify.com``.
Tools never see a token.

``eva spotify login|status|logout`` drives the sign-in; the seven tools run as toolset
``spotify``; ``/spotify play|pause|skip|np|queue`` answers in one line from chat.
"""

from __future__ import annotations

from typing import Any, Literal

from hermes_sdk import (
    CliArgument, CliContext, CliResult, CommandContext, Plugin, Services, ToolCall, ToolParams,
)
from pydantic import Field

from . import spotify_cli as _cli
from . import spotify_tools as _t
from .gateway_commands import run_slash_command

plugin = Plugin()

TOOLSET = "spotify"


def _available(services: Services) -> bool:
    try:
        return bool(services.oauth.status("spotify").signed_in)
    except Exception:
        return False


# ── model inputs (the old tool JSON schemas as strict grouped parameters) ──────

class PlaybackParams(ToolParams, extra="ignore"):
    action: Literal[
        "get_state", "get_currently_playing", "play", "pause", "next", "previous", "seek",
        "set_repeat", "set_shuffle", "set_volume", "recently_played",
    ]
    device_id: str | None = Field(default=None, description="Spotify Connect device id to target (optional)")
    market: str | None = Field(default=None, description="Market/country code (ISO 3166-1 alpha-2)")
    context_uri: str | None = Field(default=None, description="For play: album/playlist/artist URI or open.spotify.com URL")
    uris: list[str] | None = Field(default=None, description="For play: track URIs, ids or open.spotify.com URLs")
    offset: dict[str, Any] | None = Field(default=None, description="For play: position inside context_uri, e.g. {\"position\": 2} or {\"uri\": \"spotify:track:...\"}")
    position_ms: int | None = Field(default=None, description="For play (seek into track) or seek: position in milliseconds")
    state: str | bool | None = Field(default=None, description="set_repeat: track/context/off. set_shuffle: true/false")
    volume_percent: int | None = Field(default=None, description="For set_volume: 0-100")
    limit: int | None = Field(default=None, description="For recently_played: number of tracks (max 50)")
    after: int | None = Field(default=None, description="For recently_played: Unix ms cursor (after this timestamp)")
    before: int | None = Field(default=None, description="For recently_played: Unix ms cursor (before this timestamp)")


class DevicesParams(ToolParams, extra="ignore"):
    action: Literal["list", "transfer"]
    device_id: str | None = Field(default=None, description="For transfer: device id to move playback to")
    play: bool | str | None = Field(default=None, description="For transfer: start playing on the new device")


class QueueParams(ToolParams, extra="ignore"):
    action: Literal["get", "add"]
    uri: str | None = Field(default=None, description="For add: track or episode URI, id or open.spotify.com URL")
    device_id: str | None = Field(default=None, description="For add: device id to queue on (optional)")


class SearchParams(ToolParams, extra="ignore"):
    query: str = Field(description="What to search for")
    types: list[str] | None = Field(default=None, description="One or more of: album, artist, playlist, track, show, episode, audiobook")
    type: str | None = Field(default=None, description="Single result type (same values as types)")
    limit: int | None = Field(default=None, description="Results per type (1-10). Use offset for the next page")
    offset: int | None = Field(default=None, description="Index of the first result")
    market: str | None = Field(default=None, description="Market/country code")
    include_external: str | None = Field(default=None, description="Set to 'audio' to include externally hosted audio")


class PlaylistsParams(ToolParams, extra="ignore"):
    action: Literal["list", "get", "items", "create", "add_items", "remove_items", "update_details", "upload_cover"]
    playlist_id: str | None = Field(default=None, description="Playlist id, URI or open.spotify.com URL")
    market: str | None = Field(default=None, description="Market/country code")
    limit: int | None = Field(default=None, description="For list and items: page size (max 50). get always returns the first 100 items")
    offset: int | None = Field(default=None, description="For list and items: index of the first entry. Use items to page past 100 tracks")
    name: str | None = Field(default=None, description="Playlist name (create, update_details)")
    description: str | None = Field(default=None, description="Playlist description (create, update_details)")
    public: bool | str | None = Field(default=None, description="Whether the playlist is public")
    collaborative: bool | str | None = Field(default=None, description="Whether the playlist is collaborative")
    uris: list[str] | None = Field(default=None, description="Item URIs, ids or URLs (add_items, remove_items)")
    position: int | None = Field(default=None, description="For add_items: index to insert at (0 = start)")
    snapshot_id: str | None = Field(default=None, description="For remove_items: playlist snapshot id from a previous read")
    image_url: str | None = Field(default=None, description="For upload_cover: an http(s) URL or a data: URL with the cover image")


class AlbumsParams(ToolParams, extra="ignore"):
    action: Literal["get", "tracks"]
    album_id: str | None = Field(default=None, description="Album id, URI or open.spotify.com URL")
    id: str | None = Field(default=None, description="Alias for album_id")
    market: str | None = Field(default=None, description="Market/country code")
    limit: int | None = Field(default=None, description="For tracks: page size (max 50)")
    offset: int | None = Field(default=None, description="For tracks: index of the first track")


class LibraryParams(ToolParams, extra="ignore"):
    kind: Literal["tracks", "albums"] = Field(description="Which library to operate on")
    action: Literal["list", "save", "remove"]
    limit: int | None = Field(default=None, description="Page size (max 50)")
    offset: int | None = Field(default=None, description="Index of the first entry")
    market: str | None = Field(default=None, description="Market/country code")
    uris: list[str] | None = Field(default=None, description="Item URIs, ids or URLs (save, remove)")
    ids: list[str] | None = Field(default=None, description="Alias for uris")
    items: list[str] | None = Field(default=None, description="Alias for uris")


# ── tools (toolset name kept: `spotify`) ───────────────────────────────────────

@plugin.tool(toolset=TOOLSET, available=_available, emoji="🎵", summary="Spotify playback control")
def spotify_playback(ctx: ToolCall, args: PlaybackParams) -> object:
    """Control Spotify playback, inspect the active playback state, or fetch recently played tracks.

    Actions: get_state (active device, current track, volume, shuffle/repeat),
    get_currently_playing, play (pass uris for tracks, or context_uri for an album/playlist/artist, with
    offset and position_ms), pause, next, previous, seek (position_ms), set_repeat (state track|context|off),
    set_shuffle (state true|false), set_volume (volume_percent 0-100), recently_played (limit 1-50, one of
    after/before as Unix ms). Playback-changing actions need an active Spotify Connect device unless
    device_id is given; playback control requires Spotify Premium."""
    return _t._handle_spotify_playback(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🔈", summary="Spotify devices")
def spotify_devices(ctx: ToolCall, args: DevicesParams) -> object:
    """List Spotify Connect devices, or transfer playback to a different device (action=list|transfer)."""
    return _t._handle_spotify_devices(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="📻", summary="Spotify queue")
def spotify_queue(ctx: ToolCall, args: QueueParams) -> object:
    """Inspect the user's Spotify queue (action=get) or add a track or episode to it (action=add, uri)."""
    return _t._handle_spotify_queue(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="🔎", summary="Search Spotify catalog")
def spotify_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search the Spotify catalog for tracks, albums, artists, playlists, shows, episodes or audiobooks.

    Pass query; types defaults to track (types accepts a list such as [\"track\",\"album\"]); limit 1-10 per type."""
    return _t._handle_spotify_search(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="📚", summary="Manage Spotify playlists")
def spotify_playlists(ctx: ToolCall, args: PlaylistsParams) -> object:
    """List, inspect, create, update, and modify Spotify playlists.

    Actions: list, get (playlist_id; first 100 items), items (page past 100 with limit/offset), create (name;
    public, collaborative, description), add_items (playlist_id, uris, optional position), remove_items
    (playlist_id, uris, optional snapshot_id), update_details (name/description/public/collaborative),
    upload_cover (playlist_id, image_url: http(s) URL or data: URL, re-encoded as JPEG under Spotify's 256 KB limit)."""
    return _t._handle_spotify_playlists(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="💿", summary="Spotify albums")
def spotify_albums(ctx: ToolCall, args: AlbumsParams) -> object:
    """Fetch Spotify album metadata (action=get) or album tracks (action=tracks) by album_id or id."""
    return _t._handle_spotify_albums(ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, available=_available, emoji="❤️", summary="Spotify saved library")
def spotify_library(ctx: ToolCall, args: LibraryParams) -> object:
    """List, save, or remove the user's saved Spotify tracks or albums (kind=tracks|albums; action=list|save|remove).

    For save and remove pass uris (or ids/items). limit is the page size (max 50)."""
    return _t._handle_spotify_library(ctx.services, args.model_dump(exclude_none=True))


# ── CLI and slash command ──────────────────────────────────────────────────────

@plugin.cli_command(
    "spotify",
    "Spotify sign-in: login with your own Spotify developer app, or show status / logout",
    arguments=(
        CliArgument("action", help="login (default), status or logout", choices=("login", "status", "logout"),
                    default="login", optional=True),
        CliArgument("--client-id", help="Spotify developer app Client ID (saved as HERMES_SPOTIFY_CLIENT_ID)"),
        CliArgument("--redirect-uri", help="Redirect URI registered in your Spotify app "
                                           "(default http://127.0.0.1:43827/spotify/callback)"),
        CliArgument("--scope", help="Space-separated Spotify scopes (a subset of the declared scopes)"),
        CliArgument("--no-browser", flag=True, help="Do not open a browser automatically"),
        CliArgument("--timeout", kind=float, help="Sign-in timeout in seconds"),
    ),
)
def spotify_cli(ctx: CliContext, args) -> CliResult:
    return _cli.handle_cli(ctx, args)


@plugin.command(
    "spotify",
    description="Spotify playback in one line: play [query], pause, skip, np (now playing), queue <track>",
    args_hint="play [query] | pause | skip | np | queue <track>",
)
def spotify_command(ctx: CommandContext, raw_args: str) -> str:
    return run_slash_command(ctx.services, raw_args)
