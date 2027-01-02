"""Radar Desk for Eva — RainViewer weather-radar frames and tile URLs."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import RadarFramesParams, RadarTileParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "radar-desk"


@plugin.tool(toolset=TOOLSET, emoji="📡", summary="Radar Desk sources, limits and caveats")
def radar_status(ctx: ToolCall) -> object:
    """Radar Desk source, limits, attribution and safety caveats (no network).

    Returns {ok, plugin, version, keyless, coverage, sources, timeout_seconds,
    limits, attribution, safety, disclaimers, caveats, notes}. Source: RainViewer
    public Weather Maps API (https://api.rainviewer.com/public/weather-maps.json) and
    tile host https://tilecache.rainviewer.com — keyless, verified 2027-01-02.

    Caveats: RainViewer is a third-party commercial service (MeteoLab Inc.) with a
    best-effort free tier — attribution "Weather data by RainViewer" with a link to
    https://www.rainviewer.com/ is mandatory. Radar is for general awareness only:
    not for aviation, marine navigation, severe-weather or life-safety decisions;
    official weather service warnings prevail. Max useful zoom is 7 per docs;
    current color docs list only scheme 2 (Universal Blue).
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🌀", summary="List RainViewer radar frames")
def radar_frames(ctx: ToolCall, args: RadarFramesParams) -> object:
    """List normalized RainViewer radar frames (past, nowcast or all).

    Reads https://api.rainviewer.com/public/weather-maps.json (keyless, tiny JSON).
    `kind` is past, nowcast or all (default all); `limit` is 1-30 (default 10) and
    keeps the most recent frames, returned oldest to newest.

    Returns {ok, kind, limit, count, matched, available: {past, nowcast,
    satellite_infrared}, version, generated, generated_iso, latest, frames, host,
    source, url, docs, attribution, note, safety}. Each frame is {time_unix, time_iso,
    path, kind, tile_url_template}; latest is the newest frame or null. When kind is
    'nowcast' and RainViewer publishes no nowcast frames, count is 0 with an
    explanatory note. Invalid kind → ToolError `invalid_kind`; bad limit →
    `invalid_limit`; network/HTTP/JSON failures → `network`, `http`,
    `bad_upstream_response`, etc.
    """
    return _tools.frames(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🗺️", summary="Build a RainViewer radar tile URL")
def radar_tile_url(ctx: ToolCall, args: RadarTileParams) -> object:
    """Build a slippy-map RainViewer tile URL for a coordinate and zoom (no image download).

    `lat` (-90..90) and `lon` (-180..180) are decimal degrees. `zoom` 1-10 (default 7;
    RainViewer docs state max 7, above that a warning is added), `size` 256 or 512
    (default 256), `color` scheme 1-8 (default 2, Universal Blue), `smooth` and `snow`
    booleans (default true → options `1_1`), and `kind` past|nowcast|all (default all,
    picking the latest available frame).

    Fetches fresh metadata, computes Web-Mercator tile x/y, and returns {ok,
    requested, tile: {x, y, z}, frame: {time_unix, time_iso, path, kind}, host, path,
    timestamp, size, color, options, url, tile_url_template, source, attribution,
    docs, note, safety} plus `warning` when zoom > 7 and `color_note` when color != 2.
    Returns URL metadata only — it never downloads, proxies or caches imagery.
    Invalid coordinates → `invalid_coordinates`; zoom/size/color/options →
    `invalid_zoom`/`invalid_size`/`invalid_color`/`invalid_option`; no matching frame
    (e.g. kind='nowcast' when empty) → `not_found`.
    """
    return _tools.tile_url(ctx.services, args)


__all__ = [
    "TOOLSET",
    "RadarFramesParams",
    "RadarTileParams",
    "plugin",
    "radar_frames",
    "radar_status",
    "radar_tile_url",
]
