"""Model-facing parameter models and tool handlers for the usb-phones plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .service import PhoneError, phone_files, phone_info, phone_pull, phone_screenshot, list_phones,phone_status


class InfoParams(ToolParams):
    serial: str | None = Field(default=None, description="Device serial/UDID from phone_list. Omit when exactly one phone is connected.")
    platform: Literal["auto", "android", "ios"] = Field(default="auto", description="auto (resolve from the connected devices), android, or ios.")


class FilesParams(ToolParams):
    path: str = Field(default="/sdcard", description="Absolute directory on the phone to list, e.g. /sdcard or /sdcard/DCIM.")
    serial: str | None = Field(default=None, description="Device serial from phone_list (required when several phones are connected).")
    platform: Literal["auto", "android", "ios"] = Field(default="auto", description="auto, android, or ios (ios is unsupported for listing and returns an honest error).")
    limit: int | None = Field(default=None, description="Max entries to return (hard-capped by the max_file_entries setting, absolute max 500).")


class PullParams(ToolParams):
    device_path: str = Field(description="Absolute file or directory path on the phone, e.g. /sdcard/DCIM/photo.jpg.")
    local_path: str | None = Field(default=None, description="Local destination file path (or an existing directory). Omit to pull into the plugin data dir pulls/ folder. Absolute paths outside the plugin data dir / profile home are refused unless allow_external_destinations is set.")
    serial: str | None = Field(default=None, description="Device serial from phone_list.")
    platform: Literal["auto", "android", "ios"] = Field(default="auto", description="auto, android, or ios (ios is unsupported for pulling).")
    confirm: bool = Field(default=False, description="Must be true: pulling copies phone content onto this host and only runs on an explicit confirmed call.")


class ScreenshotParams(ToolParams):
    serial: str | None = Field(default=None, description="Device serial from phone_list.")
    platform: Literal["auto", "android", "ios"] = Field(default="auto", description="auto, android, or ios (ios screenshots are unsupported and return an honest error).")


def _error(exc: PhoneError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def list_(services: Services) -> object:
    try:
        return list_phones(services)
    except PhoneError as exc:
        return _error(exc)


def status(services: Services) -> object:
    return phone_status(services)


def info(services: Services, args: InfoParams) -> object:
    try:
        return phone_info(services, serial=args.serial, platform=args.platform)
    except PhoneError as exc:
        return _error(exc)


def files(services: Services, args: FilesParams) -> object:
    try:
        return phone_files(services, path=args.path, serial=args.serial,
                           limit=args.limit, platform=args.platform)
    except PhoneError as exc:
        return _error(exc)


def pull(services: Services, args: PullParams) -> object:
    try:
        return phone_pull(services, device_path=args.device_path, local_path=args.local_path,
                          serial=args.serial, confirm=args.confirm, platform=args.platform)
    except PhoneError as exc:
        return _error(exc)


def screenshot(services: Services, args: ScreenshotParams) -> object:
    try:
        return phone_screenshot(services, serial=args.serial, platform=args.platform)
    except PhoneError as exc:
        return _error(exc)
