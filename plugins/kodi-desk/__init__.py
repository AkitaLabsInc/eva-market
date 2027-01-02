"""Kodi Desk for Eva — registry-only Kodi JSON-RPC control on the local network.

Tools (toolset ``kodi-desk``):
- ``kodi_status``        configured count/ids/names, timeout, policy and Kodi notes (no network)
- ``kodi_devices``       registry list; ``probe=true`` pings each Kodi (JSONRPC.Ping)
- ``kodi_now_playing``   active players with item details plus volume/muted
- ``kodi_control``       playback and volume control (state-changing)
- ``kodi_search``        library search over movies, episodes, songs and albums
- ``kodi_play``          start playback by library id or resolved title (state-changing)

CLI: ``eva kodi status | devices | now-playing | control | search | play``.
"""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    ControlParams,
    DeviceParams,
    DevicesParams,
    PlayParams,
    SearchParams,
)

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "kodi-desk"


@plugin.tool(toolset=TOOLSET, emoji="📺", summary="Kodi Desk status and safety policy")
def kodi_status(ctx: ToolCall) -> object:
    """Configured Kodi count/ids/names, timeout, guard policy and JSON-RPC notes.

    No network request. Returns {ok, plugin, device_count, device_ids, devices,
    invalid_count, config_errors, settings, policy, kodi, config_error?}. Never
    includes hosts or credentials. Kodi notes cover enabling the web server
    (Settings > Services > Control > Allow remote control via HTTP), optional
    HTTP Basic auth, and the JSON-RPC playback methods used.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="List configured Kodi devices, optionally probe")
def kodi_devices(ctx: ToolCall, args: DevicesParams) -> object:
    """List registry entries; with probe=true send JSONRPC.Ping to each Kodi.

    Arguments: probe (bool, default false). Returns {ok, count, devices: [
    {device_id, name, host, port, url, has_credentials, probe?}], invalid?}.
    Each probe entry is {device_id, name, reachable: true, pong: "pong"} or
    {device_id, name, reachable: false, error}; one failing device does not fail
    the list. Usernames/passwords are never included.
    """
    return _tools.devices(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🎬", summary="Read what is playing on Kodi")
def kodi_now_playing(ctx: ToolCall, args: DeviceParams) -> object:
    """Read volume/muted and active players with item details for one Kodi.

    Calls Application.GetProperties (volume, muted, name, version),
    Player.GetActivePlayers and Player.GetItem per active player. Returns {ok,
    device_id, name, volume, muted, kodi_name, kodi_version, active,
    player_count, players: [{playerid, type, item: {title, showtitle, artist,
    album, duration, thumbnail, file}}], skipped}. Read-only.
    """
    return _tools.now_playing(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🎮", summary="Control Kodi playback and volume (state-changing)")
def kodi_control(ctx: ToolCall, args: ControlParams) -> object:
    """State-changing: playback and volume control via Kodi JSON-RPC.

    Arguments: device_id, action (play, pause, toggle, stop, next, previous,
    volume_up, volume_down, mute, set_volume) and volume (0-100, set_volume
    only). play/pause/toggle use Player.PlayPause on the active player (video
    preferred, then audio, then picture); stop uses Player.Stop; next/previous
    use Player.GoTo with to='next'|'previous'. volume_up/down step 5 within
    0-100 via Application.GetProperties then Application.SetVolume; mute uses
    Application.SetMute toggle; set_volume uses Application.SetVolume. Returns
    {ok, device_id, action, requested, result, playing?, state, warning?}; the
    state is re-read after the change. Confirm disruptive actions first.
    """
    return _tools.control(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔍", summary="Search the Kodi media library")
def kodi_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search the Kodi library with JSON-RPC filters; read-only.

    Arguments: device_id, query, library (all default, movies, tvshows, music),
    limit (default 10, max 25). movies -> VideoLibrary.GetMovies filtered by
    title contains. tvshows -> VideoLibrary.GetEpisodes filtered by show title
    or episode title contains. music -> AudioLibrary.GetSongs and
    AudioLibrary.GetAlbums filtered by title/artist/album contains. Results are
    normalized {media, title, year?, artist?, album?, rating?, kodi_id,
    showtitle?, season?, episode?}; pass kodi_id and the same media type
    (movie/episode/song/album) to kodi_play. Returns {ok, device_id, query,
    library, limit, count, total, results, skipped}.
    """
    return _tools.search(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="▶️", summary="Play a Kodi library item (state-changing)")
def kodi_play(ctx: ToolCall, args: PlayParams) -> object:
    """State-changing: start playback with Player.Open for a library item.

    Arguments: device_id, media_type (movie, episode, song, album), and either
    item_id (kodi_id from kodi_search) or query (resolved by searching the
    matching library; exact case-insensitive title wins, a single match is used,
    several matches return an ambiguous ToolError with candidates, none returns
    not_found), not both. Sends Player.Open {item: {movieid|episodeid|songid|
    albumid: id}}. Returns {ok, device_id, media_type, item_id, sent,
    state_changing, result: "OK", query?, title?}. Confirm before interrupting
    what someone is watching.
    """
    return _tools.play(ctx.services, args)
