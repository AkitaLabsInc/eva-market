"""CLI handlers for ``eva officesec``: thin formatting wrappers over the tool handlers."""

from __future__ import annotations

from typing import Any

from hermes_sdk import CliContext, CliResult
from pydantic import ValidationError

from . import tools as T
from .util import OfficeError


def _call(ctx: CliContext, handler: Any, params_cls: Any, **values: Any) -> tuple[Any, CliResult | None]:
    try:
        return handler(ctx.services, params_cls(**values)), None
    except OfficeError as exc:
        return None, CliResult(str(exc), 1)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {"msg": str(exc)}
        return None, CliResult(f"invalid arguments: {first.get('msg')}", 1)


def _text(value: Any) -> str:
    return "" if value is None else str(value)


# ── formatters ───────────────────────────────────────────────────────────────


def fmt_site(overview: dict[str, Any]) -> str:
    if not overview.get("configured"):
        return overview.get("hint", "No site configuration imported yet.")
    site = overview["site"]
    dial = site.get("dial_plan") or {}
    lines = [
        f"{site['name']} — {site.get('address') or 'no address'} ({site['timezone']})",
        "Mode: " + overview["mode"]["name"]
        + (f" since {overview['mode']['since']}" if overview["mode"].get("since") else "")
        + (f" — {overview['mode']['note']}" if overview["mode"].get("note") else ""),
        f"Doors: {overview['doors']['total']} total, {len(overview['doors']['unlocked'])} unlocked, "
        f"{len(overview['doors']['alarmed'])} alarmed, {len(overview['doors']['sensors_offline'])} sensors offline",
        f"Badges: {overview['badges']['total']} — {overview['badges']['active']} active, "
        f"{overview['badges']['suspended']} suspended, {overview['badges']['lost']} lost, "
        f"{overview['badges']['revoked']} revoked, {overview['badges']['expired']} expired",
        "On site: " + str(overview["presence"]["total"]) + " ("
        + (", ".join(f"{key} {value}" for key, value in overview["presence"]["counts"].items() if value) or "nobody")
        + ")",
        f"Visitors: {overview['visitors']['on_site']} on site, {overview['visitors']['expected']} expected, "
        f"{overview['visitors']['overdue']} overdue",
        f"Open incidents: {overview['open_incidents']}; active alarms: {len(overview['active_alarms'])}",
        f"Keyholders: {len(overview['keyholders'])}; muster points: {len(overview['muster_points'])}; "
        f"device driver: {overview['device_driver']}; emergency number: {dial.get('emergency')}",
    ]
    if overview["doors"]["unlocked"]:
        lines.append("Unlocked: " + ", ".join(overview["doors"]["unlocked"]))
    if overview["doors"]["sensors_offline"]:
        lines.append("Sensors offline: " + ", ".join(overview["doors"]["sensors_offline"]))
    if overview["active_alarms"]:
        lines.append("Active alarms:")
        for alarm in overview["active_alarms"]:
            lines.append(f"  - [{alarm['severity']}] {alarm['message']} ({alarm['ts']})")
    return "\n".join(lines)


def fmt_swipe(result: dict[str, Any]) -> str:
    badge = result.get("badge")
    who = f"{badge['holder']} ({badge['id']})" if badge else "unknown badge"
    if result["allowed"]:
        unlock = result.get("unlock") or {}
        state = "issued" if unlock.get("issued") else f"failed ({unlock.get('driver')}: {unlock.get('detail')})"
        line = f"ALLOW {who} at {result['door']['name']} [{result['direction']}] — unlock {state}"
        if result.get("detail"):
            line += f" ({result['detail']})"
        return line
    return f"DENY {who} at {result['door']['name']} [{result['direction']}] — {result['reason']}: {result.get('detail', '')}"


def fmt_doors(result: dict[str, Any]) -> str:
    lines = [f"Mode: {result['mode']}"]
    for door in result["doors"]:
        alarm = f", {door['alarm_count']} alarm(s)" if door.get("alarm_count") else ""
        lines.append(
            f"- {door['id']} ({door['name']}): {door['lock_state']}, "
            f"sensor {'online' if door['sensor_online'] else 'OFFLINE'}, override {door['override']}{alarm}"
        )
    schedule = result.get("schedule")
    if schedule:
        lines.append(f"Schedule check at {schedule['at']}: applied={schedule['applied']}, changed={schedule['changed']}")
        for item in schedule["results"]:
            lines.append(
                f"  - {item['door']}: current {item['current']} -> {item['should_be']} ({item['action']}"
                + (f": {item.get('detail')}" if item.get("detail") else "") + ")"
            )
    return "\n".join(lines)


def fmt_presence(summary: dict[str, Any]) -> str:
    counts = ", ".join(f"{key} {value}" for key, value in summary["counts"].items() if value) or "nobody"
    lines = [f"On site: {summary['total']} ({counts})"]
    for group in ("employees", "contractors", "visitors", "others"):
        for person in summary[group]:
            lines.append(f"  - [{person['category']}] {person['name']} ({person['key']}) since {person['since']}")
    return "\n".join(lines)


def fmt_badges(data: dict[str, Any]) -> str:
    lines = [f"Badges: {data['count']}"]
    for badge in data["badges"]:
        expired = ", EXPIRED" if badge.get("expired") else ""
        lines.append(
            f"  - {badge['id']}: {badge['holder']} — {badge['role']}, groups {','.join(badge['groups']) or '-'}, "
            f"clearance {badge['clearance']}, status {badge['status']}{expired}, expires {badge['expires'] or 'never'}"
        )
    return "\n".join(lines)


def fmt_visitors(data: dict[str, Any]) -> str:
    lines = [f"Visitors: {data['count']} (overdue overall: {data.get('overdue', 0)})"]
    for item in data["visitors"]:
        flag = " OVERDUE" if item.get("overdue") else ""
        lines.append(
            f"  - {item['id']}: {item['name']} — {item['status']}{flag}, host {item['host'] or '-'}, "
            f"escort {item['escort'] or '-'}, NDA {'signed' if item['nda_signed'] else 'missing'}, "
            f"expires {item['expires_at']}, badge {item['badge'] or '-'}"
        )
    return "\n".join(lines)


def fmt_muster(summary: dict[str, Any]) -> str:
    status = "COMPLETE" if summary.get("complete") else f"INCOMPLETE ({summary.get('missing_total')} missing)"
    lines = [
        f"Muster {summary['id']} — {summary['status']} — started {summary['started_at']}"
        + (f" — point {summary['point']}" if summary.get("point") else ""),
        f"Expected {summary['expected_total']}; accounted {summary['accounted_total']} "
        f"({summary['accounted_expected']} from the roll, {len(summary.get('extras') or [])} extra); {status}",
    ]
    for category, bucket in (summary.get("by_category") or {}).items():
        missing = ", ".join(bucket["missing"]) if bucket["missing"] else "none"
        lines.append(f"  - {category}: {bucket['accounted']}/{bucket['expected']} accounted; missing: {missing}")
    if summary.get("missing"):
        lines.append("Missing: " + ", ".join(f"{m['name']} ({m['category']})" for m in summary["missing"]))
    return "\n".join(lines)


def fmt_events(data: dict[str, Any]) -> str:
    lines = [f"Events: {data['count']}"]
    for event in data["events"]:
        detail = event.get("detail") or {}
        summary = detail.get("reason") or detail.get("event") or detail.get("message") or detail.get("status") or ""
        lines.append(
            f"  #{event['seq']} {event['ts']} {event['kind']}"
            + (f" [{event['door_id']}]" if event.get("door_id") else "")
            + (f" {event['badge_id']}" if event.get("badge_id") else "")
            + (f" — {summary}" if summary else "")
        )
    return "\n".join(lines)


def fmt_plan(plan: dict[str, Any]) -> str:
    lines = [
        f"Escalation plan — {plan['kind']} -> {plan['service']} ({plan['number']})"
        + (f" — incident {plan['incident_id']}" if plan.get("incident_id") else ""),
        f"Script: {plan['script']}",
        "Call order:",
    ]
    for step in plan.get("steps") or []:
        target = step.get("target", "")
        number = f" {step['number']}" if step.get("number") else ""
        lines.append(f"  +{step['at_seconds']}s {step['action']}: {target}{number}")
    lines.append(f"Confirm token: {plan['confirm_token']} (expires {plan['confirm_token_expires_at']})")
    lines.append("A human must place the call; the plugin never dials. After confirming, run: "
                 f"eva officesec confirm-call {plan['confirm_token']} --confirmed-by NAME")
    return "\n".join(lines)


def fmt_closing(result: dict[str, Any]) -> str:
    lines = [f"Closing check at {result['at']} — mode {result['mode']} — {'PASS' if result['passed'] else 'FAIL'}"]
    for check in result["checks"]:
        lines.append(f"  [{'ok' if check['ok'] else 'FAIL'}] {check['label']}: {check['detail']}")
    return "\n".join(lines)


# ── commands ─────────────────────────────────────────────────────────────────


def root(ctx: CliContext, args: Any) -> CliResult:
    return CliResult(
        "Usage: eva officesec status | import PATH | swipe BADGE DOOR | doors | presence | badges | visitors | muster |\n"
        "              mode [MODE] | panic | escalate | confirm-call TOKEN --confirmed-by NAME | incident ... |\n"
        "              events | report | checklist\n"
        "Office security: access control, visitors, muster, incident reports and escalation.\n"
        "Import a JSON/YAML site config first (eva officesec import site.yaml).",
        0,
    )


def status(ctx: CliContext, args: Any) -> CliResult:
    data, err = _call(ctx, T.handle_site, T.SiteParams, now=args.get("now"))
    return err or CliResult(fmt_site(data), 0)


def import_cmd(ctx: CliContext, args: Any) -> CliResult:
    data, err = _call(ctx, T.handle_import, T.ImportParams, path=_text(args.get("path")), now=args.get("now"))
    if err:
        return err
    lines = [
        f"Imported {data['site']} ({data['doors']} doors, {data['badges']} badges, {data['schedules']} schedules, "
        f"{data['keyholders']} keyholders) — revision {data['revision']}",
        f"Dial plan: emergency {data['dial_plan']['emergency']}, police {data['dial_plan']['police']}, "
        f"fire {data['dial_plan']['fire']}, medical {data['dial_plan']['medical']}",
    ]
    return CliResult("\n".join(lines), 0)


def swipe_cmd(ctx: CliContext, args: Any) -> CliResult:
    data, err = _call(
        ctx, T.handle_swipe, T.SwipeParams, badge=_text(args.get("badge")), door=_text(args.get("door")),
        direction=args.get("direction") or "auto", now=args.get("now"),
    )
    return err or CliResult(fmt_swipe(data), 0)


def doors_cmd(ctx: CliContext, args: Any) -> CliResult:
    data, err = _call(
        ctx, T.handle_doors, T.DoorsParams, door=args.get("door"), schedule_check=bool(args.get("schedule_check")),
        apply=bool(args.get("apply")), now=args.get("now"),
    )
    return err or CliResult(fmt_doors(data), 0)


def presence_cmd(ctx: CliContext, args: Any) -> CliResult:
    data, err = _call(ctx, T.handle_presence, T.PresenceParams, action="status", now=args.get("now"))
    return err or CliResult(fmt_presence(data), 0)


def badges_cmd(ctx: CliContext, args: Any) -> CliResult:
    data, err = _call(
        ctx, T.handle_presence, T.PresenceParams, action="badges", status=args.get("status"),
        group=args.get("group"), q=args.get("q"), now=args.get("now"),
    )
    return err or CliResult(fmt_badges(data), 0)


def badge_status_cmd(ctx: CliContext, args: Any) -> CliResult:
    data, err = _call(
        ctx, T.handle_presence, T.PresenceParams, action="badge_status", badge=_text(args.get("badge")),
        status=args.get("status"), note=args.get("note") or "", now=args.get("now"),
    )
    if err:
        return err
    badge = data["badge"]
    return CliResult(
        f"{badge['id']} ({badge['holder']}): {data['previous']} -> {badge['status']}"
        + ("" if data["changed"] else " (unchanged)"),
        0,
    )


def badge_add_cmd(ctx: CliContext, args: Any) -> CliResult:
    data, err = _call(
        ctx, T.handle_presence, T.PresenceParams, action="badge_add", holder=_text(args.get("holder")),
        role=args.get("role") or "employee", clearance=args.get("clearance"), expires=args.get("expires"),
        escort=args.get("escort"), now=args.get("now"),
    )
    if err:
        return err
    return CliResult(f"Enrolled {data['id']}: {data['holder']} ({data['role']}, clearance {data['clearance']})", 0)


def visitors_cmd(ctx: CliContext, args: Any) -> CliResult:
    action = str(args.get("action") or "list").replace("-", "_")
    values: dict[str, Any] = {
        "action": action, "visitor_id": args.get("visitor"), "name": args.get("name"),
        "host": args.get("host"), "escort": args.get("escort"), "company": args.get("company"),
        "purpose": args.get("purpose"), "nda": bool(args.get("nda")), "expires_at": args.get("expires"),
        "status": args.get("status"), "by": args.get("by"), "note": args.get("note"), "now": args.get("now"),
    }
    data, err = _call(ctx, T.handle_visitors, T.VisitorsParams, **values)
    if err:
        return err
    if action == "list":
        return CliResult(fmt_visitors(data), 0)
    if action == "overdue":
        return CliResult(fmt_visitors(data), 0)
    if action == "add":
        return CliResult(f"Added {data['id']} for {data['name']} — expires {data['expires_at']}, "
                         f"NDA {'signed' if data['nda_signed'] else 'missing'}", 0)
    if action == "nda":
        return CliResult(f"NDA recorded for {data['id']} ({data['name']}) at {data['nda_at']}", 0)
    if action == "check_in":
        badge = data.get("badge") or {}
        warn = f" — warnings: {', '.join(data['warnings'])}" if data.get("warnings") else ""
        return CliResult(f"Checked in {data['visitor']['id']} ({data['visitor']['name']}); temp badge {badge.get('id')}{warn}", 0)
    if action == "check_out":
        return CliResult(f"Checked out {data['visitor']['id']} ({data['visitor']['name']}); badge revoked", 0)
    return CliResult(
        f"{data['id']}: {data['name']} — {data['status']}, NDA {'signed' if data['nda_signed'] else 'missing'}, "
        f"expires {data['expires_at']}, badge {data['badge'] or '-'}", 0
    )


def muster_cmd(ctx: CliContext, args: Any) -> CliResult:
    action = str(args.get("action") or "status")
    data, err = _call(
        ctx, T.handle_muster, T.MusterParams, action=action, person=args.get("person"),
        muster_id=args.get("muster"), point=args.get("point"), by=args.get("by"), now=args.get("now"),
    )
    if err:
        return err
    if action == "mark":
        person = data["person"]
        return CliResult(
            f"Marked {person['name']} ({person['category']})"
            + (" as already accounted" if data["already_marked"] else "")
            + (" [extra, not on the roll]" if data["extra"] and not data["already_marked"] else "")
            + f" — {data['missing_total']} still missing",
            0,
        )
    return CliResult(fmt_muster(data), 0)


def mode_cmd(ctx: CliContext, args: Any) -> CliResult:
    mode = args.get("mode")
    if mode:
        data, err = _call(
            ctx, T.handle_mode, T.ModeParams, action="set", mode=mode, by=args.get("by"),
            note=args.get("note"), now=args.get("now"),
        )
        if err:
            return err
        failures = [c for c in data["commands"] if not c["ok"]]
        line = f"Mode {data['previous']} -> {data['mode']} at {data['since']}; {len(data['commands'])} door command(s)"
        if failures:
            line += f", {len(failures)} FAILED"
        return CliResult(line, 0)
    data, err = _call(ctx, T.handle_mode, T.ModeParams, action="get", now=args.get("now"))
    if err:
        return err
    lines = [f"Mode: {data['mode']}" + (f" since {data['since']}" if data.get("since") else ""),
             f"  {data['description']}"]
    for door, override in data["overrides"].items():
        lines.append(f"  - {door}: {override}")
    lines.append("Available: " + ", ".join(data["available"]))
    return CliResult("\n".join(lines), 0)


def checklist_cmd(ctx: CliContext, args: Any) -> CliResult:
    lights_off = True if args.get("lights_off") else (False if args.get("lights_on") else None)
    data, err = _call(
        ctx, T.handle_mode, T.ModeParams, action="closing_check", lights_off=lights_off, now=args.get("now")
    )
    return err or CliResult(fmt_closing(data), 0)


def events_cmd(ctx: CliContext, args: Any) -> CliResult:
    data, err = _call(
        ctx, T.handle_events, T.EventsParams, since=args.get("since"), until=args.get("until"),
        kind=args.get("kind"), door=args.get("door"), badge=args.get("badge"),
        limit=int(args.get("limit") or 50),
    )
    return err or CliResult(fmt_events(data), 0)


def report_cmd(ctx: CliContext, args: Any) -> CliResult:
    data, err = _call(
        ctx, T.handle_report, T.ReportParams, incident_id=args.get("incident"), since=args.get("since"),
        until=args.get("until"), now=args.get("now"),
    )
    return err or CliResult(data["markdown"], 0)


def panic_cmd(ctx: CliContext, args: Any) -> CliResult:
    data, err = _call(
        ctx, T.handle_panic, T.PanicParams, kind=args.get("kind") or "duress", location=args.get("location"),
        note=args.get("note"), lockdown=bool(args.get("lockdown")), now=args.get("now"),
    )
    if err:
        return err
    lines = [f"PANIC ALARM: {data['panic']['message']}"]
    if data.get("lockdown"):
        lines.append(f"Site moved to {data['lockdown']['mode']} mode.")
    lines.append(fmt_plan(data["plan"]))
    return CliResult("\n".join(lines), 0)


def escalate_cmd(ctx: CliContext, args: Any) -> CliResult:
    data, err = _call(
        ctx, T.handle_escalate_plan, T.EscalateParams, kind=args.get("kind"), incident_id=args.get("incident"),
        location=args.get("location"), note=args.get("note"), now=args.get("now"),
    )
    return err or CliResult(fmt_plan(data), 0)


def confirm_call_cmd(ctx: CliContext, args: Any) -> CliResult:
    data, err = _call(
        ctx, T.handle_confirm_call, T.ConfirmCallParams, token=_text(args.get("token")),
        confirmed_by=_text(args.get("confirmed_by")), note=args.get("note"), now=args.get("now"),
    )
    if err:
        return err
    gateway = data.get("voice_gateway") or {}
    lines = [
        f"Human-confirmed dial logged for {data['service']} {data['number']} by {data['confirmed_by']} at {data['at']}",
        "The plugin did not place the call. "
        + ("Voice gateway requested: " + ("ok" if gateway.get("ok") else f"FAILED ({gateway.get('detail')})")
           if gateway.get("requested") else (gateway.get("detail") or "No voice gateway configured.")),
    ]
    return CliResult("\n".join(lines), 0)


def incident_cmd(ctx: CliContext, args: Any) -> CliResult:
    action = str(args.get("action") or "list")
    target = args.get("target")
    values: dict[str, Any] = {
        "action": action, "incident_id": target, "kind": args.get("kind"), "title": args.get("title"),
        "severity": args.get("severity"), "location": args.get("location"), "description": args.get("description"),
        "reported_by": args.get("reported_by"), "status": args.get("status"), "note": args.get("note"),
        "actor": args.get("actor"), "resolution": args.get("resolution"),
        "closed_by": args.get("closed_by"), "now": args.get("now"),
    }
    data, err = _call(ctx, T.handle_incident, T.IncidentParams, **values)
    if err:
        return err
    if action == "list":
        lines = [f"Incidents: {data['count']}"]
        for item in data["incidents"]:
            lines.append(
                f"  - {item['id']}: [{item['severity']}] {item['status']} — {item['title']} "
                f"({item['kind']}), opened {item['opened_at']}"
            )
        return CliResult("\n".join(lines), 0)
    if action == "timeline":
        lines = [f"{data['incident_id']} timeline ({data['count']}):"]
        for entry in data["timeline"]:
            lines.append(f"  - {entry['ts']} [{entry['kind']}] {entry['actor'] or '—'}: {entry['text']}")
        return CliResult("\n".join(lines), 0)
    if action in ("open", "update", "close", "get"):
        lines = [
            f"{data['id']}: {data['title']} — [{data['severity']}] {data['status']} ({data['kind']})",
            f"  opened {data['opened_at']} by {data['reported_by'] or 'unknown'}"
            + (f", closed {data['closed_at']} by {data['closed_by'] or 'unknown'}" if data.get("closed_at") else ""),
        ]
        if data.get("description"):
            lines.append(f"  {data['description']}")
        if data.get("resolution"):
            lines.append(f"  Resolution: {data['resolution']}")
        for entry in data.get("timeline") or []:
            lines.append(f"  - {entry['ts']} [{entry['kind']}] {entry['actor'] or '—'}: {entry['text']}")
        for item in data.get("evidence") or []:
            lines.append(f"  evidence {item['id']}: {item['description']} sha256={item['sha256'] or '-'}")
        return CliResult("\n".join(lines), 0)
    return CliResult(f"{data.get('id', '')}: {data.get('description', '')}", 0)


def evidence_add_cmd(ctx: CliContext, args: Any) -> CliResult:
    data, err = _call(
        ctx, T.handle_incident, T.IncidentParams, action="evidence", incident_id=_text(args.get("incident")),
        description=_text(args.get("description")), evidence_kind=args.get("kind") or "other",
        path=args.get("path"), collected_by=args.get("collected_by"), location=args.get("location"),
        note=args.get("note"), now=args.get("now"),
    )
    if err:
        return err
    return CliResult(
        f"Evidence {data['id']} added to {data['incident_id']}: {data['description']}"
        + (f" — sha256 {data['sha256']} ({data['size_bytes']} bytes)" if data.get("sha256") else ""),
        0,
    )


def custody_cmd(ctx: CliContext, args: Any) -> CliResult:
    data, err = _call(
        ctx, T.handle_incident, T.IncidentParams, action="custody", evidence_id=_text(args.get("evidence")),
        custodian=_text(args.get("custodian")), actor=args.get("by"), note=args.get("note"), now=args.get("now"),
    )
    if err:
        return err
    return CliResult(f"Evidence {data['id']}: custody now {len(data['custody'])} step(s), latest to {data['custody'][-1].get('to')}", 0)