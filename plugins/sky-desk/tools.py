"""Parameter models and handlers for the sky-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import (
    MAX_TZ_HOURS,
    MAX_YEAR,
    MIN_TZ_HOURS,
    MIN_YEAR,
    SkyDeskError,
    SkyDeskStore,
)


class SunParams(ToolParams):
    lat: float = Field(
        ge=-90,
        le=90,
        description="Latitude in decimal degrees (-90 to 90; north positive).",
    )
    lon: float = Field(
        ge=-180,
        le=180,
        description="Longitude in decimal degrees (-180 to 180; east positive).",
    )
    date: str | None = Field(
        default=None,
        max_length=16,
        description=(
            "Calendar date YYYY-MM-DD (UTC); default today UTC. Supported range "
            f"{MIN_YEAR}-01-01 to {MAX_YEAR}-12-31."
        ),
    )
    timezone: float = Field(
        default=0.0,
        ge=MIN_TZ_HOURS,
        le=MAX_TZ_HOURS,
        description=(
            "Fixed UTC offset in hours, east-positive (e.g. -5 for EST, 5.5 for "
            "India); default 0 = UTC. No daylight-saving rules are applied."
        ),
    )


class MoonParams(ToolParams):
    date: str | None = Field(
        default=None,
        max_length=16,
        description=(
            "Calendar date YYYY-MM-DD (UTC); default today UTC. Phase values are "
            f"computed for 12:00 UTC on this date. Range {MIN_YEAR}-01-01 to "
            f"{MAX_YEAR}-12-31."
        ),
    )


# Short aliases matching the plugin's tool names.
SkySunParams = SunParams
SkyMoonParams = MoonParams


def _error(exc: SkyDeskError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Sky Desk {what} failed ({type(exc).__name__}).",
        {"reason": "error"},
    )


def _store(services: Services) -> SkyDeskStore:
    return SkyDeskStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except SkyDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def sun(services: Services, args: SunParams) -> object:
    try:
        return _store(services).sun(
            lat=args.lat,
            lon=args.lon,
            date=args.date,
            timezone=args.timezone,
        )
    except SkyDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("sun", exc)


def moon(services: Services, args: MoonParams) -> object:
    try:
        return _store(services).moon(date=args.date)
    except SkyDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("moon", exc)


def iss(services: Services) -> object:
    try:
        return _store(services).iss()
    except SkyDeskError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("iss", exc)
