"""Model-facing parameter models and tool handlers for the sentinel plugin."""
from __future__ import annotations

from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import SentinelError, SentinelStore

Severity = Literal["debug", "info", "notice", "warning", "critical"]


class EmitParams(ToolParams):
    source: str = Field(description="Who produced the event: camera-a, plate-reader, meshtastic, manual, webhook …")
    kind: str = Field(description="Event kind, e.g. 'plate.read', 'object.person', 'node.position', 'alert'.")
    summary: str = Field(description="One-line human readable description of the event.")
    severity: Severity = Field(default="info", description="debug, info, notice, warning or critical.")
    zone: str | None = Field(default=None, description="Zone id the event happened in (optional).")
    details: dict[str, Any] = Field(default_factory=dict, description="Structured fields (plate, node_id, lat, lon …).")
    at: str | None = Field(default=None, description="When the event happened: ISO-8601 or epoch seconds (default now).")
    dedupe_key: str | None = Field(default=None, description="Optional key; repeats inside the dedupe window collapse.")


class EventsParams(ToolParams):
    since: str | None = Field(default=None, description="Only events at or after this time (ISO-8601 or epoch).")
    until: str | None = Field(default=None, description="Only events at or before this time.")
    source: str | None = Field(default=None, description="Exact source filter; * wildcard allowed.")
    kind: str | None = Field(default=None, description="Kind filter; * wildcard allowed (e.g. 'plate.*').")
    zone: str | None = Field(default=None, description="Zone id filter.")
    severity: str | None = Field(default=None, description="Exact severity filter.")
    min_severity: str | None = Field(default=None, description="Minimum severity (debug…critical).")
    text: str | None = Field(default=None, description="Substring search over summary and details.")
    limit: int | None = Field(default=None, description="Max events (default 50, max 500).")
    order: Literal["newest", "oldest"] = Field(default="newest", description="Sort order by event time.")


class ZonesParams(ToolParams):
    action: Literal["list", "get", "add", "remove", "match"] = Field(default="list", description="Zone action.")
    id: str | None = Field(default=None, description="Zone id for get/remove.")
    name: str | None = Field(default=None, description="Zone display name when adding.")
    description: str | None = Field(default=None, description="Zone note when adding.")
    kind: Literal["circle", "polygon", "tag"] | None = Field(default=None, description="Zone shape kind when adding.")
    lat: float | None = Field(default=None, description="Latitude for a circle zone or a point lookup.")
    lon: float | None = Field(default=None, description="Longitude for a circle zone or a point lookup.")
    radius_m: float | None = Field(default=None, description="Circle radius in metres.")
    points: list[list[float]] | None = Field(default=None, description="Polygon points as [lat, lon] pairs (3+).")
    tags: str | None = Field(default=None, description="Space-separated tags when adding.")


class RulesParams(ToolParams):
    action: Literal["list", "get", "add", "remove", "enable", "disable"] = Field(default="list", description="Rule action.")
    id: str | None = Field(default=None, description="Rule id for get/remove/enable/disable.")
    name: str | None = Field(default=None, description="Rule display name when adding.")
    match: dict[str, Any] | None = Field(default=None, description="Match object: sources, kinds, zones, severities, min_severity, text_any, details.")
    actions: dict[str, Any] | None = Field(default=None, description="Actions: {incident: {...}} and/or {notify: [{channel, to, subject, body}]}.")
    cooldown_seconds: int = Field(default=0, description="Minimum seconds between firings (0-86400).")
    enabled: bool = Field(default=True, description="Whether the rule starts enabled.")


class IncidentsParams(ToolParams):
    action: Literal["list", "get", "open", "update", "resolve"] = Field(default="list", description="Incident action.")
    id: int | None = Field(default=None, description="Incident id for get/update/resolve.")
    status: str | None = Field(default=None, description="Status filter for list, or new status for update (open, acknowledged, resolved).")
    title: str | None = Field(default=None, description="Incident title when opening.")
    severity: str | None = Field(default=None, description="Severity when opening (debug…critical).")
    tags: str | None = Field(default=None, description="Tags when opening or updating.")
    note: str | None = Field(default=None, description="Timeline note to append.")
    limit: int = Field(default=50, description="Max incidents to list.")


class NotificationsParams(ToolParams):
    action: Literal["list", "ack"] = Field(default="list", description="Notification action.")
    id: int | None = Field(default=None, description="Notification id to ack (omit to ack every queued item).")
    channel: str | None = Field(default=None, description="Channel filter for list (inbox, meshtastic, reticulum …).")
    status: str | None = Field(default=None, description="Status filter for list (queued, acked, cancelled).")
    limit: int = Field(default=100, description="Max notifications.")


def _error(exc: SentinelError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> SentinelStore:
    return SentinelStore(services)


def emit(services: Services, args: EmitParams) -> object:
    try:
        return _store(services).emit(**args.model_dump())
    except SentinelError as exc:
        raise _error(exc) from exc


def events(services: Services, args: EventsParams) -> object:
    try:
        rows = _store(services).events(**args.model_dump())
    except SentinelError as exc:
        raise _error(exc) from exc
    return {"count": len(rows), "events": rows}


def zones(services: Services, args: ZonesParams) -> object:
    store = _store(services)
    try:
        if args.action == "list":
            rows = store.zone_list()
            return {"count": len(rows), "zones": rows}
        if args.action == "get":
            if not args.id:
                raise SentinelError("id is required", reason="bad_request")
            return store.zone_get(args.id)
        if args.action == "add":
            kind = args.kind or ("polygon" if args.points else "circle" if args.radius_m is not None else "tag")
            return store.zone_add(name=args.name or "", kind=kind, description=args.description or "",
                                  lat=args.lat, lon=args.lon, radius_m=args.radius_m,
                                  points=args.points, tags=args.tags or "")
        if args.action == "remove":
            if not args.id:
                raise SentinelError("id is required", reason="bad_request")
            return store.zone_remove(args.id)
        if args.lat is None or args.lon is None:
            raise SentinelError("lat and lon are required for match", reason="bad_request")
        hits = store.zones_at(args.lat, args.lon)
        return {"lat": args.lat, "lon": args.lon, "count": len(hits), "zones": hits}
    except SentinelError as exc:
        raise _error(exc) from exc


def rules(services: Services, args: RulesParams) -> object:
    store = _store(services)
    try:
        if args.action == "list":
            rows = store.rule_list()
            return {"count": len(rows), "rules": rows}
        if args.action == "get":
            if not args.id:
                raise SentinelError("id is required", reason="bad_request")
            return store.rule_get(args.id)
        if args.action == "add":
            return store.rule_add(name=args.name or "", match=args.match or {},
                                  actions=args.actions or {}, cooldown_seconds=args.cooldown_seconds,
                                  enabled=args.enabled)
        if not args.id:
            raise SentinelError("id is required", reason="bad_request")
        if args.action == "remove":
            return store.rule_remove(args.id)
        return store.rule_enable(args.id, args.action == "enable")
    except SentinelError as exc:
        raise _error(exc) from exc


def incidents(services: Services, args: IncidentsParams) -> object:
    store = _store(services)
    try:
        if args.action == "list":
            rows = store.incident_list(status=args.status, limit=args.limit)
            return {"count": len(rows), "incidents": rows}
        if args.action == "open":
            return store.incident_open(title=args.title or "", severity=args.severity or "warning",
                                       tags=args.tags or "", notes=args.note or "")
        if args.id is None:
            raise SentinelError("id is required", reason="bad_request")
        if args.action == "get":
            return store.incident_get(args.id)
        if args.action == "resolve":
            return store.incident_update(args.id, status="resolved", note=args.note, tags=args.tags)
        return store.incident_update(args.id, status=args.status, note=args.note, tags=args.tags)
    except SentinelError as exc:
        raise _error(exc) from exc


def notifications(services: Services, args: NotificationsParams) -> object:
    store = _store(services)
    try:
        if args.action == "list":
            rows = store.notification_list(status=args.status, channel=args.channel, limit=args.limit)
            return {"count": len(rows), "notifications": rows}
        return store.notification_ack(args.id)
    except SentinelError as exc:
        raise _error(exc) from exc


def status(services: Services) -> object:
    return _store(services).status()


def prune(services: Services) -> object:
    return _store(services).prune()
