"""Parameter models and handlers for the music-desk plugin."""

from __future__ import annotations

from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    MusicError,
    artist as _artist,
    releases as _releases,
    search as _search,
    status as _status,
)

MusicEntity = Literal["artist", "release", "recording"]


class SearchParams(ToolParams):
    query: str = Field(
        description=(
            "MusicBrainz search text, e.g. 'Miles Davis', 'Kind of Blue' or "
            "'So What' (1-200 characters)."
        ),
    )
    entity: MusicEntity = Field(
        default="artist",
        description="Entity to search: artist, release or recording (default artist).",
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        description=f"Maximum results to return (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )


class ArtistParams(ToolParams):
    mbid: str = Field(
        description=(
            "MusicBrainz artist MBID (UUID, e.g. "
            "561d854a-6a28-4aa7-8c99-323e6ce46c2a)."
        ),
    )


class ReleasesParams(ToolParams):
    query: str = Field(
        description=(
            "Release-group search text, e.g. 'Kind of Blue' or 'Miles Davis "
            "Kind of Blue' (1-200 characters)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        description=f"Maximum results to return (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )


def _error(exc: MusicError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {
        "reason": exc.reason
    }
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Music desk {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def handle_status(services: Services) -> Any:
    try:
        return _status(services)
    except MusicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_search(services: Services, args: SearchParams) -> Any:
    try:
        return _search(services, args.query, args.entity, args.limit)
    except MusicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)


def handle_artist(services: Services, args: ArtistParams) -> Any:
    try:
        return _artist(services, args.mbid)
    except MusicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("artist", exc)


def handle_releases(services: Services, args: ReleasesParams) -> Any:
    try:
        return _releases(services, args.query, args.limit)
    except MusicError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("releases", exc)
