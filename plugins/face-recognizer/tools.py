"""Parameter models and handlers for the face-recognizer plugin."""
from __future__ import annotations

from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import FaceError, FaceStore


class EnrollParams(ToolParams):
    name: str = Field(description="Display name for the consented person.")
    embeddings: list[list[float]] = Field(description="One or more embedding vectors for this person.")
    consent: bool = Field(default=False, description="Must be true: the person consented to recognition.")
    consent_ref: str = Field(default="", description="Optional consent reference/date/note.")
    notes: str = Field(default="", description="Optional notes.")


class MatchParams(ToolParams):
    embedding: list[float] = Field(description="Embedding vector for the face to match.")
    camera: str = Field(default="", description="Camera id.")
    frame_id: int | None = Field(default=None, description="Camera frame id.")
    threshold: float | None = Field(default=None, description="Override match threshold (0-1).")
    record_unknown: bool = Field(default=True, description="Record anonymous unknown sighting when no match.")
    bbox: list[float] | None = Field(default=None, description="Optional bbox [x,y,w,h].")
    image_path: str = Field(default="", description="Optional image path.")
    at: str | None = Field(default=None, description="Sighting time (ISO-8601 or epoch; default now).")


class PeopleParams(ToolParams):
    action: Literal["list", "forget"] = Field(default="list", description="list or forget.")
    person_id: int | None = Field(default=None, description="Person id for forget.")


class SightingsParams(ToolParams):
    camera: str | None = Field(default=None, description="Filter by camera.")
    person_id: int | None = Field(default=None, description="Filter by known person id.")
    known: bool | None = Field(default=None, description="true = known only, false = unknown only.")
    since: str | None = Field(default=None, description="Lower time bound.")
    limit: int = Field(default=50, description="Max sightings (1-500).")


def _error(exc: FaceError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> FaceStore:
    return FaceStore(services)


def enroll(services: Services, args: EnrollParams) -> object:
    try:
        return _store(services).enroll(name=args.name, embeddings=args.embeddings,
                                       consent=args.consent, consent_ref=args.consent_ref, notes=args.notes)
    except FaceError as exc:
        raise _error(exc) from exc


def match(services: Services, args: MatchParams) -> object:
    try:
        return _store(services).match(embedding=args.embedding, camera=args.camera, frame_id=args.frame_id,
                                      threshold=args.threshold, record_unknown=args.record_unknown,
                                      bbox=args.bbox, image_path=args.image_path, at=args.at)
    except FaceError as exc:
        raise _error(exc) from exc


def people(services: Services, args: PeopleParams) -> object:
    try:
        return _store(services).people(action=args.action, person_id=args.person_id)
    except FaceError as exc:
        raise _error(exc) from exc


def sightings(services: Services, args: SightingsParams) -> object:
    try:
        rows = _store(services).sightings(**args.model_dump())
    except FaceError as exc:
        raise _error(exc) from exc
    return {"count": len(rows), "sightings": rows}


def status(services: Services) -> object:
    return _store(services).status()
