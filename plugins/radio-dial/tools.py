"""Parameter models and handlers for the radio-dial plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_SEARCH_LIMIT,
    DEFAULT_TOP_LIMIT,
    MAX_LIMIT,
    RadioDialStore,
    RadioError,
)


class RadioSearchParams(ToolParams):
    query: str | None = Field(
        default=None,
        description="Optional station name search text (case-insensitive substring match).",
    )
    country: str | None = Field(
        default=None,
        description="Optional ISO 3166-1 alpha-2 country code (e.g. US, CA, GB).",
    )
    tag: str | None = Field(
        default=None,
        description="Optional tag/genre filter (e.g. jazz, news, classical).",
    )
    language: str | None = Field(
        default=None,
        description="Optional station language filter (e.g. english, french, spanish).",
    )
    limit: int = Field(
        default=DEFAULT_SEARCH_LIMIT,
        description=f"Maximum stations to return (1-{MAX_LIMIT}, default {DEFAULT_SEARCH_LIMIT}).",
    )


class RadioTopParams(ToolParams):
    country: str | None = Field(
        default=None,
        description="Optional ISO 3166-1 alpha-2 country code to filter the top stations.",
    )
    limit: int = Field(
        default=DEFAULT_TOP_LIMIT,
        description=f"Maximum stations to return (1-{MAX_LIMIT}, default {DEFAULT_TOP_LIMIT}).",
    )


class RadioStationParams(ToolParams):
    uuid: str = Field(description="Radio Browser station UUID (canonical 8-4-4-4-12 hex).")


# Convenience aliases without the plugin prefix.
SearchParams = RadioSearchParams
TopParams = RadioTopParams
StationParams = RadioStationParams


def _error(exc: RadioError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Radio Dial {what} failed ({type(exc).__name__}).",
        {"reason": "internal_error"},
    )


def _store(services: Services) -> RadioDialStore:
    return RadioDialStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except RadioError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def search(services: Services, args: RadioSearchParams) -> object:
    try:
        return _store(services).search(
            query=args.query,
            country=args.country,
            tag=args.tag,
            language=args.language,
            limit=args.limit,
        )
    except RadioError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)


def top(services: Services, args: RadioTopParams) -> object:
    try:
        return _store(services).top(country=args.country, limit=args.limit)
    except RadioError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("top", exc)


def station(services: Services, args: RadioStationParams) -> object:
    try:
        return _store(services).station(uuid=args.uuid)
    except RadioError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("station", exc)


# Aliases matching the handle_* naming used by some Eva plugins.
handle_status = status
handle_search = search
handle_top = top
handle_station = station
