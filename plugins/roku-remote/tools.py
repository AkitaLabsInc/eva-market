"""Parameter models and handlers for the roku-remote plugin.

Every handler returns either a JSON-serializable result or a ``ToolError``; no
exception escapes the tool boundary, and no error text contains request URLs or
raw exception details.
"""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import RokuError, RokuStore


class DevicesParams(ToolParams):
    probe: bool = Field(
        default=False,
        description="When true, fetch device-info from each Roku (per-device errors are isolated).",
    )


class DeviceParams(ToolParams):
    device_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Roku id from the configured devices registry, e.g. 'living-room'.",
    )


class LaunchParams(ToolParams):
    device_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Roku id from the configured devices registry.",
    )
    app_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description=(
            "Roku app id to launch (e.g. '12' or 'dev'). Provide app_id or app_name, not both."
        ),
    )
    app_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description=(
            "Installed app name to match case-insensitively (e.g. 'Netflix'). "
            "Provide app_id or app_name, not both."
        ),
    )


class KeyParams(ToolParams):
    device_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Roku id from the configured devices registry.",
    )
    key: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description=(
            "Allowlisted remote key: Home, Rev, Fwd, Play, Select, Left, Right, Down, "
            "Up, Back, InstantReplay, Info, Backspace, Search, Enter, VolumeDown, "
            "VolumeUp, VolumeMute, PowerOff, ChannelUp or ChannelDown."
        ),
    )


class SearchParams(ToolParams):
    device_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Roku id from the configured devices registry.",
    )
    query: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="Search title text (max 200 characters after whitespace normalization).",
    )
    search_type: str = Field(
        default="movie",
        description="ECP search type: movie (default), tv-show, person, channel or game.",
    )


def _error(exc: RokuError) -> ToolError:
    details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
    if exc.details:
        details.update(exc.details)
    return ToolError(str(exc), details)


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Roku Remote {what} failed ({type(exc).__name__}).", {"reason": "error"}
    )


def status(services: Services) -> object:
    try:
        return RokuStore(services).status()
    except RokuError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def devices(services: Services, args: DevicesParams) -> object:
    try:
        return RokuStore(services).devices(probe=bool(args.probe))
    except RokuError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("device listing", exc)


def apps(services: Services, args: DeviceParams) -> object:
    try:
        return RokuStore(services).apps(args.device_id)
    except RokuError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("app listing", exc)


def launch(services: Services, args: LaunchParams) -> object:
    try:
        return RokuStore(services).launch(
            args.device_id, app_id=args.app_id, app_name=args.app_name
        )
    except RokuError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("app launch", exc)


def key(services: Services, args: KeyParams) -> object:
    try:
        return RokuStore(services).key(args.device_id, args.key)
    except RokuError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("key press", exc)


def search(services: Services, args: SearchParams) -> object:
    try:
        return RokuStore(services).search(
            args.device_id, args.query, args.search_type
        )
    except RokuError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("search", exc)
