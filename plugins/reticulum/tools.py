"""Model-facing parameter models and handlers for the reticulum plugin."""
from __future__ import annotations

from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import RnsError, RnsService

Priority = Literal["emergency", "high", "normal", "low"]


class SendParams(ToolParams):
    destination: str = Field(description="Destination hash (hex) or a known identity display name.")
    body: str = Field(description="Message body (max 4000 chars).")
    title: str = Field(default="", description="Optional title (max 200 chars).")
    kind: Literal["text", "alert", "status", "cmd", "swarm"] = Field(default="text", description="Message kind.")
    priority: Priority = Field(default="normal", description="emergency, high, normal or low.")


class MessagesParams(ToolParams):
    direction: Literal["in", "out"] | None = Field(default=None, description="Filter inbound or outbound.")
    kind: str | None = Field(default=None, description="Filter by kind.")
    status: str | None = Field(default=None, description="Filter by status.")
    since: str | None = Field(default=None, description="Only messages at/after this time.")
    since_id: int | None = Field(default=None, description="Only messages with id > this (ascending).")
    limit: int = Field(default=50, description="Max messages (1-500).")


class IdentitiesParams(ToolParams):
    action: Literal["list", "add", "remove"] = Field(default="list", description="Identity action.")
    identity: str | None = Field(default=None, description="Identity hash (hex) for add/remove.")
    name: str | None = Field(default=None, description="Display name for add.")
    trusted: bool = Field(default=False, description="Mark a new identity trusted.")


def _error(exc: RnsError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _service(services: Services) -> RnsService:
    return RnsService(services)


def send(services: Services, args: SendParams) -> object:
    try:
        return _service(services).send(**args.model_dump())
    except RnsError as exc:
        return _error(exc)


def messages(services: Services, args: MessagesParams) -> object:
    try:
        rows = _service(services).messages(**args.model_dump())
    except RnsError as exc:
        return _error(exc)
    return {"count": len(rows), "messages": rows}


def identities(services: Services, args: IdentitiesParams) -> object:
    try:
        return _service(services).identities(action=args.action, identity_hash=args.identity,
                                             display_name=args.name, trusted=args.trusted)
    except RnsError as exc:
        return _error(exc)


def announce(services: Services) -> object:
    try:
        return _service(services).announce()
    except RnsError as exc:
        return _error(exc)


def status(services: Services) -> object:
    try:
        return _service(services).status()
    except RnsError as exc:
        return _error(exc)
