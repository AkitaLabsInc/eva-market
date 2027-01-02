"""Game Desk for Eva — Steam store data and Epic free-games offers."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    DetailParams,
    FreebiesParams,
    NewsParams,
    PlayersParams,
    SearchParams,
)

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "game-desk"


@plugin.tool(toolset=TOOLSET, emoji="🎮", summary="Game Desk status, sources and limits")
def game_status(ctx: ToolCall) -> object:
    """Report Game Desk sources, verification, region, limits and caveats (no network).

    Returns {ok, plugin, version, toolset, tools, region, currency,
    steam_key_configured, steam_key_source, timeout_seconds, sources, endpoints,
    settings, limits, attribution, epic_attribution, terms_urls, notes}. Steam
    store and Steam Web API endpoints are keyless; Epic free games come from an
    unofficial public storefront endpoint. Key values are never returned, only
    whether the optional steam_api_key is configured and where it came from.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Search the Steam store")
def game_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search Steam games by title.

    Calls GET https://store.steampowered.com/api/storesearch/?term=<query>&cc=<cc>&l=en
    with cc from args (CA default or US) or the plugin region setting. Returns
    {ok, source, query, region, currency, count, returned_by_api, total, skipped,
    unpriced, results, fetched_at, attribution, note, notes}. Each result is
    normalized to {appid, name, price, currency, platforms, image_url}; price is
    the final amount in dollars (converted from Steam integer cents), or null
    with a note when the region has no listed price. Returns ToolError (never
    raises) with details.reason (invalid_arguments, http, network, too_large,
    bad_upstream_response, error).
    """
    return _tools.search(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🕹️", summary="Steam game details by appid")
def game_detail(ctx: ToolCall, args: DetailParams) -> object:
    """Fetch Steam store details for an appid.

    Calls GET https://store.steampowered.com/api/appdetails?appids=<appid>&cc=<cc>&l=en
    using the plugin region setting (default CA) and returns
    {ok, source, region, currency, result, fetched_at, attribution, note, notes}.
    The normalized result carries {appid, name, type, short_description,
    developers, publishers, release_date, coming_soon, price, currency,
    original_price, discount_percent, is_free, genres, categories, metacritic,
    platforms, url, header_image}. Prices are dollars from integer cents; a null
    price (free-to-play or unavailable in region) comes with a note. An
    unknown appid returns ToolError with details.reason 'not_found'.
    """
    return _tools.detail(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🎁", summary="Epic freebies and Steam specials")
def game_freebies(ctx: ToolCall, args: FreebiesParams) -> object:
    """List current Epic free games and Steam featured specials.

    Calls the Epic freeGamesPromotions storefront endpoint (unofficial and
    undocumented) with country=<cc>&allowCountries=<cc> and Steam's
    featuredcategories?cc=<cc>&l=en. Returns {ok, source, region, currency,
    count, counts, results, sources, fetched_at, attribution, epic_attribution,
    note, notes}. Each result is normalized to {source, title, deal,
    original_price, final_price, discount_percent, ends, url, appid?, currency};
    source is 'epic' for free games and 'steam' for discounted specials. If the
    Epic endpoint fails it is omitted with a note in sources.epic and notes
    while Steam specials are still returned. Returns ToolError (never raises).
    """
    return _tools.freebies(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📰", summary="Recent Steam news for an appid")
def game_news(ctx: ToolCall, args: NewsParams) -> object:
    """Fetch recent Steam news items for an appid.

    Calls GET https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/?appid=<appid>
    &count=<limit>&maxlength=300&format=json (keyless). limit is 1-10 (default
    5). Returns {ok, source, appid, limit, count, returned_by_api, skipped,
    total_news, results, fetched_at, attribution, note, notes}. Each result is
    normalized to {title, date, contents_short, url}; date is ISO UTC and
    contents_short is HTML-stripped and truncated.
    """
    return _tools.news(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="👥", summary="Current Steam players for an appid")
def game_players(ctx: ToolCall, args: PlayersParams) -> object:
    """Fetch the current Steam player count for an appid.

    Calls GET https://api.steampowered.com/ISteamUserStats/GetNumberOfCurrentPlayers/v1/
    ?appid=<appid>&format=json (keyless). Returns {ok, source, appid,
    current_players, player_count, fetched_at, attribution, note, notes}. An
    appid without player statistics returns ToolError with details.reason
    'not_found'.
    """
    return _tools.players(ctx.services, args)


__all__ = [
    "TOOLSET",
    "DetailParams",
    "FreebiesParams",
    "NewsParams",
    "PlayersParams",
    "SearchParams",
    "game_detail",
    "game_freebies",
    "game_news",
    "game_players",
    "game_search",
    "game_status",
    "plugin",
]
