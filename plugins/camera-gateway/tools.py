"""Parameter models and handlers for the camera-gateway plugin."""
from __future__ import annotations

from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import CameraError, CameraStore

CameraKind = Literal["sim", "file", "rtsp", "device"]


class AddCameraParams(ToolParams):
    name: str = Field(description="Display name; a lowercase slug becomes the camera id.")
    kind: CameraKind = Field(default="sim", description="sim, file, rtsp or device source kind.")
    uri: str = Field(default="", description="File path, rtsp:// URL or device path (empty for sim).")
    zone: str = Field(default="", description="Optional zone id from Sentinel.")
    meta: dict[str, Any] | None = Field(default=None, description="Optional metadata object.")
    id: str | None = Field(default=None, description="Explicit camera id (optional).")


class CameraIdParams(ToolParams):
    camera_id: str = Field(description="Camera id.")


class FramesParams(ToolParams):
    camera_id: str | None = Field(default=None, description="Filter by camera id.")
    since: str | None = Field(default=None, description="Only frames at/after this time.")
    limit: int = Field(default=50, description="Max frames (1-500).")


class PruneParams(ToolParams):
    retention_hours: float | None = Field(default=None, description="Override retention hours (1-87600).")


def _error(exc: CameraError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> CameraStore:
    return CameraStore(services)


def add(services: Services, args: AddCameraParams) -> object:
    try:
        return _store(services).camera_add(
            name=args.name, kind=args.kind, uri=args.uri, zone=args.zone, meta=args.meta, camera_id=args.id)
    except CameraError as exc:
        raise _error(exc) from exc


def cameras(services: Services) -> object:
    rows = _store(services).camera_list()
    return {"count": len(rows), "cameras": rows}


def remove(services: Services, args: CameraIdParams) -> object:
    try:
        return _store(services).camera_remove(args.camera_id)
    except CameraError as exc:
        raise _error(exc) from exc


def snapshot(services: Services, args: CameraIdParams) -> object:
    try:
        return _store(services).snapshot(args.camera_id)
    except CameraError as exc:
        raise _error(exc) from exc


def frames(services: Services, args: FramesParams) -> object:
    try:
        rows = _store(services).frames(camera_id=args.camera_id, since=args.since, limit=args.limit)
    except CameraError as exc:
        raise _error(exc) from exc
    return {"count": len(rows), "frames": rows}


def health(services: Services) -> object:
    return _store(services).health()


def prune(services: Services, args: PruneParams) -> object:
    return _store(services).prune(args.retention_hours)
