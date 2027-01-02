"""TV Guide for Eva — TV listings and show lookup from the keyless TVmaze API.

Tools (toolset ``tv-guide``):
- ``tv_status``    sources, supported-country note, timeout and limits (no network)
- ``tv_schedule``  TVmaze web/streaming schedule for one country and date
- ``tv_search``    search TVmaze shows by name
- ``tv_show``      show details plus next/last episode when available

CLI: ``eva tv status | schedule | search | show``.
"""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    TvScheduleParams,
    TvSearchParams,
    TvShowParams,
)

plugin = Plugin()
TOOLSET = "tv-guide"


@plugin.tool(
    toolset=TOOLSET,
    emoji="📺",
    summary="TV Guide sources, countries, timeout and limits",
)
def tv_status(ctx: ToolCall) -> object:
    """Report TVmaze endpoints, supported-country note, timeout and limits.

    No network request. Returns {ok, configured, plugin, version, key_required,
    sources, supported_countries, supported_countries_note, countries_note,
    request_timeout_seconds, timeouts, limits, notes, note}. tv_schedule uses
    TVmaze's web schedule: web-channel/streaming listings, not a full cable EPG.
    Country codes are ISO 3166-1 alpha-2 (US, CA, GB; use GB for the UK).
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗓️",
    summary="TVmaze web schedule for a country and date",
)
def tv_schedule(ctx: ToolCall, args: TvScheduleParams) -> object:
    """Fetch TVmaze's web/streaming schedule for one country and date.

    Arguments: country (ISO 3166-1 alpha-2, default US; use GB for the UK),
    optional date (YYYY-MM-DD; defaults to today UTC), optional genre
    (case-insensitive filter), limit (1-50, default 50). Calls
    https://api.tvmaze.com/schedule/web?date=YYYY-MM-DD&country=XX. Returns
    {ok, plugin, service, country, date, genre, limit, count, matched, total,
    skipped, truncated, items, episodes, source, fetched_at, note}. Each item is
    {show_id, title, episode_title, season, number, airtime, airstamp,
    runtime_min, network, channel, country, summary_short, url}; airstamp is UTC.
    `network` is the broadcast network or, when none is listed, the web channel;
    `channel` carries the web channel name separately. The web schedule offers
    web-channel listings, not a full cable EPG; empty results are normal. Invalid
    arguments and TVmaze errors return a ToolError with a reason.
    """
    return _tools.schedule(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔍",
    summary="Search TVmaze shows by name",
)
def tv_search(ctx: ToolCall, args: TvSearchParams) -> object:
    """Search TVmaze shows by name.

    Arguments: query (non-empty show name), limit (1-20, default 10). Calls
    https://api.tvmaze.com/search/shows?q=... Returns {ok, plugin, service,
    query, limit, count, results, shows, skipped, source, fetched_at, note}.
    Each show is {id, name, genres, premiered, status, network, summary_short,
    url}; network falls back to the web channel when no broadcast network is
    listed. Invalid arguments and TVmaze errors return a ToolError with a reason.
    """
    return _tools.search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🎬",
    summary="TVmaze show details and next/last episode",
)
def tv_show(ctx: ToolCall, args: TvShowParams) -> object:
    """Fetch TVmaze show details plus next and last episode when available.

    Argument: show_id (positive TVmaze show id, from tv_search). Calls
    https://api.tvmaze.com/shows/{id}?embed=episodes. Returns {ok, plugin,
    service, show_id, show, next_episode, last_episode, source, fetched_at,
    note}. show includes id, name, url, type, language, genres, status,
    premiered, ended, runtime_min, average_runtime_min, network, channel,
    country, rating, official_site, summary_short, image. Episodes include id,
    episode_title, season, number, airdate, airtime, airstamp, runtime_min,
    summary_short, url. Invalid show ids, missing shows and TVmaze errors return
    a ToolError with a reason.
    """
    return _tools.show(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "TvScheduleParams",
    "TvSearchParams",
    "TvShowParams",
    "plugin",
    "tv_schedule",
    "tv_search",
    "tv_show",
    "tv_status",
]
