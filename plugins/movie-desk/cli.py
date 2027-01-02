"""CLI for ``eva movie status|search|detail|trending|ratings``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    OMDB_DOCS_URL,
    OMDB_KEY_ENV,
    OMDB_KEY_SETTING,
    TMDB_ATTRIBUTION,
    TMDB_KEY_ENV,
    TMDB_KEY_SETTING,
    TMDB_KEY_SIGNUP_URL,
    MovieDeskError,
    MovieDeskStore,
)

ROOT_HELP = (
    "Usage: eva movie status [--json]\n"
    "       eva movie search QUERY [--year YYYY] [--media movie|tv]\n"
    "                              [--limit N] [--json]\n"
    "       eva movie detail [TMDB_ID] [--query TEXT] [--media movie|tv] [--json]\n"
    "       eva movie trending [--media movie|tv|all] [--window day|week]\n"
    "                          [--limit N] [--json]\n"
    "       eva movie ratings [--title TEXT] [--imdb-id ID] [--year YYYY] [--json]\n"
    "\n"
    "  status    TMDB/OMDb key configuration, endpoints, limits and attribution\n"
    "  search    Search movies or TV shows via TMDB v3 (limit 1-20, default 10)\n"
    "  detail    Movie/TV details by TMDB id, or resolve a query first\n"
    "  trending  Trending movies, TV or all (day/week) via TMDB v3\n"
    "  ratings   OMDb ratings by title or IMDb id (needs an OMDb key)\n"
    "\n"
    "TMDB key: tmdb_api_key setting or TMDB_API_KEY (free key:\n"
    f"{TMDB_KEY_SIGNUP_URL}). OMDb key: omdb_api_key setting or\n"
    f"{OMDB_KEY_ENV} ({OMDB_DOCS_URL}). {TMDB_ATTRIBUTION} Artwork is returned as\n"
    "image URLs only and is never downloaded.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: BaseException) -> CliResult:
    return CliResult(f"✗ Movie Desk {what} failed ({type(exc).__name__}).", 1)


def _format_status(result: Mapping[str, Any]) -> str:
    providers = result.get("providers") or {}
    tmdb = providers.get("tmdb") or {}
    omdb = providers.get("omdb") or {}
    if tmdb.get("configured"):
        tmdb_state = f"TMDB key configured ({tmdb.get('key_source')})"
    else:
        tmdb_state = (
            f"TMDB key not configured — set {TMDB_KEY_SETTING} or {TMDB_KEY_ENV} "
            f"({TMDB_KEY_SIGNUP_URL})"
        )
    if omdb.get("configured"):
        omdb_state = f"OMDb key configured ({omdb.get('key_source')})"
    else:
        omdb_state = (
            f"OMDb key not configured — set {OMDB_KEY_SETTING} or {OMDB_KEY_ENV} "
            "for movie_ratings"
        )
    endpoints = result.get("endpoints") or {}
    limits = result.get("limits") or {}
    lines = [
        f"Movie Desk {result.get('version', '0.1.0')} — {tmdb_state} · {omdb_state}",
        f"  timeout {result.get('timeout_seconds', '—')}s · "
        f"search/trending limit ≤ {limits.get('search_limit_max', MAX_LIMIT)}",
        f"  TMDB: {endpoints.get('tmdb_search_movie', '—')} · "
        f"{endpoints.get('tmdb_trending', '—')}",
        f"  OMDb: {endpoints.get('omdb_lookup', '—')}",
        f"  {TMDB_ATTRIBUTION}",
    ]
    for note in result.get("notes") or []:
        lines.append(f"  - {note}")
    return "\n".join(lines)


def _format_search(result: Mapping[str, Any]) -> str:
    query = result.get("query") or {}
    rows = result.get("results") or []
    header = (
        f"TMDB {query.get('media', result.get('media_type', 'movie'))} search for "
        f"{query.get('query')!r}: {result.get('count', len(rows))} result(s) "
        f"(limit {query.get('limit', DEFAULT_LIMIT)}, fetched {result.get('fetched_at')})"
    )
    lines = [header]
    if not rows:
        lines.append("  No titles matched.")
    for item in rows:
        year = f" ({item['year']})" if item.get("year") else ""
        rating = (
            f" · ★ {item['vote_average']}"
            if item.get("vote_average") is not None
            else ""
        )
        lines.append(
            f"  #{item.get('tmdb_id', '—')} [{item.get('media_type', '—')}] "
            f"{item.get('title', '—')}{year}{rating}"
        )
        if item.get("overview_short"):
            lines.append(f"      {item['overview_short']}")
        if item.get("poster_url"):
            lines.append(f"      poster: {item['poster_url']}")
    lines.append("  " + str(result.get("attribution") or ""))
    lines.append("  " + str(result.get("note") or ""))
    return "\n".join(lines)


def _format_detail(result: Mapping[str, Any]) -> str:
    detail = result.get("result") or {}
    media = result.get("media_type", detail.get("media_type", "movie"))
    date_label = "released" if media == "movie" else "first aired"
    date_value = detail.get("release_date") if media == "movie" else detail.get("first_air_date")
    lines = [f"{detail.get('title', '—')} ({media} #{result.get('tmdb_id', '—')})"]
    if result.get("resolved_from_query"):
        lines.append(f"  resolved from query: {result['resolved_from_query']!r}")
    meta_bits = []
    if date_value:
        meta_bits.append(f"{date_label} {date_value}")
    if detail.get("status"):
        meta_bits.append(str(detail["status"]))
    if detail.get("runtime"):
        meta_bits.append(f"{detail['runtime']} min")
    if detail.get("vote_average") is not None:
        meta_bits.append(
            f"★ {detail['vote_average']} ({detail.get('vote_count', 0)} votes)"
        )
    if meta_bits:
        lines.append("  " + " · ".join(meta_bits))
    if detail.get("tagline"):
        lines.append(f"  tagline: {detail['tagline']}")
    if detail.get("genres"):
        lines.append("  genres: " + ", ".join(detail["genres"]))
    if detail.get("directors"):
        lines.append("  directors: " + ", ".join(detail["directors"]))
    if detail.get("creators"):
        lines.append("  creators: " + ", ".join(detail["creators"]))
    cast = detail.get("cast_top") or []
    if cast:
        cast_text = ", ".join(
            f"{member.get('name')} ({member['character']})"
            if member.get("character")
            else str(member.get("name"))
            for member in cast
        )
        lines.append(f"  cast: {cast_text}")
    if detail.get("overview"):
        lines.append(f"  overview: {detail['overview']}")
    if detail.get("imdb_id"):
        lines.append(f"  imdb_id: {detail['imdb_id']}")
    if detail.get("homepage"):
        lines.append(f"  homepage: {detail['homepage']}")
    if detail.get("poster_url"):
        lines.append(f"  poster: {detail['poster_url']}")
    if detail.get("backdrop_url"):
        lines.append(f"  backdrop: {detail['backdrop_url']}")
    seasons = detail.get("seasons") or []
    if seasons:
        lines.append(f"  seasons: {len(seasons)}")
        for season in seasons:
            count = season.get("episode_count")
            suffix = f", {count} episodes" if count is not None else ""
            lines.append(
                f"    S{season.get('season_number')}: {season.get('name') or '—'}"
                f"{suffix} · {season.get('air_date') or 'air date TBA'}"
            )
    lines.append("  " + str(result.get("attribution") or ""))
    lines.append("  " + str(result.get("note") or ""))
    return "\n".join(lines)


def _format_trending(result: Mapping[str, Any]) -> str:
    query = result.get("query") or {}
    rows = result.get("results") or []
    lines = [
        f"TMDB trending {query.get('media', 'movie')} ({query.get('window', 'week')}): "
        f"{result.get('count', len(rows))} result(s) (fetched {result.get('fetched_at')})"
    ]
    if not rows:
        lines.append("  No trending titles returned.")
    for item in rows:
        year = f" ({item['year']})" if item.get("year") else ""
        like = (
            f" · ★ {item['vote_average']}"
            if item.get("vote_average") is not None
            else ""
        )
        lines.append(
            f"  #{item.get('tmdb_id', '—')} [{item.get('media_type', '—')}] "
            f"{item.get('title', '—')}{year}{like}"
        )
    if result.get("skipped"):
        lines.append(f"  skipped {result['skipped']} non-movie/TV item(s)")
    lines.append("  " + str(result.get("attribution") or ""))
    lines.append("  " + str(result.get("note") or ""))
    return "\n".join(lines)


def _format_ratings(result: Mapping[str, Any]) -> str:
    ratings = result.get("ratings") or {}
    lines = [
        f"{ratings.get('title', '—')} ({ratings.get('year') or 'year unknown'}) "
        f"— OMDb {result.get('lookup_by', 'title')} lookup"
    ]
    if ratings.get("imdb_rating") is not None:
        votes = ratings.get("imdb_votes")
        suffix = f" ({votes} votes)" if votes is not None else ""
        lines.append(f"  IMDb: {ratings['imdb_rating']}{suffix}")
    if ratings.get("rotten_tomatoes") is not None:
        lines.append(f"  Rotten Tomatoes: {ratings['rotten_tomatoes']}%")
    if ratings.get("metacritic") is not None:
        lines.append(f"  Metacritic: {ratings['metacritic']}")
    if ratings.get("genres"):
        lines.append("  genres: " + ", ".join(ratings["genres"]))
    if ratings.get("director"):
        lines.append(f"  director: {ratings['director']}")
    if ratings.get("actors"):
        lines.append("  actors: " + ", ".join(ratings["actors"]))
    if ratings.get("runtime"):
        lines.append(f"  runtime: {ratings['runtime']}")
    if ratings.get("rated"):
        lines.append(f"  rated: {ratings['rated']}")
    if ratings.get("awards"):
        lines.append(f"  awards: {ratings['awards']}")
    if ratings.get("plot"):
        lines.append(f"  plot: {ratings['plot']}")
    if ratings.get("imdb_id"):
        lines.append(f"  imdb_id: {ratings['imdb_id']}")
    lines.append("  " + str(result.get("attribution") or ""))
    lines.append("  " + str(result.get("note") or ""))
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command(
        "movie", "Movie Desk — movie/TV metadata via TMDB v3 and ratings via OMDb"
    )
    def movie_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "movie status",
        "TMDB/OMDb key configuration, endpoints, limits and attribution",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def movie_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = MovieDeskStore(ctx.services).status()
        except MovieDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "movie search",
        "Search movies or TV shows via TMDB v3",
        arguments=(
            CliArgument("query", "Movie or TV title to search for"),
            CliArgument("--year", "Optional release/first-air year filter", kind=int),
            CliArgument("--media", "Media type: movie (default) or tv", choices=("movie", "tv")),
            CliArgument(
                "--limit",
                f"Max results from TMDB's first page (1-{MAX_LIMIT}, default {DEFAULT_LIMIT})",
                kind=int,
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def movie_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            return CliResult("✗ query is required.", 1)
        try:
            result = MovieDeskStore(ctx.services).search(
                query=query,
                year=args.get("year"),
                media=args.get("media") or "movie",
                limit=args.get("limit"),
            )
        except MovieDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("search", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_search(result))

    @plugin.cli_command(
        "movie detail",
        "Movie or TV details by TMDB id (or resolve a query first)",
        arguments=(
            CliArgument("tmdb_id", "Positive TMDB id (optional when --query is given)", optional=True),
            CliArgument("--query", "Title to resolve when tmdb_id is omitted"),
            CliArgument(
                "--media", "Media type: movie (default) or tv", choices=("movie", "tv")
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def movie_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        raw_id = args.get("tmdb_id")
        tmdb_id = raw_id if raw_id not in (None, "") else None
        query = args.get("query")
        if tmdb_id is None and not (isinstance(query, str) and query.strip()):
            return CliResult("✗ tmdb_id or --query is required.", 1)
        try:
            result = MovieDeskStore(ctx.services).detail(
                tmdb_id=tmdb_id,
                media_type=args.get("media") or "movie",
                query=query,
            )
        except MovieDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("detail", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_detail(result))

    @plugin.cli_command(
        "movie trending",
        "Trending movies, TV or all (day/week) via TMDB v3",
        arguments=(
            CliArgument(
                "--media",
                "Trending media type: movie (default), tv or all",
                choices=("movie", "tv", "all"),
            ),
            CliArgument(
                "--window", "Trending window: day or week (default)", choices=("day", "week")
            ),
            CliArgument(
                "--limit",
                f"Max results from TMDB's first page (1-{MAX_LIMIT}, default {DEFAULT_LIMIT})",
                kind=int,
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def movie_trending_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = MovieDeskStore(ctx.services).trending(
                media=args.get("media") or "movie",
                window=args.get("window") or "week",
                limit=args.get("limit"),
            )
        except MovieDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("trending", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_trending(result))

    @plugin.cli_command(
        "movie ratings",
        "OMDb ratings for a title or IMDb id (needs an OMDb key)",
        arguments=(
            CliArgument("--title", "Movie or series title to look up on OMDb"),
            CliArgument("--imdb-id", "IMDb id such as tt1375666 (7 or 8 digits)"),
            CliArgument("--year", "Optional release year for title lookups", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def movie_ratings_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        title = args.get("title")
        imdb_id = args.get("imdb_id")
        if not (isinstance(title, str) and title.strip()) and not (
            isinstance(imdb_id, str) and imdb_id.strip()
        ):
            return CliResult("✗ --title or --imdb-id is required.", 1)
        try:
            result = MovieDeskStore(ctx.services).ratings(
                title=title,
                imdb_id=imdb_id,
                year=args.get("year"),
            )
        except MovieDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("ratings", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_ratings(result))
