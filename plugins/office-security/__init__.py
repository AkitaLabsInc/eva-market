"""Office Security for Eva — physical access control, visitors, muster, incidents and escalation.

A local, offline-first record and decision layer for a real office: import a site
configuration (doors, schedules, badges, keyholders, muster points, dial plan), evaluate
badge swipes with auditable denial reasons, run door alarms with cooldowns, manage
visitors and roll-calls, switch site modes, and produce incident reports with evidence
chain of custody. Escalation plans name who to call and give a script; a human always
places the call — this plugin never dials.

Tools (toolset ``officesec``):
- ``office_import``             import a JSON/YAML site configuration
- ``office_site``               site dashboard: mode, doors, badges, presence, alarms
- ``office_badge_swipe``        decide a swipe (allow/deny + reason) and unlock on allow
- ``office_door_event``         forced / held_open / closed / tamper → alarms via rules engine
- ``office_doors``              door lock states; optional scheduled unlock/lock sweep
- ``office_presence``           who is on site; badge roster, status changes, new badges
- ``office_visitors``           visitor lifecycle: add, NDA, check-in (temp badge), check-out, overdue
- ``office_muster``             roll-call start / mark / status / close
- ``office_mode``               get/set mode (normal, lockdown, shelter, secure, after_hours); closing checklist
- ``office_panic``              panic alarm: log, optional lockdown, escalation plan + confirm token
- ``office_device_command``     lock/unlock/ping through the simulated or webhook device driver
- ``office_events``             query the append-only event journal
- ``office_escalate_plan``      keyholder call tree, dial-plan number, script, confirm token
- ``office_confirm_authority_call``  record a human-confirmed dial; optional voice-gateway request
- ``office_incident``           incident open/update/close/get/timeline/list + evidence & custody
- ``office_report``             Markdown incident report or audit report

CLI: ``eva officesec status | import | swipe | doors | presence | badges | visitors |
muster | mode | checklist | events | report | panic | escalate | confirm-call | incident |
evidence-add | custody``.
"""

from __future__ import annotations

from typing import Any

from hermes_sdk import (
    CliArgument,
    CliContext,
    CliResult,
    Plugin,
    ToolCall,
    ToolError,
)

from . import cli as _cli
from . import tools as _tools
from .tools import (
    ConfirmCallParams,
    DeviceCommandParams,
    DoorEventParams,
    DoorsParams,
    EscalateParams,
    EventsParams,
    ImportParams,
    IncidentParams,
    ModeParams,
    MusterParams,
    PanicParams,
    PresenceParams,
    ReportParams,
    SiteParams,
    SwipeParams,
    VisitorsParams,
)
from .util import OfficeError

plugin = Plugin()
TOOLSET = "officesec"


def _tool_error(exc: OfficeError) -> ToolError:
    details: dict[str, Any] = {"reason": exc.reason}
    for key, value in exc.details.items():
        if key == "error":
            continue
        if value is None or isinstance(value, (str, int, float, bool)):
            details[key] = value
        elif isinstance(value, (list, tuple)):
            details[key] = ", ".join(str(item) for item in value[:5])[:200] or "none"
        else:
            details[key] = str(value)[:200]
    return ToolError(str(exc), details)


def _run(handler: Any, ctx: ToolCall, args: Any) -> object:
    try:
        return handler(ctx.services, args)
    except OfficeError as exc:
        return _tool_error(exc)


# ── tools ────────────────────────────────────────────────────────────────────


@plugin.tool(toolset=TOOLSET, emoji="📥", summary="Import a JSON/YAML office security site configuration")
def office_import(ctx: ToolCall, args: ImportParams) -> object:
    """Import (or re-import) the site configuration from a JSON or YAML file: site name, address,
    country and timezone, dial plan, doors with their access rules, schedules, badges and
    holders (role, groups, clearance, expiry, status), keyholders call tree, muster points,
    mode overrides and alarm rules. The path is checked with Eva's read policy first.

    Re-importing replaces config-sourced badges (runtime status changes such as lost/suspended
    are preserved) and keeps events, incidents, visitors, presence and mode. Returns a summary
    with counts, dial plan, revision and import time. Errors: read_denied (Eva policy refused
    the path), config_missing, invalid_config (message names the first problem), yaml_unavailable."""
    return _run(_tools.handle_import, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="🏢", summary="Office site dashboard: mode, doors, presence, alarms, incidents")
def office_site(ctx: ToolCall, args: SiteParams) -> object:
    """Show the configured site at a glance: site details and dial plan, active mode, door counts
    (unlocked / alarmed / sensors offline by name), badge counts by status and expiry, who is
    on site, visitor counts (on site, expected, overdue), open incidents, active alarms, keyholder
    and muster point lists, escalation timers, the configured device driver, config revision and
    the last closing check. Returns {configured: false, hint} before any config is imported."""
    return _run(_tools.handle_site, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="🪪", summary="Evaluate a badge swipe at a door and unlock on allow")
def office_badge_swipe(ctx: ToolCall, args: SwipeParams) -> object:
    """Decide a badge swipe at a door and log it. Denial reasons (in check order): unknown_badge,
    lost, suspended, revoked, expired, mode_restricted (door locked by the active mode and the
    badge is not in the mode's allow_groups), no_clearance (group not allowed or clearance below
    the door's minimum), not_in_schedule, escort_required, anti_passback_violation.

    `direction` is in, out or auto (auto reads the badge's last direction at that door and flips
    it, so a badge that is 'in' swipes 'out' next). On allow the swipe is written to presence,
    the anti-passback direction is updated, and the door driver is asked to unlock for the
    door's unlock_seconds. Returns {allowed, reason, detail, badge, door, direction, at, mode,
    override, event_seq, unlock: {issued, driver, status, detail}, door_state?}. Unknown door is a
    ToolError (unknown_door); an unknown badge is an ordinary deny with reason unknown_badge."""
    return _run(_tools.handle_swipe, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="🚨", summary="Report a door event (forced, held_open, closed, tamper) and raise alarms")
def office_door_event(ctx: ToolCall, args: DoorEventParams) -> object:
    """Record a door sensor event and run the alarm rules engine with per-door cooldowns.

    Event types: forced (opened without a valid unlock — if the door is legitimately unlocked
    this is a normal opening, no alarm), held_open (alarms when seconds_open is missing or at
    least the door's held_open_seconds), closed (clears the door's active alarms and marks it
    locked), tamper (alarms), sensor_offline / sensor_online (sensor state only).
    A repeated alarm inside the rule's cooldown_seconds is suppressed. Returns {door, event, at,
    alarm_raised, alarms, suppressed_rules, normal_opening, below_threshold, alarms_cleared,
    door_state}. Door events on an unknown door raise ToolError unknown_door."""
    return _run(_tools.handle_door_event, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="🚪", summary="Door lock states, and optional scheduled unlock/lock sweep")
def office_doors(ctx: ToolCall, args: DoorsParams) -> object:
    """List doors with their current lock state (locked, unlocked, held_open, alarmed), sensor
    state, active alarms, mode override, unlock_until and held_open_seconds. Pass `door` for one.

    With `schedule_check` true, each door's configured schedules are evaluated at `now` in the
    site/schedule timezone: outside a schedule the door should be locked, inside it unlocked;
    modes override that (lock/after_hours → locked, unlock → unlocked). `apply` true sends the
    unlock/lock command through the device driver and updates state; otherwise the sweep only
    reports would_unlock / would_lock. Doors with no schedule, or scheduled_unlock disabled, are
    skipped. Returns {mode, count, doors, schedule?: {at, applied, changed, results, counts}}."""
    return _run(_tools.handle_doors, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="👥", summary="Who is on site, and badge roster / status / enrolment")
def office_presence(ctx: ToolCall, args: PresenceParams) -> object:
    """People on site and the badge roster.

    action='status' (default): who is currently in, built from allowed badge in/out swipes and
    visitor check-ins — counts and lists for employees, contractors, visitors and others.
    action='badges': the badge roster with optional `status` (active/suspended/lost/revoked/
    expired), `group` and text `q` filters.
    action='badge_get' + `badge`: one badge plus static door eligibility (groups, clearance,
    escort/anti-passback flags, schedules) per door.
    action='badge_status' + `badge` + `status`: suspend, mark lost/revoked, or reactivate; logs
    badge_status_changed. action='badge_add' + `holder` (optional role, clearance, expires,
    escort): enrol a new runtime badge (R-0001…); returns the badge."""
    return _run(_tools.handle_presence, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="🛎️", summary="Visitor management: add, NDA, check-in, check-out, overdue")
def office_visitors(ctx: ToolCall, args: VisitorsParams) -> object:
    """Visitor lifecycle. action='add' (name, host, escort, company, purpose, nda, expires_at):
    creates an expected visitor (VIS-0001…) whose expiry defaults to now + visitor_default_hours.
    action='nda' + visitor_id records the signed NDA. action='check_in' + visitor_id requires
    the NDA (nda_missing), an unexpired pass (visitor_expired) and no prior check-in
    (already_checked_in): it issues a temporary visitor badge (badge id = visitor id, group
    'visitors', escort on file, expires with the visitor pass) and adds the visitor to presence.
    action='check_out' removes presence and revokes the temp badge. list (optional status;
    'overdue' accepted), overdue and get round it out. Every visitor dict carries an `overdue`
    flag. ToolError reasons: unknown_visitor, visitor_expired, nda_missing, already_checked_in,
    visitor_checked_out, not_checked_in."""
    return _run(_tools.handle_visitors, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="Muster roll-call: start, mark accounted, status, close")
def office_muster(ctx: ToolCall, args: MusterParams) -> object:
    """Roll-call. action='start' snapshots everyone currently on site (employees, contractors,
    visitors) as the expected list and opens a muster (MUS-0001…); an optional `point` must
    match a configured muster point id or name. action='mark' + `person` (badge id, visitor id
    or exact name; an unknown person is recorded as an extra) marks someone accounted, with
    optional `point` and `by`. action='status' compares expected vs accounted and returns the
    missing list by category; action='close' finalises it. Returns {id, status, started_at,
    closed_at, point, expected_total, accounted_total, accounted_expected, missing_total,
    complete, by_category: {category: {expected, accounted, missing}}, missing, accounted,
    extras, expected}. Errors: muster_active, no_active_muster, muster_closed, ambiguous_person,
    unknown_muster_point."""
    return _run(_tools.handle_muster, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="🔐", summary="Site modes (lockdown/shelter/secure/after_hours) and closing checklist")
def office_mode(ctx: ToolCall, args: ModeParams) -> object:
    """Site modes and end-of-day closing.

    action='get': current mode, since/by/note, per-door overrides and available modes.
    action='set' + `mode`: switch mode (normal, lockdown, shelter, secure, after_hours). Per-door
    overrides: lock and after_hours lock the door, unlock holds it unlocked, normal leaves it to
    the door rule; lockdown/secure allow only the mode's allow_groups through locked doors, and
    after_hours applies each door rule's after_hours_groups without a schedule check. Door
    commands are sent through the device driver and the change is logged with any failures.
    action='closing_check' (+ optional `lights_off` true/false): pass/fail checks — all doors
    locked, after-hours armed (mode after_hours/secure/lockdown), visitors out, sensors online,
    lights off (must be attested true). Returns {passed, at, mode, checks, failed}."""
    return _run(_tools.handle_mode, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="🆘", summary="Panic alarm: log, optional lockdown, return escalation plan")
def office_panic(ctx: ToolCall, args: PanicParams) -> object:
    """Raise a panic alarm: logs a critical panic event and alarm, optionally switches the site
    to lockdown (`lockdown` true), and returns an escalation plan with the dial-plan number for
    the kind (duress/intrusion → police, medical → medical, fire → fire), the keyholder call
    tree with timestamps, a dispatcher script, and a single-use confirmation token.

    This tool never dials. A human places the call; record it with
    office_confirm_authority_call(token, confirmed_by) — only then is a human-confirmed dial
    logged and, if a voice gateway webhook is configured, the call request POSTed to it.
    Returns {panic: {at, kind, location, note, alarm_id, severity, message}, lockdown: {...}|null,
    plan: {...}}."""
    return _run(_tools.handle_panic, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="🎛️", summary="Send a lock, unlock or ping command through the door driver")
def office_device_command(ctx: ToolCall, args: DeviceCommandParams) -> object:
    """Send a command to one door through the configured device driver: 'simulated' (default,
    always succeeds, updates local state) or 'webhook' (POSTs {door, controller, command, at,
    site, hold_seconds, note} to device_webhook_url with an optional bearer token from
    EVA_OFFICE_DEVICE_TOKEN). Commands: lock, unlock (hold_seconds defaults to the door's
    unlock_seconds) and ping (sensor check). The command is logged and door state updated on
    success. Returns {ok, door, command, driver, status, detail, at, door_state}. Failures come
    back as ToolError device_error; a webhook driver without a URL is device_not_configured."""
    return _run(_tools.handle_device_command, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="📜", summary="Query the append-only event journal")
def office_events(ctx: ToolCall, args: EventsParams) -> object:
    """Query the append-only event journal (newest `limit` events, returned oldest first) with
    optional filters: since/until (ISO time), kind (access_allowed, access_denied, door_event,
    alarm_raised, alarm_cleared, mode_changed, badge_status_changed, visitor_*, muster_*,
    incident_*, evidence_*, panic, authority_call_confirmed, closing_check, …), door and badge.
    Returns {count, events: [{seq, ts, kind, door_id, badge_id, actor, detail}], since, until}."""
    return _run(_tools.handle_events, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="☎️", summary="Escalation plan: keyholders, dial-plan number, script, confirm token")
def office_escalate_plan(ctx: ToolCall, args: EscalateParams) -> object:
    """Build an escalation plan for an incident (`incident_id`) or a `kind` (fire, medical,
    intrusion, duress, …). Returns the dial-plan service and number for the kind (country
    default 911/999/000/111/112 or the configured dial_plan), the ordered keyholder call tree
    with phone and alternate numbers, escalation timers and a timed step list, a dispatcher
    script built from the site address and incident details, and a single-use confirmation
    token (valid confirm_token_ttl_seconds, default 600s).

    Nothing is dialled. A human places the call and then calls office_confirm_authority_call
    with the token and confirmed_by; only that logs a human-confirmed dial and (when a voice
    gateway webhook is configured) POSTs the call request."""
    return _run(_tools.handle_escalate_plan, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="✅", summary="Record a human-confirmed authority call with the plan token")
def office_confirm_authority_call(ctx: ToolCall, args: ConfirmCallParams) -> object:
    """Confirm that a human has placed (or is placing) the emergency call from an escalation
    plan. Requires the single-use `token` from office_escalate_plan / office_panic and the name
    of the human who confirmed (`confirmed_by`). A valid token is consumed, a human-confirmed
    dial event is logged (number, service, incident, confirmed_by, note), and — only when
    voice_gateway_webhook_url is configured — a call request is POSTed to the voice gateway
    (optional bearer from EVA_OFFICE_VOICE_TOKEN). The plugin never dials a phone itself.
    Errors: invalid_token, token_used, token_expired. Returns {confirmed, token, confirmed_by,
    at, number, service, incident_id, dialed_by_human, plugin_dialed: false, logged,
    voice_gateway: {configured, requested, ok, status, detail}, note}."""
    return _run(_tools.handle_confirm_call, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="🗂️", summary="Incidents: open, update, close, timeline, evidence, chain of custody")
def office_incident(ctx: ToolCall, args: IncidentParams) -> object:
    """Incident records. action='open' (kind, optional title, severity low/medium/high/critical,
    location, description, reported_by) creates INC-0001… with an initial timeline entry.
    action='update' + incident_id adds a note and/or changes status (open/investigating/contained)
    or severity; action='close' + incident_id records the resolution and closed_by; action='get'
    returns the incident with its timeline and evidence; action='timeline' returns the timeline;
    action='list' filters by status.

    action='evidence' + incident_id + description (optional evidence_kind photo/document/log/
    physical/video/other, path, collected_by, location, note): if `path` is given it is checked
    with Eva's read policy, hashed with SHA-256 (size recorded) and the hash is stored with a
    first custody entry. action='custody' + evidence_id + custodian (optional actor, note)
    appends a custody transfer. Errors: unknown_incident, incident_closed, unknown_evidence,
    read_denied, evidence_missing, evidence_unreadable."""
    return _run(_tools.handle_incident, ctx, args)


@plugin.tool(toolset=TOOLSET, emoji="📄", summary="Markdown incident or audit report with chain of custody")
def office_report(ctx: ToolCall, args: ReportParams) -> object:
    """Build a Markdown report. With `incident_id`: a security incident report — metadata,
    summary, UTC timeline table, and an evidence section with SHA-256 digests and the full
    chain-of-custody table per item. Without `incident_id`: an audit report over `since` →
    `until` (default the last 24 hours) with access decisions, denials by reason, door events,
    alarms, mode changes, visitor activity, incidents opened, panics, confirmed authority
    calls, closing checks and the custody chain of evidence collected in the period.

    Returns {kind: 'incident'|'audit', markdown, generated_at, site, ...counts}."""
    return _run(_tools.handle_report, ctx, args)


# ── CLI: eva officesec … ─────────────────────────────────────────────────────

_NOW = CliArgument("--now", help="ISO-8601 time override (UTC when no offset)", hidden=True)


@plugin.cli_command("officesec", "Office security: access control, visitors, muster, incidents, escalation")
def officesec_cli(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command("officesec status", "Site dashboard: mode, doors, badges, presence, alarms, incidents",
                    arguments=(_NOW,))
def officesec_status_cli(ctx: CliContext, args) -> CliResult:
    return _cli.status(ctx, args)


@plugin.cli_command("officesec import", "Import a JSON or YAML site configuration",
                    arguments=(CliArgument("path", help="Config file path"), _NOW))
def officesec_import_cli(ctx: CliContext, args) -> CliResult:
    return _cli.import_cmd(ctx, args)


@plugin.cli_command(
    "officesec swipe", "Evaluate a badge swipe at a door",
    arguments=(
        CliArgument("badge", help="Badge id"),
        CliArgument("door", help="Door id"),
        CliArgument("--direction", choices=("in", "out", "auto"), help="Direction (default auto)"),
        _NOW,
    ),
)
def officesec_swipe_cli(ctx: CliContext, args) -> CliResult:
    return _cli.swipe_cmd(ctx, args)


@plugin.cli_command(
    "officesec doors", "List doors and lock state; optional scheduled unlock/lock sweep",
    arguments=(
        CliArgument("--door", help="One door id"),
        CliArgument("--schedule-check", flag=True, help="Evaluate schedules and report unlock/lock"),
        CliArgument("--apply", flag=True, help="With --schedule-check: send the door commands"),
        _NOW,
    ),
)
def officesec_doors_cli(ctx: CliContext, args) -> CliResult:
    return _cli.doors_cmd(ctx, args)


@plugin.cli_command("officesec presence", "Who is on site from badge and visitor records", arguments=(_NOW,))
def officesec_presence_cli(ctx: CliContext, args) -> CliResult:
    return _cli.presence_cmd(ctx, args)


@plugin.cli_command(
    "officesec badges", "Badge roster and status",
    arguments=(
        CliArgument("--status", help="active/suspended/lost/revoked/expired"),
        CliArgument("--group", help="Group filter"),
        CliArgument("--q", help="Text filter on id, holder or role"),
        _NOW,
    ),
)
def officesec_badges_cli(ctx: CliContext, args) -> CliResult:
    return _cli.badges_cmd(ctx, args)


@plugin.cli_command(
    "officesec badge-status", "Change a badge status (lost, suspended, revoked, active)",
    arguments=(
        CliArgument("badge", help="Badge id"),
        CliArgument("status", choices=("active", "suspended", "lost", "revoked"), help="New status"),
        CliArgument("--note", help="Note for the change"),
        _NOW,
    ),
)
def officesec_badge_status_cli(ctx: CliContext, args) -> CliResult:
    return _cli.badge_status_cmd(ctx, args)


@plugin.cli_command(
    "officesec badge-add", "Enrol a new runtime badge",
    arguments=(
        CliArgument("holder", help="Holder name"),
        CliArgument("--role", help="Role (default employee)"),
        CliArgument("--clearance", kind=int, help="Clearance level"),
        CliArgument("--expires", help="Expiry YYYY-MM-DD or ISO date-time"),
        CliArgument("--escort", help="Assigned escort"),
        _NOW,
    ),
)
def officesec_badge_add_cli(ctx: CliContext, args) -> CliResult:
    return _cli.badge_add_cmd(ctx, args)


@plugin.cli_command(
    "officesec visitors", "Visitors: list, add, check-in, check-out, nda, overdue, get",
    arguments=(
        CliArgument("action", choices=("list", "add", "check-in", "check-out", "nda", "overdue", "get"),
                    default="list", optional=True, help="Action (default list)"),
        CliArgument("visitor", optional=True, help="Visitor id (VIS-…)"),
        CliArgument("--name", help="Visitor name (add)"),
        CliArgument("--host", help="Host (add)"),
        CliArgument("--escort", help="Escort (add)"),
        CliArgument("--company", help="Company (add)"),
        CliArgument("--purpose", help="Purpose (add)"),
        CliArgument("--expires", help="Expiry YYYY-MM-DD or ISO date-time (add)"),
        CliArgument("--nda", flag=True, help="Record the NDA as signed at creation (add)"),
        CliArgument("--status", help="Status filter for list"),
        CliArgument("--by", help="Who recorded the NDA"),
        CliArgument("--note", help="Note"),
        _NOW,
    ),
)
def officesec_visitors_cli(ctx: CliContext, args) -> CliResult:
    return _cli.visitors_cmd(ctx, args)


@plugin.cli_command(
    "officesec muster", "Muster roll-call: start, mark, status, close",
    arguments=(
        CliArgument("action", choices=("start", "mark", "status", "close"), default="status",
                    optional=True, help="Action (default status)"),
        CliArgument("person", optional=True, help="Badge id, visitor id or name to mark"),
        CliArgument("--muster", help="Muster id (default: active)"),
        CliArgument("--point", help="Muster point id or name"),
        CliArgument("--by", help="Who started/marked/closed"),
        _NOW,
    ),
)
def officesec_muster_cli(ctx: CliContext, args) -> CliResult:
    return _cli.muster_cmd(ctx, args)


@plugin.cli_command(
    "officesec mode", "Show or set the site mode",
    arguments=(
        CliArgument("mode", choices=("normal", "lockdown", "shelter", "secure", "after_hours"),
                    optional=True, help="Mode to set; omit to show the current one"),
        CliArgument("--by", help="Who set the mode"),
        CliArgument("--note", help="Reason for the change"),
        _NOW,
    ),
)
def officesec_mode_cli(ctx: CliContext, args) -> CliResult:
    return _cli.mode_cmd(ctx, args)


@plugin.cli_command(
    "officesec checklist", "End-of-day closing checklist (doors, mode, visitors, sensors, lights)",
    arguments=(
        CliArgument("--lights-off", flag=True, help="Attest that the lights are off"),
        CliArgument("--lights-on", flag=True, help="Attest that the lights are still on"),
        _NOW,
    ),
)
def officesec_checklist_cli(ctx: CliContext, args) -> CliResult:
    return _cli.checklist_cmd(ctx, args)


@plugin.cli_command(
    "officesec events", "Query the append-only event journal",
    arguments=(
        CliArgument("--since", help="ISO time lower bound"),
        CliArgument("--until", help="ISO time upper bound"),
        CliArgument("--kind", help="Event kind filter"),
        CliArgument("--door", help="Door id filter"),
        CliArgument("--badge", help="Badge id filter"),
        CliArgument("--limit", kind=int, help="Max events (default 50)"),
    ),
)
def officesec_events_cli(ctx: CliContext, args) -> CliResult:
    return _cli.events_cmd(ctx, args)


@plugin.cli_command(
    "officesec report", "Markdown incident report (with --incident) or audit report",
    arguments=(
        CliArgument("--incident", help="Incident id (INC-…); omit for an audit report"),
        CliArgument("--since", help="Audit period start"),
        CliArgument("--until", help="Audit period end"),
        _NOW,
    ),
)
def officesec_report_cli(ctx: CliContext, args) -> CliResult:
    return _cli.report_cmd(ctx, args)


@plugin.cli_command(
    "officesec panic", "Raise a panic alarm and print the escalation plan (never dials)",
    arguments=(
        CliArgument("--kind", choices=("duress", "intrusion", "medical", "fire", "other"), help="Panic kind"),
        CliArgument("--location", help="Where the emergency is"),
        CliArgument("--note", help="What is happening"),
        CliArgument("--lockdown", flag=True, help="Also switch the site to lockdown"),
        _NOW,
    ),
)
def officesec_panic_cli(ctx: CliContext, args) -> CliResult:
    return _cli.panic_cmd(ctx, args)


@plugin.cli_command(
    "officesec escalate", "Build an escalation plan (call tree, dial number, script, confirm token)",
    arguments=(
        CliArgument("--kind", help="Incident kind (fire, medical, intrusion, ...)"),
        CliArgument("--incident", help="Existing incident id"),
        CliArgument("--location", help="Location for the script"),
        CliArgument("--note", help="Extra detail for the script"),
        _NOW,
    ),
)
def officesec_escalate_cli(ctx: CliContext, args) -> CliResult:
    return _cli.escalate_cmd(ctx, args)


@plugin.cli_command(
    "officesec confirm-call", "Record a human-confirmed authority call using a plan token",
    arguments=(
        CliArgument("token", help="Confirmation token from escalate/panic"),
        CliArgument("--confirmed-by", help="Name of the human who confirmed the call"),
        CliArgument("--note", help="Call outcome note"),
        _NOW,
    ),
)
def officesec_confirm_call_cli(ctx: CliContext, args) -> CliResult:
    return _cli.confirm_call_cmd(ctx, args)


@plugin.cli_command(
    "officesec incident", "Incidents: list, open, get, timeline, update, close",
    arguments=(
        CliArgument("action", choices=("list", "open", "get", "timeline", "update", "close"),
                    default="list", optional=True, help="Action (default list)"),
        CliArgument("target", optional=True, help="Incident id (INC-…)"),
        CliArgument("--kind", help="Incident kind (open)"),
        CliArgument("--title", help="Title (open)"),
        CliArgument("--severity", help="low | medium | high | critical"),
        CliArgument("--location", help="Location (open)"),
        CliArgument("--description", help="Description (open)"),
        CliArgument("--reported-by", help="Who reported it (open)"),
        CliArgument("--status", help="New status (update): open|investigating|contained"),
        CliArgument("--note", help="Timeline note (update)"),
        CliArgument("--actor", help="Who is making the change"),
        CliArgument("--resolution", help="Resolution (close)"),
        CliArgument("--closed-by", help="Who closed it (close)"),
        _NOW,
    ),
)
def officesec_incident_cli(ctx: CliContext, args) -> CliResult:
    return _cli.incident_cmd(ctx, args)


@plugin.cli_command(
    "officesec evidence-add", "Add evidence to an incident and hash the file (SHA-256)",
    arguments=(
        CliArgument("incident", help="Incident id (INC-…)"),
        CliArgument("description", help="Evidence description"),
        CliArgument("--kind", help="photo | document | log | physical | video | other"),
        CliArgument("--path", help="File path to hash into the evidence record"),
        CliArgument("--collected-by", help="Who collected it"),
        CliArgument("--location", help="Where it was collected"),
        CliArgument("--note", help="Note"),
        _NOW,
    ),
)
def officesec_evidence_add_cli(ctx: CliContext, args) -> CliResult:
    return _cli.evidence_add_cmd(ctx, args)


@plugin.cli_command(
    "officesec custody", "Record an evidence custody transfer",
    arguments=(
        CliArgument("evidence", help="Evidence id (EV-…)"),
        CliArgument("custodian", help="New custodian"),
        CliArgument("--by", help="Who handed it over"),
        CliArgument("--note", help="Note"),
        _NOW,
    ),
)
def officesec_custody_cli(ctx: CliContext, args) -> CliResult:
    return _cli.custody_cmd(ctx, args)


__all__ = [
    "ConfirmCallParams",
    "DeviceCommandParams",
    "DoorEventParams",
    "DoorsParams",
    "EscalateParams",
    "EventsParams",
    "ImportParams",
    "IncidentParams",
    "ModeParams",
    "MusterParams",
    "PanicParams",
    "PresenceParams",
    "ReportParams",
    "SiteParams",
    "SwipeParams",
    "TOOLSET",
    "VisitorsParams",
    "office_badge_swipe",
    "office_confirm_authority_call",
    "office_device_command",
    "office_door_event",
    "office_doors",
    "office_escalate_plan",
    "office_events",
    "office_import",
    "office_incident",
    "office_mode",
    "office_muster",
    "office_panic",
    "office_presence",
    "office_report",
    "office_site",
    "office_visitors",
    "plugin",
]