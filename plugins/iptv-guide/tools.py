"""Parameter models and handlers for the iptv-guide plugin."""
from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_COUNTRIES_LIMIT,
    DEFAULT_SEARCH_LIMIT,
    MAX_COUNTRIES_LIMIT,
    MAX_SEARCH_LIMIT,
    GuideError,
    GuideStore,
)


class IptvSearchParams(ToolParams):
    query: str | None = Field(
        default=None,
        description=(
            "Optional channel name or id text; all words must match case-insensitively "
            "(e.g. 'bbc news')."
        ),
    )
    country: str | None = Field(
        default=None,
        description=(
            "Optional ISO2 country code (US, CA, UK, FR, DE...); GB is accepted as an alias "
            "for UK. Uses that country's own M3U playlist."
        ),
    )
    category: str | None = Field(
        default=None,
        description=(
            "Optional IPTV-org category id, e.g. news, sports, music, kids, documentary, "
            "movies, general."
        ),
    )
    limit: int = Field(
        default=DEFAULT_SEARCH_LIMIT,
        description=f"Maximum channels to return (1-{MAX_SEARCH_LIMIT}, default {DEFAULT_SEARCH_LIMIT}).",
    )
    refresh: bool = Field(
        default=False,
        description="Ignore cached metadata/playlist and refetch from IPTV-org.",
    )


class IptvCountriesParams(ToolParams):
    limit: int = Field(
        default=DEFAULT_COUNTRIES_LIMIT,
        description=(
            f"Maximum countries to return (1-{MAX_COUNTRIES_LIMIT}, default {DEFAULT_COUNTRIES_LIMIT})."
        ),
    )
    refresh: bool = Field(
        default=False,
        description="Ignore cached metadata and refetch from IPTV-org.",
    )


class IptvChannelParams(ToolParams):
    channel_id: str | None = Field(
        default=None,
        description=(
            "IPTV-org channel id, e.g. Fox.us or CBCNews.ca (optionally with a feed, "
            "e.g. Fox.us@East). Takes precedence over name when both are given."
        ),
    )
    name: str | None = Field(
        default=None,
        description=(
            "Exact channel name (case-insensitive), e.g. 'CBC News'. Uses the country "
            "playlist when country is given, otherwise the global playlist."
        ),
    )
    country: str | None = Field(
        default=None,
        description="Optional ISO2 country code to scope a name lookup or disambiguate a channel id.",
    )
    refresh: bool = Field(
        default=False,
        description="Ignore cached metadata/playlist and refetch from IPTV-org.",
    )


class IptvStreamsParams(ToolParams):
    channel_id: str | None = Field(
        default=None,
        description=(
            "IPTV-org channel id (optionally with @feed) whose streams should be resolved. "
            "Takes precedence over query when both are given."
        ),
    )
    query: str | None = Field(
        default=None,
        description="Search text for channels when channel_id is omitted; all words must match.",
    )
    country: str | None = Field(
        default=None,
        description="Optional ISO2 country code (GB accepted for UK).",
    )
    category: str | None = Field(
        default=None,
        description="Optional category id filter when searching by query.",
    )
    limit: int = Field(
        default=DEFAULT_SEARCH_LIMIT,
        description=f"Maximum streams to return (1-{MAX_SEARCH_LIMIT}, default {DEFAULT_SEARCH_LIMIT}).",
    )
    refresh: bool = Field(
        default=False,
        description="Ignore cached metadata/playlist and refetch from IPTV-org.",
    )


def _error(exc: GuideError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"IPTV Guide {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return GuideStore(services).status()
    except GuideError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_search(services: Services, args: IptvSearchParams) -> Any:
    try:
        return GuideStore(services).search(
            query=args.query,
            country=args.country,
            category=args.category,
            limit=args.limit,
            refresh=args.refresh,
        )
    except GuideError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)


def handle_countries(services: Services, args: IptvCountriesParams) -> Any:
    try:
        return GuideStore(services).countries(limit=args.limit, refresh=args.refresh)
    except GuideError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("countries", exc)


def handle_channel(services: Services, args: IptvChannelParams) -> Any:
    try:
        return GuideStore(services).channel(
            channel_id=args.channel_id,
            name=args.name,
            country=args.country,
            refresh=args.refresh,
        )
    except GuideError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("channel", exc)


def handle_streams(services: Services, args: IptvStreamsParams) -> Any:
    try:
        return GuideStore(services).streams(
            channel_id=args.channel_id,
            query=args.query,
            country=args.country,
            category=args.category,
            limit=args.limit,
            refresh=args.refresh,
        )
    except GuideError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("streams", exc)
