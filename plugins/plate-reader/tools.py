"""Parameter models and handlers for the plate-reader plugin."""
from __future__ import annotations

from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import PlateError, PlateStore


class WatchlistParams(ToolParams):
    action: Literal["list", "add", "remove"] = Field(default="list", description="Watchlist action.")
    plate: str | None = Field(default=None, description="Plate string for add/remove.")
    list_type: Literal["watch", "allow", "block"] | None = Field(default=None, description="List type.")
    label: str | None = Field(default=None, description="Short label/name.")
    notes: str | None = Field(default=None, description="Notes.")


class RecordParams(ToolParams):
    plate: str = Field(description="Plate text (normalized to uppercase alphanumerics).")
    camera: str = Field(default="", description="Camera id.")
    frame_id: int | None = Field(default=None, description="Camera frame id.")
    confidence: float = Field(default=1.0, description="Confidence 0-1.")
    jurisdiction: str = Field(default="", description="Jurisdiction code (optional).")
    bbox: list[float] | None = Field(default=None, description="Optional bbox [x,y,w,h].")
    image_path: str = Field(default="", description="Optional source image path.")
    at: str | None = Field(default=None, description="Read time (ISO-8601 or epoch; default now).")


class DetectParams(ToolParams):
    frame_path: str = Field(default="", description="Image file to OCR with tesseract.")
    camera: str = Field(default="", description="Camera id.")
    frame_id: int | None = Field(default=None, description="Camera frame id.")
    plates: list[str] | None = Field(default=None, description="Manual plate strings (skip OCR).")
    at: str | None = Field(default=None, description="Read time.")
    confidence: float = Field(default=1.0, description="Confidence to attach to OCR results.")


class ReadsParams(ToolParams):
    camera: str | None = Field(default=None, description="Filter by camera.")
    plate: str | None = Field(default=None, description="Filter by plate (matches hash).")
    watchlist_hit: bool | None = Field(default=None, description="Only watchlist hits or only non-hits.")
    since: str | None = Field(default=None, description="Lower time bound.")
    until: str | None = Field(default=None, description="Upper time bound.")
    limit: int = Field(default=50, description="Max reads (1-500).")


class SummaryParams(ToolParams):
    since: str | None = Field(default=None, description="Only count reads at/after this time.")


def _error(exc: PlateError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> PlateStore:
    return PlateStore(services)


def watchlist(services: Services, args: WatchlistParams) -> object:
    try:
        return _store(services).watchlist(action=args.action, plate=args.plate,
                                          list_type=args.list_type, label=args.label, notes=args.notes)
    except PlateError as exc:
        raise _error(exc) from exc


def record(services: Services, args: RecordParams) -> object:
    try:
        return _store(services).record_read(**args.model_dump())
    except PlateError as exc:
        raise _error(exc) from exc


def detect(services: Services, args: DetectParams) -> object:
    try:
        return _store(services).detect(frame_path=args.frame_path, camera=args.camera,
                                       frame_id=args.frame_id, plates=args.plates,
                                       at=args.at, confidence=args.confidence)
    except PlateError as exc:
        raise _error(exc) from exc


def reads(services: Services, args: ReadsParams) -> object:
    try:
        rows = _store(services).reads(**args.model_dump())
    except PlateError as exc:
        raise _error(exc) from exc
    return {"count": len(rows), "reads": rows}


def summary(services: Services, args: SummaryParams) -> object:
    try:
        return _store(services).summary(since=args.since)
    except PlateError as exc:
        raise _error(exc) from exc


def status(services: Services) -> object:
    return _store(services).status()
