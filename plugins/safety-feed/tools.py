"""Parameter models and handlers for the safety-feed plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import DEFAULT_LIMIT, DEFAULT_SINCE_HOURS, MAX_LIMIT, MAX_SINCE_HOURS, MAX_TYPE_LENGTH
from .store import SafetyError, SafetyStore


class IncidentsParams(ToolParams):
    city: str = Field(
        ...,
        min_length=1,
        max_length=40,
        description=(
            "Verified city feed: 'seattle' (Seattle Fire 911 dispatch) or 'sf' "
            "(San Francisco Police incident reports). Aliases such as 'san-francisco' work."
        ),
    )
    since_hours: int = Field(
        default=DEFAULT_SINCE_HOURS,
        ge=1,
        le=MAX_SINCE_HOURS,
        description=(
            f"Look-back window in hours (1-{MAX_SINCE_HOURS}, default {DEFAULT_SINCE_HOURS}). "
            "Computed in UTC and converted to Pacific wall-clock time for the feed query."
        ),
    )
    type: str | None = Field(
        default=None,
        max_length=MAX_TYPE_LENGTH,
        description=(
            "Optional case-insensitive substring filter on the normalized type: Seattle "
            "dispatch type (e.g. 'fire', 'Aid Response') or SF incident_category (e.g. "
            "'Assault', 'Larceny Theft')."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum incidents to return (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )


def _store(services: Services) -> SafetyStore:
    return SafetyStore(services)


def _error(exc: SafetyError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except SafetyError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Safety status failed ({type(exc).__name__}).", {"reason": "error"})


def sources(services: Services) -> object:
    try:
        return _store(services).sources()
    except SafetyError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Safety sources failed ({type(exc).__name__}).", {"reason": "error"})


def incidents(services: Services, args: IncidentsParams) -> object:
    try:
        return _store(services).incidents(
            args.city,
            since_hours=args.since_hours,
            type=args.type,
            limit=args.limit,
        )
    except SafetyError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Safety incidents failed ({type(exc).__name__}).", {"reason": "error"})


# Friendly alias matching the tool name.
safety_incidents = incidents
