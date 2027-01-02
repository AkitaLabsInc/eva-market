"""Movie Desk for Eva — movie/TV metadata via TMDB v3 and ratings via OMDb."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    DetailParams,
    RatingsParams,
    SearchParams,
    TrendingParams,
)

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "movie-desk"


@plugin.tool(toolset=TOOLSET, emoji="🎬", summary="Movie Desk status, keys and limits")
def movie_status(ctx: ToolCall) -> object:
    """TMDB and OMDb key readiness, endpoints, limits, attribution and timeout notes.

    Makes no network request. Returns {ok, plugin, version, toolset, tools,
    tmdb_configured, tmdb_key_source, omdb_configured, omdb_key_source, providers,
    endpoints, settings, timeout_seconds, limits, attribution, omdb_attribution,
    terms_urls, notes}. Key values are never returned; only whether each key is
    configured and where it came from (settings or env).
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Search movies or TV shows on TMDB")
def movie_search(ctx: ToolCall, args: SearchParams) -> object:
    """Search TMDB for movies or TV shows.

    Calls GET https://api.themoviedb.org/3/search/movie (media='movie', default) or
    /search/tv (media='tv') with query, optional year (sent as 'year' for movies and
    'first_air_date_year' for TV), include_adult=false and page=1; limit (1-20,
    default 10) slices TMDB's first page of 20 results. Returns {ok, source,
    media_type, query, count, returned_by_api, total_results, skipped, results,
    fetched_at, attribution, terms_url, note}. Each result is normalized to
    {tmdb_id, media_type, title, original_title, year, overview_short, poster_url,
    vote_average, popularity}. Returns ToolError (never raises) with details.reason
    (missing_api_key, invalid_arguments, not_found, http, network, too_large,
    bad_upstream_response, error).
    """
    return _tools.search(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🎞️", summary="Movie or TV details by TMDB id")
def movie_detail(ctx: ToolCall, args: DetailParams) -> object:
    """Fetch TMDB movie or TV details.

    Calls GET https://api.themoviedb.org/3/movie/{tmdb_id} or /tv/{tmdb_id} with
    append_to_response=credits,external_ids,recommendations. Provide tmdb_id or a
    query (the first matching result is resolved first); media_type selects movie
    (default) or tv. Returns {ok, source, media_type, tmdb_id, resolved_from_query,
    result, fetched_at, attribution, terms_url, note}. The normalized result carries
    tmdb_id, media_type, title, original_title, tagline, overview, genres, runtime,
    release_date (movie) or first_air_date (tv), status, vote_average, vote_count,
    poster_url, backdrop_url, homepage, imdb_id, cast_top and directors (movie) or
    creators and seasons (tv). Artwork is returned as URLs only. A missing id
    returns ToolError reason 'not_found'.
    """
    return _tools.detail(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📈", summary="Trending movies or TV on TMDB")
def movie_trending(ctx: ToolCall, args: TrendingParams) -> object:
    """Fetch trending titles from TMDB.

    Calls GET https://api.themoviedb.org/3/trending/{media}/{window} where media is
    movie (default), tv or all and window is day or week (default). limit (1-20,
    default 10) slices TMDB's first page. When media='all', TMDB person entries are
    skipped and only movie/tv items are returned (skipped counts them). Returns
    {ok, source, media_type, query, count, returned_by_api, total_results, skipped,
    results, fetched_at, attribution, terms_url, note}, each item normalized as in
    movie_search.
    """
    return _tools.trending(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="⭐", summary="OMDb ratings for a title or IMDb id")
def movie_ratings(ctx: ToolCall, args: RatingsParams) -> object:
    """Fetch OMDb ratings for a movie or series.

    Calls GET https://www.omdbapi.com/?apikey=...&t=<title>&y=<year>&plot=short (or
    &i=<imdb_id>&plot=short when imdb_id is given; imdb_id wins if both are sent).
    An OMDb key is required for this tool only; when missing it returns ToolError
    with details.reason 'missing_api_key'. Returns {ok, source, lookup_by, query,
    ratings, fetched_at, attribution, terms_url, note}. Normalized ratings are
    {title, year, rated, runtime, genres, director, actors, imdb_rating, imdb_votes,
    rotten_tomatoes, metacritic, plot, awards, imdb_id}. Ratings are third-party
    values and may be stale.
    """
    return _tools.ratings(ctx.services, args)


__all__ = [
    "TOOLSET",
    "DetailParams",
    "RatingsParams",
    "SearchParams",
    "TrendingParams",
    "movie_detail",
    "movie_ratings",
    "movie_search",
    "movie_status",
    "movie_trending",
    "plugin",
]
