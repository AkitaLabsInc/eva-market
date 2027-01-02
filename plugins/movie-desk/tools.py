"""Parameter models and handlers for the movie-desk plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    MAX_QUERY_LENGTH,
    MovieDeskError,
    MovieDeskStore,
)

class MovieSearchParams(ToolParams):
    query: str = Field(
        min_length=1,
        max_length=MAX_QUERY_LENGTH,
        description="Movie or TV title (or partial title) to search for.",
    )
    year: int | None = Field(
        default=None,
        description=(
            "Optional release/first-air year filter, e.g. 2010. Sent as 'year' for "
            "movies and 'first_air_date_year' for TV."
        ),
    )
    media: Literal["movie", "tv"] = Field(
        default="movie",
        description="Media type to search: 'movie' (default) or 'tv'.",
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=(
            f"Maximum results to return from TMDB's first page (1-{MAX_LIMIT}, "
            f"default {DEFAULT_LIMIT})."
        ),
    )


class MovieDetailParams(ToolParams):
    tmdb_id: int | None = Field(
        default=None,
        description=(
            "Positive TMDB id (movie or TV id, depending on media_type; find it with "
            "movie_search). Provide tmdb_id or query."
        ),
    )
    media_type: Literal["movie", "tv"] = Field(
        default="movie",
        description="Media type for the id: 'movie' (default) or 'tv'.",
    )
    query: str | None = Field(
        default=None,
        max_length=MAX_QUERY_LENGTH,
        description=(
            "Optional title to resolve when tmdb_id is omitted: the first matching "
            "movie/TV result is used, then its details are fetched."
        ),
    )


class MovieTrendingParams(ToolParams):
    media: Literal["movie", "tv", "all"] = Field(
        default="movie",
        description=(
            "Trending media type: 'movie' (default), 'tv' or 'all' (when 'all', TMDB "
            "person entries are skipped and only movie/tv items are returned)."
        ),
    )
    window: Literal["day", "week"] = Field(
        default="week",
        description="Trending window: 'day' or 'week' (default).",
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=(
            f"Maximum results to return from TMDB's first page (1-{MAX_LIMIT}, "
            f"default {DEFAULT_LIMIT})."
        ),
    )


class MovieRatingsParams(ToolParams):
    title: str | None = Field(
        default=None,
        max_length=MAX_QUERY_LENGTH,
        description=(
            "Movie or series title to look up on OMDb. Provide title or imdb_id "
            "(imdb_id wins if both are given)."
        ),
    )
    imdb_id: str | None = Field(
        default=None,
        max_length=16,
        description=(
            "Optional IMDb id such as 'tt1375666' (tt plus 7 or 8 digits); looked up "
            "with OMDb's i parameter."
        ),
    )
    year: int | None = Field(
        default=None,
        description=(
            "Optional release year for title lookups (sent as OMDb y; ignored when "
            "imdb_id is given)."
        ),
    )


# Short aliases matching the plugin's tool names.
SearchParams = MovieSearchParams
DetailParams = MovieDetailParams
TrendingParams = MovieTrendingParams
RatingsParams = MovieRatingsParams


def _error(exc: MovieDeskError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Movie Desk {what} failed ({type(exc).__name__}).",
        {"reason": "error"},
    )


def _store(services: Services) -> MovieDeskStore:
    return MovieDeskStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except MovieDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def search(services: Services, args: MovieSearchParams) -> object:
    try:
        return _store(services).search(
            query=args.query,
            year=args.year,
            media=args.media,
            limit=args.limit,
        )
    except MovieDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)


def detail(services: Services, args: MovieDetailParams) -> object:
    try:
        return _store(services).detail(
            tmdb_id=args.tmdb_id,
            media_type=args.media_type,
            query=args.query,
        )
    except MovieDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("detail", exc)


def trending(services: Services, args: MovieTrendingParams) -> object:
    try:
        return _store(services).trending(
            media=args.media,
            window=args.window,
            limit=args.limit,
        )
    except MovieDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("trending", exc)


def ratings(services: Services, args: MovieRatingsParams) -> object:
    try:
        return _store(services).ratings(
            title=args.title,
            imdb_id=args.imdb_id,
            year=args.year,
        )
    except MovieDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("ratings", exc)
