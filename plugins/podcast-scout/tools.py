"""Parameter models and handlers for the podcast-scout plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import PodcastError, PodcastStore


class PodcastSearchParams(ToolParams):
    query: str = Field(
        ...,
        description=(
            "Search terms, e.g. 'history' or 'science podcasts'. "
            "Up to 256 characters."
        ),
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=25,
        description=(
            "Maximum podcasts to return (1-25). Omit to use the plugin's "
            "default_search_limit setting."
        ),
    )


class PodcastEpisodesParams(ToolParams):
    feed_url: str | None = Field(
        default=None,
        description=(
            "RSS feed URL from a podcast_search result. Provide this or "
            "podcast_id (not both)."
        ),
    )
    podcast_id: int | str | None = Field(
        default=None,
        description=(
            "Numeric Apple Podcasts collection id (from podcast_search's id "
            "when source is apple). Resolved to its public feed_url via the "
            "iTunes lookup endpoint. Provide this or feed_url (not both)."
        ),
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=25,
        description=(
            "Maximum latest episodes to return (1-25). Omit to use the "
            "plugin's default_episodes_limit setting."
        ),
    )


class PodcastTrendingParams(ToolParams):
    limit: int | None = Field(
        default=None,
        ge=1,
        le=25,
        description=(
            "Maximum trending podcasts to return (1-25). Omit to use the "
            "plugin's default_trending_limit setting. Requires Podcast Index "
            "credentials."
        ),
    )


def _error(exc: PodcastError) -> ToolError:
    details: dict[str, object] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def status(services: Services) -> object:
    try:
        return PodcastStore(services).status()
    except PodcastError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Podcast Scout status failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def search(services: Services, args: PodcastSearchParams) -> object:
    try:
        return PodcastStore(services).search(args.query, limit=args.limit)
    except PodcastError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Podcast Scout search failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def episodes(services: Services, args: PodcastEpisodesParams) -> object:
    try:
        return PodcastStore(services).episodes(
            feed_url=args.feed_url,
            podcast_id=args.podcast_id,
            limit=args.limit,
        )
    except PodcastError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Podcast Scout episode lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def trending(services: Services, args: PodcastTrendingParams) -> object:
    try:
        return PodcastStore(services).trending(limit=args.limit)
    except PodcastError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Podcast Scout trending failed ({type(exc).__name__}).",
            {"reason": "error"},
        )
