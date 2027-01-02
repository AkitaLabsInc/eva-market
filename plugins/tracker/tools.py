"""Parameter models and handlers for the tracker plugin."""
from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import TrackError, TrackStore


class UpdateParams(ToolParams):
    camera: str = Field(default="default", description="Camera id for this frame's detections.")
    detections: list[dict[str, Any]] = Field(
        default_factory=list, description="Detections: [{label, bbox:[x,y,w,h], confidence?, attributes?}].")
    at: str | None = Field(default=None, description="Frame time (ISO-8601 or epoch; default now).")


class ListParams(ToolParams):
    camera: str | None = Field(default=None, description="Filter by camera.")
    label: str | None = Field(default=None, description="Filter by label.")
    state: str | None = Field(default=None, description="active, lost or all (default all).")
    limit: int = Field(default=50, description="Max tracks (1-500).")


class TrackIdParams(ToolParams):
    track_id: int = Field(description="Track id.")


class SummaryParams(ToolParams):
    camera: str | None = Field(default=None, description="Filter by camera.")


class ResetParams(ToolParams):
    camera: str | None = Field(default=None, description="Only reset this camera.")
    state: str | None = Field(default=None, description="Only remove active or lost tracks.")


def _error(exc: TrackError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> TrackStore:
    return TrackStore(services)


def update(services: Services, args: UpdateParams) -> object:
    try:
        return _store(services).track_update(camera=args.camera, detections=args.detections, at=args.at)
    except TrackError as exc:
        raise _error(exc) from exc


def tracks(services: Services, args: ListParams) -> object:
    try:
        rows = _store(services).track_list(camera=args.camera, label=args.label,
                                           state=args.state, limit=args.limit)
    except TrackError as exc:
        raise _error(exc) from exc
    return {"count": len(rows), "tracks": rows}


def track(services: Services, args: TrackIdParams) -> object:
    try:
        return _store(services).track_get(args.track_id)
    except TrackError as exc:
        raise _error(exc) from exc


def summary(services: Services, args: SummaryParams) -> object:
    return _store(services).track_summary(camera=args.camera)


def reset(services: Services, args: ResetParams) -> object:
    try:
        return _store(services).track_reset(camera=args.camera, state=args.state)
    except TrackError as exc:
        raise _error(exc) from exc
