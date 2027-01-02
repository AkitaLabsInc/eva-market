"""Parameter models and handlers for the kodi-desk plugin.

Every handler returns either a JSON-serializable result or a ``ToolError``; no
exception escapes the tool boundary, and no error text contains credentials or
request URLs.
"""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import KodiError, KodiStore


class DevicesParams(ToolParams):
    probe: bool = Field(
        default=False,
        description=(
            "When true, send JSONRPC.Ping to each Kodi device (per-device errors are isolated)."
        ),
    )


class DeviceParams(ToolParams):
    device_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Kodi device id from the configured devices registry, e.g. 'living-room'.",
    )


class ControlParams(ToolParams):
    device_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Kodi device id from the configured devices registry.",
    )
    action: str = Field(
        ...,
        min_length=1,
        max_length=32,
        description=(
            "Control action: play, pause, toggle, stop, next, previous, volume_up, "
            "volume_down, mute or set_volume (with volume)."
        ),
    )
    volume: int | None = Field(
        default=None,
        ge=0,
        le=100,
        description=(
            "Target volume 0-100; required for action set_volume and rejected for other actions."
        ),
    )


class SearchParams(ToolParams):
    device_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Kodi device id from the configured devices registry.",
    )
    query: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="Title/artist/album text to search (max 200 characters after normalization).",
    )
    library: str = Field(
        default="all",
        description=(
            "Library to search: all (default), movies, tvshows (episodes) or "
            "music (songs and albums)."
        ),
    )
    limit: int = Field(
        default=10,
        ge=1,
        description="Maximum results to return (1-25; values above 25 are clamped).",
    )


class PlayParams(ToolParams):
    device_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Kodi device id from the configured devices registry.",
    )
    media_type: str = Field(
        ...,
        min_length=1,
        max_length=32,
        description="Media type to play: movie, episode, song or album.",
    )
    item_id: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Kodi library id from kodi_search (movieid/episodeid/songid/albumid). "
            "Provide item_id or query, not both."
        ),
    )
    query: str | None = Field(
        default=None,
        min_length=1,
        max_length=500,
        description=(
            "Title to resolve through the Kodi library before playing. "
            "Provide item_id or query, not both."
        ),
    )


def _error(exc: KodiError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _unexpected(what: str, exc: BaseException) -> ToolError:
    return ToolError(
        f"Kodi Desk {what} failed ({type(exc).__name__}).", {"reason": "error"}
    )


def status(services: Services) -> object:
    try:
        return KodiStore(services).status()
    except KodiError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def devices(services: Services, args: DevicesParams) -> object:
    try:
        return KodiStore(services).devices(probe=bool(args.probe))
    except KodiError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("device listing", exc)


def now_playing(services: Services, args: DeviceParams) -> object:
    try:
        return KodiStore(services).now_playing(args.device_id)
    except KodiError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("now-playing lookup", exc)


def control(services: Services, args: ControlParams) -> object:
    try:
        return KodiStore(services).control(args.device_id, args.action, args.volume)
    except KodiError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("control action", exc)


def search(services: Services, args: SearchParams) -> object:
    try:
        return KodiStore(services).search(
            args.device_id, args.query, library=args.library, limit=args.limit
        )
    except KodiError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("library search", exc)


def play(services: Services, args: PlayParams) -> object:
    try:
        return KodiStore(services).play(
            args.device_id,
            args.media_type,
            item_id=args.item_id,
            query=args.query,
        )
    except KodiError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("playback request", exc)
