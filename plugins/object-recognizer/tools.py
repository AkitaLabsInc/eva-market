"""Parameter models and handlers for the object-recognizer plugin."""
from __future__ import annotations

from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import ObjectError, ObjectStore


class DetectParams(ToolParams):
    detections: list[dict[str, Any]] | None = Field(
        default=None, description="Detections: [{label, confidence, bbox:[x,y,w,h], attributes}] (manual backend).")
    camera: str = Field(default="", description="Camera id/source label.")
    frame_id: int | None = Field(default=None, description="Camera-gateway frame id (optional).")
    frame_path: str = Field(default="", description="Path to the frame image for an HTTP detector backend.")
    at: str | None = Field(default=None, description="When the frame was taken (ISO-8601 or epoch; default now).")
    backend: Literal["manual", "http"] | None = Field(default=None, description="Override configured backend.")
    min_confidence: float | None = Field(default=None, description="Override minimum confidence for this call.")


class EventsParams(ToolParams):
    camera: str | None = Field(default=None, description="Filter by camera.")
    label: str | None = Field(default=None, description="Filter by label, e.g. person, car, package.")
    min_confidence: float | None = Field(default=None, description="Minimum confidence.")
    since: str | None = Field(default=None, description="Only detections at/after this time.")
    until: str | None = Field(default=None, description="Only detections at/before this time.")
    limit: int = Field(default=50, description="Max detections (1-500).")


class SummaryParams(ToolParams):
    since: str | None = Field(default=None, description="Only count detections at/after this time.")


def _error(exc: ObjectError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> ObjectStore:
    return ObjectStore(services)


def detect(services: Services, args: DetectParams) -> object:
    try:
        return _store(services).detect(
            detections=args.detections, camera=args.camera, frame_id=args.frame_id,
            frame_path=args.frame_path, at=args.at, backend=args.backend,
            min_confidence=args.min_confidence)
    except ObjectError as exc:
        raise _error(exc) from exc


def events(services: Services, args: EventsParams) -> object:
    try:
        rows = _store(services).events(**args.model_dump())
    except ObjectError as exc:
        raise _error(exc) from exc
    return {"count": len(rows), "detections": rows}


def summary(services: Services, args: SummaryParams) -> object:
    try:
        return _store(services).summary(since=args.since)
    except ObjectError as exc:
        raise _error(exc) from exc


def status(services: Services) -> object:
    return _store(services).status()
