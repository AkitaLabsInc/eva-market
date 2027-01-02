"""Model-facing parameter models and tool handlers for the removable-media plugin."""
from __future__ import annotations

from pathlib import Path

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from . import media as _media
from .media import MediaError


class ListParams(ToolParams):
    pass


class InfoParams(ToolParams):
    target: str = Field(description="Mountpoint or /dev/... device to describe.")


class MountParams(ToolParams):
    device: str = Field(description="Device to mount, e.g. /dev/sd0d or /dev/sda1 (absolute /dev path).")
    mountpoint: str = Field(description="Existing empty-ish directory to mount on, e.g. /mnt/usb. System paths are refused.")
    fstype: str | None = Field(default=None, description="Filesystem type hint: msdos/vfat, exfat, ext2, ntfs, udf, cd9660 ... (optional; kernel probing otherwise).")
    read_only: bool = Field(default=True, description="Mount read-only (default true).")
    confirm: bool = Field(default=False, description="Must be true or the call is refused without running anything.")


class UnmountParams(ToolParams):
    target: str = Field(description="Mountpoint or device to unmount. System mounts are refused.")
    confirm: bool = Field(default=False, description="Must be true or the call is refused without running anything.")


class InventoryParams(ToolParams):
    path: str = Field(description="Mounted tree root to walk (read-only).")
    max_entries: int = Field(default=10000, description="Cap on files+dirs visited (default 10000).")
    max_seconds: int = Field(default=30, description="Wall-clock cap for the walk in seconds (default 30).")


class AnalyzeParams(ToolParams):
    path: str = Field(description="Mounted tree root to scan for audio/video (read-only).")
    max_media: int = Field(default=50, description="Max media files to ffprobe (default 50).")
    max_seconds: int = Field(default=120, description="Wall-clock cap in seconds (default 120).")
    max_entries: int = Field(default=10000, description="Cap on files+dirs visited while scanning (default 10000).")
    hash_manifest: bool = Field(default=False, description="SHA-256 the probed files and write a dedupe manifest into the plugin data dir.")


class StatusParams(ToolParams):
    pass


def _error(exc: MediaError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _settings_get(services: Services, key: str, default=None):
    try:
        value = services.settings.get(key)  # type: ignore[attr-defined]
    except Exception:
        return default
    return default if value is None else value


def _data_dir(services: Services):
    value = getattr(services, "data_dir", None)
    return str(value) if value else None


def media_list(services: Services, args: ListParams) -> object:
    try:
        return _media.list_media()
    except MediaError as exc:
        return _error(exc)


def media_info(services: Services, args: InfoParams) -> object:
    try:
        return _media.info_media(args.target)
    except MediaError as exc:
        return _error(exc)


def media_mount(services: Services, args: MountParams) -> object:
    try:
        return _media.mount_media(
            args.device, args.mountpoint, fstype=args.fstype,
            read_only=args.read_only, confirm=args.confirm,
            auto_analyze=bool(_settings_get(services, "auto_analyze_on_mount", False)),
            data_dir=_data_dir(services))
    except MediaError as exc:
        return _error(exc)


def media_unmount(services: Services, args: UnmountParams) -> object:
    try:
        return _media.unmount_media(args.target, confirm=args.confirm)
    except MediaError as exc:
        return _error(exc)


def media_inventory(services: Services, args: InventoryParams) -> object:
    try:
        return _media.inventory_media(args.path, max_entries=args.max_entries,
                                      max_seconds=args.max_seconds)
    except MediaError as exc:
        return _error(exc)


def media_analyze(services: Services, args: AnalyzeParams) -> object:
    try:
        return _media.analyze_media(
            args.path, max_media=args.max_media, max_seconds=args.max_seconds,
            max_entries=args.max_entries, hash_manifest=args.hash_manifest,
            data_dir=_data_dir(services))
    except MediaError as exc:
        return _error(exc)


def media_status(services: Services, args: StatusParams | None = None) -> object:
    settings: dict = {}
    try:
        # FakeServices/real services may expose settings as a mapping-like object;
        # tool_status only needs .get(), so pass a tiny adapter via dict when possible.
        raw = getattr(services, "settings", None)
        if raw is not None and hasattr(raw, "get"):
            settings = {"auto_analyze_on_mount": bool(raw.get("auto_analyze_on_mount", False) or False)}
    except Exception:
        settings = {}
    return _media.tool_status(settings=settings)
