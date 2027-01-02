"""Parameter models and handlers for the webcams plugin (toolset ``webcams``)."""
from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .core import WebcamError, WebcamService


class WebcamInfoParams(ToolParams):
    device: str = Field(description="Device to probe: /dev/videoN (Linux/BSD), an avfoundation "
                                    "index or name (macOS), or a dshow name / video=<name> (Windows).")


class WebcamSnapshotParams(ToolParams):
    device: str = Field(description="Device to grab one PNG frame from (see webcam_info device forms).")
    size: str | None = Field(default=None, description="Optional frame size like 1280x720.")


class WebcamClipParams(ToolParams):
    device: str = Field(description="Device to record from (see webcam_info device forms).")
    seconds: int = Field(default=5, ge=1, le=60, description="Clip length in seconds (1-60).")
    size: str | None = Field(default=None, description="Optional frame size like 1280x720.")


def _error(exc: WebcamError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _service(services: Services) -> WebcamService:
    return WebcamService(services)


def list_devices(services: Services) -> object:
    try:
        return _service(services).list_devices()
    except WebcamError as exc:
        return _error(exc)


def info(services: Services, args: WebcamInfoParams) -> object:
    try:
        return _service(services).info(args.device)
    except WebcamError as exc:
        return _error(exc)


def snapshot(services: Services, args: WebcamSnapshotParams) -> object:
    try:
        return _service(services).snapshot(args.device, args.size)
    except WebcamError as exc:
        return _error(exc)


def clip(services: Services, args: WebcamClipParams) -> object:
    try:
        return _service(services).clip(args.device, args.seconds, args.size)
    except WebcamError as exc:
        return _error(exc)


def status(services: Services) -> object:
    try:
        return _service(services).status()
    except WebcamError as exc:
        return _error(exc)


__all__ = ["WebcamInfoParams", "WebcamSnapshotParams", "WebcamClipParams",
           "list_devices", "info", "snapshot", "clip", "status"]
