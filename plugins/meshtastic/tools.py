"""Model-facing parameter models and handlers for the meshtastic plugin."""
from __future__ import annotations

from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import MeshError, MeshService

Priority = Literal["emergency", "high", "normal", "low"]


class SendParams(ToolParams):
    to: str = Field(description="Destination node id, node name, or ^all for broadcast.")
    text: str = Field(default="", description="Message text (max 1200 chars).")
    channel: str | None = Field(default=None, description="Channel name (default from settings, usually 'primary').")
    kind: Literal["text", "alert", "status", "cmd", "telemetry", "position"] = Field(
        default="text", description="Message kind: text, alert, status, cmd, telemetry or position.")
    priority: Priority = Field(default="normal", description="emergency, high, normal or low.")
    want_ack: bool = Field(default=False, description="Ask the radio for an acknowledgement.")
    payload: dict[str, Any] | None = Field(default=None, description="Optional structured payload.")


class MessagesParams(ToolParams):
    direction: Literal["in", "out"] | None = Field(default=None, description="Filter inbound or outbound.")
    kind: str | None = Field(default=None, description="Filter by kind.")
    status: str | None = Field(default=None, description="Filter by status (queued/sent/delivered/received/failed).")
    channel: str | None = Field(default=None, description="Filter by channel.")
    since: str | None = Field(default=None, description="Only messages at/after this time (ISO-8601 or epoch).")
    since_id: int | None = Field(default=None, description="Only messages with id greater than this (ascending poll).")
    limit: int = Field(default=50, description="Max messages (1-500).")


class SwarmParams(ToolParams):
    action: Literal["send", "ack", "inbox", "outbox", "status"] = Field(default="inbox", description="Swarm action.")
    type: str | None = Field(default=None, description="Swarm envelope type: msg, task, ack, status, alert, pos, telemetry, cmd, file.")
    to: str | None = Field(default=None, description="Destination node id/name or ^all.")
    payload: dict[str, Any] | None = Field(default=None, description="Structured data for the envelope.")
    ttl: int = Field(default=3, description="Hop TTL 0-15.")
    priority: Priority = Field(default="normal", description="Message priority.")
    about: str | None = Field(default=None, description="Envelope uid this ack refers to.")
    status: str | None = Field(default=None, description="Ack status (for action=ack) or status filter.")
    since: str | None = Field(default=None, description="Only envelopes at/after this time.")
    limit: int = Field(default=50, description="Max envelopes.")


def _error(exc: MeshError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _service(services: Services) -> MeshService:
    return MeshService(services)


def send(services: Services, args: SendParams) -> object:
    try:
        return _service(services).send(**args.model_dump())
    except MeshError as exc:
        return _error(exc)


def messages(services: Services, args: MessagesParams) -> object:
    try:
        rows = _service(services).messages(**args.model_dump())
    except MeshError as exc:
        return _error(exc)
    return {"count": len(rows), "messages": rows}


def nodes(services: Services) -> object:
    try:
        rows = _service(services).nodes()
    except MeshError as exc:
        return _error(exc)
    return {"count": len(rows), "nodes": rows}


def channels(services: Services) -> object:
    try:
        rows = _service(services).channels()
    except MeshError as exc:
        return _error(exc)
    return {"count": len(rows), "channels": rows}


def swarm(services: Services, args: SwarmParams) -> object:
    try:
        return _service(services).swarm(**args.model_dump())
    except MeshError as exc:
        return _error(exc)


def status(services: Services) -> object:
    try:
        return _service(services).status()
    except MeshError as exc:
        return _error(exc)
