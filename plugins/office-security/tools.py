"""Model-facing parameter models and handlers for the office-security plugin.

The SDK declarations (``@plugin.tool``) live in ``__init__.py``. Handlers raise
``OfficeError`` for expected failures; the tool wrappers translate that to ``ToolError``
with a stable ``reason`` code (and the CLI prints the message with status 1).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Literal

from hermes_sdk import ToolParams
from pydantic import Field

from . import access, config as site_config, db, doors, drivers, escalation, incidents, people, service
from .util import OfficeError, iso, parse_now

NowField = Field(
    default=None,
    description="Optional ISO-8601 date-time acting as 'now' (UTC when no offset is given). "
                "Omit for the real clock; pass it for reproducible audits or tests.",
)


def _need(value: Any, name: str, action: str) -> Any:
    if value is None or (isinstance(value, str) and not str(value).strip()):
        raise OfficeError(f"{name} is required for action '{action}'.", "invalid_input")
    return value


# ── parameter models ─────────────────────────────────────────────────────────


class ImportParams(ToolParams):
    path: str = Field(description="Path to a JSON or YAML site configuration file to import.")
    now: str | None = NowField


class SiteParams(ToolParams):
    now: str | None = NowField


class SwipeParams(ToolParams):
    badge: str = Field(description="Badge id (e.g. B-1001 or a visitor temp badge like VIS-0001).")
    door: str = Field(description="Door id from the site configuration.")
    direction: Literal["in", "out", "auto"] = Field(
        default="auto",
        description="Travel direction; 'auto' flips based on the last recorded direction at this door.",
    )
    now: str | None = NowField


class DoorEventParams(ToolParams):
    door: str = Field(description="Door id that reported the event.")
    event: Literal["forced", "held_open", "closed", "tamper", "sensor_offline", "sensor_online"] = Field(
        description="Door event: forced (opened without unlock), held_open, closed, tamper, sensor_offline, sensor_online."
    )
    seconds_open: int | None = Field(default=None, ge=0, description="For held_open: how long the door has been open.")
    note: str | None = Field(default=None, description="Optional free-text note stored with the event.")
    now: str | None = NowField


class DoorsParams(ToolParams):
    door: str | None = Field(default=None, description="Optional single door id; all doors when omitted.")
    schedule_check: bool = Field(
        default=False,
        description="Also evaluate each door's schedules at `now` and report/apply unlock or lock.",
    )
    apply: bool = Field(
        default=False,
        description="With schedule_check: actually send unlock/lock commands (otherwise report only).",
    )
    now: str | None = NowField


class PresenceParams(ToolParams):
    action: Literal["status", "badges", "badge_get", "badge_status", "badge_add"] = Field(
        default="status",
        description="status = who is on site; badges = roster; badge_get = one badge + door eligibility; "
                    "badge_status = change a badge status (lost/suspended/revoked/active); badge_add = enrol a new badge.",
    )
    badge: str | None = Field(default=None, description="Badge id for badge_get / badge_status.")
    status: str | None = Field(
        default=None,
        description="Status filter for badges (active/suspended/lost/revoked/expired), or the new "
                    "status for badge_status (active/suspended/lost/revoked).",
    )
    group: str | None = Field(default=None, description="Only badges in this group (badges action).")
    q: str | None = Field(default=None, description="Text filter on badge id, holder or role (badges action).")
    holder: str | None = Field(default=None, description="Holder name for badge_add.")
    role: str | None = Field(default=None, description="Role for badge_add (default employee).")
    clearance: int | None = Field(default=None, ge=0, description="Clearance level for badge_add.")
    expires: str | None = Field(default=None, description="Expiry date/datetime for badge_add (YYYY-MM-DD or ISO).")
    escort: str | None = Field(default=None, description="Assigned escort name for badge_add (visitor badges).")
    note: str | None = Field(default=None, description="Note stored with a status change.")
    now: str | None = NowField


class VisitorsParams(ToolParams):
    action: Literal["list", "add", "check_in", "check_out", "nda", "overdue", "get"] = Field(
        default="list", description="Visitor action to run."
    )
    visitor_id: str | None = Field(default=None, description="Visitor id (VIS-…); required for most actions.")
    name: str | None = Field(default=None, description="Visitor full name (add).")
    host: str | None = Field(default=None, description="Hosting employee (add).")
    escort: str | None = Field(default=None, description="Assigned escort (add).")
    company: str | None = Field(default=None, description="Visitor company (add).")
    purpose: str | None = Field(default=None, description="Purpose of visit (add).")
    nda: bool = Field(default=False, description="Record the NDA as signed at creation (add).")
    expires_at: str | None = Field(default=None, description="Expiry date/datetime; defaults to now + visitor_default_hours (add).")
    note: str | None = Field(default=None, description="Free-text note (add).")
    status: str | None = Field(default=None, description="Status filter for list (expected, on_site, checked_out, expired, overdue).")
    by: str | None = Field(default=None, description="Who recorded the NDA.")
    now: str | None = NowField


class MusterParams(ToolParams):
    action: Literal["start", "mark", "status", "close"] = Field(default="status", description="Muster action.")
    muster_id: str | None = Field(default=None, description="Muster id (MUS-…); defaults to the active muster.")
    person: str | None = Field(default=None, description="Badge id, visitor id or name to mark accounted (mark).")
    point: str | None = Field(default=None, description="Muster point id or name (start/mark).")
    by: str | None = Field(default=None, description="Who started/marked/closed the muster.")
    now: str | None = NowField


class ModeParams(ToolParams):
    action: Literal["get", "set", "closing_check"] = Field(
        default="get",
        description="get = current mode; set = change mode (applies door commands); closing_check = end-of-day checklist.",
    )
    mode: Literal["normal", "lockdown", "shelter", "secure", "after_hours"] | None = Field(
        default=None, description="Mode to set (required for action 'set')."
    )
    by: str | None = Field(default=None, description="Who set the mode.")
    note: str | None = Field(default=None, description="Reason / note for the mode change.")
    lights_off: bool | None = Field(
        default=None, description="For closing_check: true once lights have been visually verified off."
    )
    now: str | None = NowField


class PanicParams(ToolParams):
    kind: Literal["duress", "intrusion", "medical", "fire", "other"] = Field(
        default="duress", description="Panic reason; chooses which dial-plan service the plan points at."
    )
    location: str | None = Field(default=None, description="Where the emergency is (door, zone, room).")
    note: str | None = Field(default=None, description="What is happening, in plain words.")
    lockdown: bool = Field(default=False, description="Also switch the site to lockdown mode.")
    now: str | None = NowField


class DeviceCommandParams(ToolParams):
    door: str = Field(description="Door id to command.")
    command: Literal["lock", "unlock", "ping"] = Field(description="Device command: lock, unlock or ping (sensor check).")
    hold_seconds: int | None = Field(default=None, ge=1, le=3600, description="Unlock hold time; defaults to the door's unlock_seconds.")
    note: str | None = Field(default=None, description="Optional operator note.")
    now: str | None = NowField


class EventsParams(ToolParams):
    since: str | None = Field(default=None, description="Only events at or after this ISO-8601 time.")
    until: str | None = Field(default=None, description="Only events at or before this ISO-8601 time.")
    kind: str | None = Field(default=None, description="Only this event kind (e.g. access_denied, alarm_raised).")
    door: str | None = Field(default=None, description="Only events for this door id.")
    badge: str | None = Field(default=None, description="Only events for this badge id.")
    limit: int = Field(default=50, ge=1, le=500, description="Return at most the most recent N events (1-500).")


class EscalateParams(ToolParams):
    kind: str | None = Field(default=None, description="Incident kind (fire, medical, intrusion, duress, …).")
    incident_id: str | None = Field(default=None, description="Existing incident to build the plan from.")
    location: str | None = Field(default=None, description="Location for the script (defaults to the incident's).")
    note: str | None = Field(default=None, description="Extra detail for the script.")
    now: str | None = NowField


class ConfirmCallParams(ToolParams):
    token: str = Field(description="Single-use confirmation token returned by office_escalate_plan / office_panic.")
    confirmed_by: str = Field(description="Name of the human who confirmed the call.")
    note: str | None = Field(default=None, description="Optional note about the call (who dialled, when, outcome).")
    now: str | None = NowField


class IncidentParams(ToolParams):
    action: Literal["open", "update", "close", "get", "timeline", "evidence", "custody", "list"] = Field(
        default="get", description="Incident action."
    )
    incident_id: str | None = Field(default=None, description="Incident id (INC-…).")
    kind: str | None = Field(default=None, description="Incident kind (open): intrusion, theft, injury, fire, suspicious, door_forced, other.")
    title: str | None = Field(default=None, description="Short incident title (open).")
    severity: str | None = Field(default=None, description="low | medium | high | critical.")
    location: str | None = Field(default=None, description="Where it happened (open) or where evidence was collected (evidence).")
    description: str | None = Field(default=None, description="Incident description (open) or evidence description (evidence).")
    reported_by: str | None = Field(default=None, description="Who reported the incident (open).")
    status: str | None = Field(default=None, description="Status filter (list) or new status open|investigating|contained (update).")
    note: str | None = Field(default=None, description="Timeline note (update) or custody note (custody/evidence).")
    actor: str | None = Field(default=None, description="Who is making the change (update/custody).")
    resolution: str | None = Field(default=None, description="Resolution summary (close).")
    closed_by: str | None = Field(default=None, description="Who closed the incident (close).")
    evidence_id: str | None = Field(default=None, description="Evidence id (EV-…) for custody transfers.")
    path: str | None = Field(default=None, description="File path for evidence (hashed with SHA-256 into the custody record).")
    evidence_kind: str | None = Field(default=None, description="photo | document | log | physical | video | other.")
    collected_by: str | None = Field(default=None, description="Who collected the evidence.")
    custodian: str | None = Field(default=None, description="New custodian for a custody transfer.")
    limit: int = Field(default=50, ge=1, le=500, description="Max incidents returned by list.")
    now: str | None = NowField


class ReportParams(ToolParams):
    incident_id: str | None = Field(default=None, description="Build an incident report for this id; omit for an audit report.")
    since: str | None = Field(default=None, description="Audit period start (default: 24 hours before now).")
    until: str | None = Field(default=None, description="Audit period end (default: now).")
    now: str | None = NowField


# ── handlers ─────────────────────────────────────────────────────────────────


def handle_import(services: Any, args: ImportParams) -> dict[str, Any]:
    now = parse_now(args.now)
    with db.session(services.data_dir) as conn:
        return site_config.import_config(services, conn, args.path, now)


def handle_site(services: Any, args: SiteParams) -> dict[str, Any]:
    now = parse_now(args.now)
    with db.session(services.data_dir) as conn:
        return service.site_overview(conn, services, now)


def handle_swipe(services: Any, args: SwipeParams) -> dict[str, Any]:
    now = parse_now(args.now)
    with db.session(services.data_dir) as conn:
        return access.swipe(services, conn, badge_id=args.badge, door_id=args.door, direction=args.direction, now=now)


def handle_door_event(services: Any, args: DoorEventParams) -> dict[str, Any]:
    now = parse_now(args.now)
    with db.session(services.data_dir) as conn:
        return doors.apply_door_event(
            services, conn, door_id=args.door, event=args.event,
            seconds_open=args.seconds_open, note=args.note, now=now,
        )


def handle_doors(services: Any, args: DoorsParams) -> dict[str, Any]:
    now = parse_now(args.now)
    with db.session(services.data_dir) as conn:
        schedule_result: dict[str, Any] | None = None
        if args.schedule_check:
            schedule_result = doors.schedule_check(services, conn, apply=args.apply, now=now, door_id=args.door)
        listing = doors.list_doors(conn, now=now, door_id=args.door)
        result: dict[str, Any] = {"mode": listing["mode"], "count": listing["count"], "doors": listing["doors"]}
        if schedule_result is not None:
            result["schedule"] = schedule_result
        return result


def handle_presence(services: Any, args: PresenceParams) -> dict[str, Any]:
    now = parse_now(args.now)
    with db.session(services.data_dir) as conn:
        if args.action == "status":
            return people.presence_summary(conn)
        if args.action == "badges":
            return people.list_badges(conn, status=args.status, group=args.group, q=args.q, now=now)
        if args.action == "badge_get":
            badge = _need(args.badge, "badge", args.action)
            config = db.require_config(conn)
            return people.badge_get(conn, config, badge, now)
        if args.action == "badge_status":
            badge = _need(args.badge, "badge", args.action)
            status = _need(args.status, "status", args.action)
            return people.badge_set_status(conn, badge_id=badge, status=status, note=args.note, now=now)
        if args.action == "badge_add":
            holder = _need(args.holder, "holder", args.action)
            config = db.require_config(conn)
            return people.badge_add(
                conn, config, holder=holder, role=args.role or "employee",
                clearance=args.clearance, expires=args.expires, escort=args.escort, now=now,
            )
    raise OfficeError(f"Unknown presence action '{args.action}'.", "invalid_input")


def handle_visitors(services: Any, args: VisitorsParams) -> dict[str, Any]:
    now = parse_now(args.now)
    with db.session(services.data_dir) as conn:
        if args.action == "list":
            return people.visitor_list(conn, status=args.status, now=now)
        if args.action == "overdue":
            return people.visitor_overdue(conn, now=now)
        if args.action == "add":
            config = db.require_config(conn)
            name = _need(args.name, "name", args.action)
            return people.visitor_add(
                conn, config, name=name, host=args.host, escort=args.escort, company=args.company,
                purpose=args.purpose, nda=args.nda, expires_at=args.expires_at, note=args.note, now=now,
            )
        visitor_id = _need(args.visitor_id, "visitor_id", args.action)
        if args.action == "get":
            return people.visitor_get(conn, visitor_id, now)
        if args.action == "nda":
            return people.visitor_nda(conn, visitor_id=visitor_id, by=args.by, now=now)
        if args.action == "check_in":
            config = db.require_config(conn)
            return people.visitor_checkin(conn, config, visitor_id=visitor_id, now=now)
        if args.action == "check_out":
            return people.visitor_checkout(conn, visitor_id=visitor_id, now=now)
    raise OfficeError(f"Unknown visitors action '{args.action}'.", "invalid_input")


def handle_muster(services: Any, args: MusterParams) -> dict[str, Any]:
    now = parse_now(args.now)
    with db.session(services.data_dir) as conn:
        if args.action == "start":
            config = db.require_config(conn)
            return people.muster_start(conn, config, point=args.point, by=args.by, now=now)
        if args.action == "mark":
            person = _need(args.person, "person", args.action)
            return people.muster_mark(conn, person=person, muster_id=args.muster_id, point=args.point, by=args.by, now=now)
        if args.action == "close":
            return people.muster_close(conn, muster_id=args.muster_id, by=args.by, now=now)
        if args.action == "status":
            return people.muster_status(conn, muster_id=args.muster_id, now=now)
    raise OfficeError(f"Unknown muster action '{args.action}'.", "invalid_input")


def handle_mode(services: Any, args: ModeParams) -> dict[str, Any]:
    now = parse_now(args.now)
    with db.session(services.data_dir) as conn:
        if args.action == "get":
            return doors.mode_info(conn, now)
        if args.action == "set":
            mode = _need(args.mode, "mode", args.action)
            return doors.set_mode(services, conn, mode=mode, by=args.by, note=args.note, now=now)
        if args.action == "closing_check":
            return doors.closing_check(conn, lights_off=args.lights_off, now=now)
    raise OfficeError(f"Unknown mode action '{args.action}'.", "invalid_input")


def handle_panic(services: Any, args: PanicParams) -> dict[str, Any]:
    now = parse_now(args.now)
    with db.session(services.data_dir) as conn:
        return service.panic(
            services, conn, kind=args.kind, location=args.location, note=args.note,
            lockdown=args.lockdown, now=now,
        )


def handle_device_command(services: Any, args: DeviceCommandParams) -> dict[str, Any]:
    now = parse_now(args.now)
    with db.session(services.data_dir) as conn:
        config = db.require_config(conn)
        door = site_config.find_door(config, args.door)
        doors.ensure_states(conn, config, now)
        at = iso(now)
        result = drivers.command(
            services, door, args.command, now=now, config=config,
            hold_seconds=args.hold_seconds, note=args.note,
        )
        doors.record_command(conn, at, door, args.command, result)
        if not result.ok:
            db.add_event(conn, at, "device_command_failed", door_id=door["id"], actor="operator",
                         detail={"command": args.command, "driver": result.driver, "detail": result.detail})
            raise OfficeError(f"Device command failed: {result.detail}", "device_error", commit=True,
                              driver=result.driver, status=result.status)
        fields: dict[str, Any] = {}
        if args.command == "lock":
            fields = {"lock_state": "locked", "unlock_until": None, "held_since": None}
        elif args.command == "unlock":
            hold = int(args.hold_seconds or door["unlock_seconds"])
            fields = {"lock_state": "unlocked", "unlock_until": iso(now + timedelta(seconds=hold)), "held_since": None}
        elif args.command == "ping":
            fields = {"sensor_online": 1 if (result.sensor_online is not False) else 0}
        if fields:
            doors._save_state(conn, door["id"], at=at, **fields)
        db.add_event(conn, at, "device_command", door_id=door["id"], actor="operator",
                     detail={"command": args.command, "driver": result.driver, "status": result.status})
        state = doors.get_state(conn, door["id"], now)
        mode = db.get_mode(conn)["name"]
        return {
            "ok": True,
            "door": door["id"],
            "command": args.command,
            "driver": result.driver,
            "status": result.status,
            "detail": result.detail,
            "at": at,
            "door_state": doors._public(conn, config, door, state, mode, now),
        }


def handle_events(services: Any, args: EventsParams) -> dict[str, Any]:
    since = db.parse_event_time(args.since, field="since")
    until = db.parse_event_time(args.until, field="until")
    with db.session(services.data_dir) as conn:
        events = db.query_events(
            conn, since=since, until=until, kind=args.kind, door=args.door,
            badge=args.badge, limit=args.limit,
        )
    return {"count": len(events), "events": events, "since": since, "until": until}


def handle_escalate_plan(services: Any, args: EscalateParams) -> dict[str, Any]:
    now = parse_now(args.now)
    with db.session(services.data_dir) as conn:
        return escalation.build_plan(
            services, conn, kind=args.kind, incident_id=args.incident_id,
            location=args.location, note=args.note, now=now,
        )


def handle_confirm_call(services: Any, args: ConfirmCallParams) -> dict[str, Any]:
    now = parse_now(args.now)
    with db.session(services.data_dir) as conn:
        return escalation.confirm_call(
            services, conn, token=args.token, confirmed_by=args.confirmed_by, note=args.note, now=now
        )


def handle_incident(services: Any, args: IncidentParams) -> dict[str, Any]:
    now = parse_now(args.now)
    with db.session(services.data_dir) as conn:
        if args.action == "open":
            kind = _need(args.kind, "kind", args.action)
            return incidents.incident_open(
                conn, kind=kind, title=args.title, severity=args.severity or "medium",
                location=args.location, description=args.description,
                reported_by=args.reported_by, now=now,
            )
        if args.action == "list":
            return incidents.incident_list(conn, status=args.status, limit=args.limit)
        if args.action == "evidence":
            incident_id = _need(args.incident_id, "incident_id", args.action)
            description = _need(args.description, "description", args.action)
            return incidents.evidence_add(
                services, conn, incident_id=incident_id, description=description,
                kind=args.evidence_kind or "other", path=args.path, collected_by=args.collected_by,
                location=args.location, note=args.note, now=now,
            )
        if args.action == "custody":
            evidence_id = _need(args.evidence_id, "evidence_id", args.action)
            custodian = _need(args.custodian, "custodian", args.action)
            return incidents.evidence_custody(
                conn, evidence_id=evidence_id, custodian=custodian, by=args.actor, note=args.note, now=now
            )
        incident_id = _need(args.incident_id, "incident_id", args.action)
        if args.action == "get":
            return incidents.incident_get(conn, incident_id)
        if args.action == "timeline":
            return incidents.incident_timeline(conn, incident_id)
        if args.action == "update":
            return incidents.incident_update(
                conn, incident_id=incident_id, status=args.status, severity=args.severity,
                note=args.note, actor=args.actor, now=now,
            )
        if args.action == "close":
            return incidents.incident_close(
                conn, incident_id=incident_id, resolution=args.resolution,
                closed_by=args.closed_by or args.actor, now=now,
            )
    raise OfficeError(f"Unknown incident action '{args.action}'.", "invalid_input")


def handle_report(services: Any, args: ReportParams) -> dict[str, Any]:
    now = parse_now(args.now)
    with db.session(services.data_dir) as conn:
        return incidents.build_report(
            conn, incident_id=args.incident_id, since=args.since, until=args.until, now=now
        )