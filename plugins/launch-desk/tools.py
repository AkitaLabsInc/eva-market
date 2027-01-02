"""Parameter models and handlers for the launch-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    DEFAULT_PREVIOUS_LIMIT,
    DEFAULT_UPCOMING_LIMIT,
    MAX_FILTER_CHARS,
    MAX_PREVIOUS_LIMIT,
    MAX_UPCOMING_LIMIT,
    LaunchDeskError,
    LaunchDeskStore,
)


class LaunchUpcomingParams(ToolParams):
    limit: int = Field(
        default=DEFAULT_UPCOMING_LIMIT,
        ge=1,
        le=MAX_UPCOMING_LIMIT,
        description=(
            f"Maximum upcoming launches to return (1-{MAX_UPCOMING_LIMIT}, default "
            f"{DEFAULT_UPCOMING_LIMIT})."
        ),
    )
    provider: str | None = Field(
        default=None,
        max_length=MAX_FILTER_CHARS,
        description=(
            "Optional launch service provider filter matched locally, "
            "case-insensitively, against provider name and abbreviation (e.g. "
            "'SpaceX'). When set, a wider window is fetched and matched locally."
        ),
    )
    country: str | None = Field(
        default=None,
        max_length=MAX_FILTER_CHARS,
        description=(
            "Optional country/location filter matched locally against pad country "
            "codes/names, location name and provider country (e.g. 'US', 'USA', "
            "'Japan', 'Cape Canaveral')."
        ),
    )


class LaunchDetailParams(ToolParams):
    id: str = Field(
        min_length=1,
        max_length=64,
        description=(
            "Launch Library 2 launch id (UUID from launch_upcoming, e.g. "
            "'c277ebf9-3ce3-49d6-b212-2f350a2b89ee')."
        ),
    )


class LaunchPreviousParams(ToolParams):
    limit: int = Field(
        default=DEFAULT_PREVIOUS_LIMIT,
        ge=1,
        le=MAX_PREVIOUS_LIMIT,
        description=(
            f"Maximum recent past launches to return (1-{MAX_PREVIOUS_LIMIT}, "
            f"default {DEFAULT_PREVIOUS_LIMIT})."
        ),
    )


# Short aliases matching the plugin's tool names.
UpcomingParams = LaunchUpcomingParams
DetailParams = LaunchDetailParams
PreviousParams = LaunchPreviousParams


def _error(exc: LaunchDeskError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Launch Desk {what} failed ({type(exc).__name__}).",
        {"reason": "error"},
    )


def _store(services: Services) -> LaunchDeskStore:
    return LaunchDeskStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except LaunchDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def upcoming(services: Services, args: LaunchUpcomingParams) -> object:
    try:
        return _store(services).upcoming(
            limit=args.limit, provider=args.provider, country=args.country
        )
    except LaunchDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("upcoming", exc)


def detail(services: Services, args: LaunchDetailParams) -> object:
    try:
        return _store(services).detail(id=args.id)
    except LaunchDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("detail", exc)


def previous(services: Services, args: LaunchPreviousParams) -> object:
    try:
        return _store(services).previous(limit=args.limit)
    except LaunchDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("previous", exc)
