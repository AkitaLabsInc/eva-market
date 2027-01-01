"""Home Security for Eva — professional home alarm and safety control plane.

Tools (toolset ``homesec``):

- ``home_import``                  import a JSON/YAML site config after a policy-checked read
- ``home_status``                  alarm state, site detail, counts, open sensors, active incident
- ``home_sensors``                 action list|ingest — sensor states and sensor reports
- ``home_arm`` / ``home_disarm``   away/home/night/vacation arming, code + duress handling
- ``home_panic``                   immediate panic/life-safety alarm (never dials)
- ``home_evaluate``                explicit-clock tick: exit/entry delays, escalation, siren pulse
- ``home_events``                  query the append-only SQLite event log
- ``home_rules``                   list/add/enable/disable/remove response rules
- ``home_device_command``          simulated or webhook siren/light/lock/camera commands
- ``home_escalate_plan``           call tree, country emergency number, read-aloud script, token
- ``home_confirm_authority_call``  explicit human-confirmed dial event; optional voice gateway POST
- ``home_incident``                incident open/update/acknowledge/close/list/get with timeline
- ``home_report``                  Markdown incident or site report from the append-only log
- ``home_users``                   list/add/set_code/remove/unlock hashed user codes
- ``home_schedule_check``          apply due timezone-aware auto arm/disarm schedules

CLI: ``eva homesec status|arm|disarm|sensors|events|evaluate|report|...``.

State lives in one SQLite database under ``services.data_dir``; codes are PBKDF2-HMAC-SHA256
hashes. Network access is limited to configured device/notifier/voice-gateway webhooks via
``services.http.request``. The plugin never dials emergency services itself and has no telemetry.
"""

from __future__ import annotations

from typing import Literal

from hermes_sdk import Plugin, ToolCall, ToolError, ToolParams
from pydantic import Field

from . import ops
from .cli import register as _register_cli
from .constants import TOOLSET
from .errors import HomeSecurityError

plugin = Plugin()
_register_cli(plugin)


def _err(exc: HomeSecurityError) -> ToolError:
    return exc.to_tool_error()


# ── tool parameter models ────────────────────────────────────────────────────


class ImportArgs(ToolParams):
    path: str = Field(min_length=1, description="Path to a JSON or YAML site config file; read only after services.policy.check_read allows it.")
    force: bool = Field(default=False, description="Replace configuration even while armed, pending or in alarm; active incidents are closed.")
    now: str | int | None = Field(default=None, description="Optional clock: ISO-8601 UTC or epoch seconds.")


class StatusArgs(ToolParams):
    detail: Literal["summary", "site", "full"] = Field(default="summary", description="summary; site adds zones/devices/contacts/schedules metadata; full adds every sensor.")
    now: str | int | None = Field(default=None, description="Optional clock: ISO-8601 UTC or epoch seconds.")


class SensorsArgs(ToolParams):
    action: Literal["list", "ingest"] = Field(default="list", description="list (default) or ingest one sensor report.")
    zone: str | None = Field(default=None, description="list: filter by zone id.")
    active_only: bool = Field(default=False, description="list: only sensors that are open/tripped.")
    life_safety: bool | None = Field(default=None, description="list: filter by life-safety flag.")
    sensor_id: str | None = Field(default=None, description="ingest: sensor id. list: optional exact sensor id filter.")
    status: Literal["open", "closed", "tripped", "clear"] | None = Field(default=None, description="ingest: new contact/motion state.")
    online: bool | None = Field(default=None, description="ingest: online/offline flag. list: online filter.")
    tamper: bool | None = Field(default=None, description="ingest: tamper flag (true detected, false cleared).")
    battery: int | None = Field(default=None, ge=0, le=100, description="ingest: battery percent 0-100.")
    note: str | None = Field(default=None, description="ingest: optional note stored with the sensor event.")
    now: str | int | None = Field(default=None, description="Optional clock: ISO-8601 UTC or epoch seconds.")


class ArmArgs(ToolParams):
    mode: Literal["away", "home", "night", "vacation"] = Field(description="Target arming mode.")
    code: str | None = Field(default=None, description="Optional keypad code; owner/member only (guest refused).")
    now: str | int | None = Field(default=None, description="Optional clock: ISO-8601 UTC or epoch seconds.")


class DisarmArgs(ToolParams):
    code: str = Field(min_length=1, description="User code. A duress code disarms silently and opens a duress incident; guest codes are refused.")
    now: str | int | None = Field(default=None, description="Optional clock: ISO-8601 UTC or epoch seconds.")


class PanicArgs(ToolParams):
    code: str | None = Field(default=None, description="Optional user code; if supplied it is verified and logged by user id (never by code).")
    zone: str | None = Field(default=None, description="Optional zone id for the panic context.")
    sensor: str | None = Field(default=None, description="Optional sensor id referenced by the panic.")
    note: str | None = Field(default=None, description="Optional operator note stored with the incident.")
    now: str | int | None = Field(default=None, description="Optional clock: ISO-8601 UTC or epoch seconds.")


class EvaluateArgs(ToolParams):
    now: str | int | None = Field(default=None, description="Clock at which to evaluate deadlines (ISO-8601 UTC or epoch).")


class EventsArgs(ToolParams):
    since: str | int | None = Field(default=None, description="Start of window: ISO date/datetime or epoch; date-only starts at 00:00:00 UTC.")
    until: str | int | None = Field(default=None, description="End of window: ISO date/datetime or epoch; date-only ends at 23:59:59 UTC.")
    kinds: list[str] | None = Field(default=None, description="Event kind filter(s), e.g. ['alarm','escalating'].")
    zone: str | None = Field(default=None, description="Zone id filter.")
    sensor: str | None = Field(default=None, description="Sensor id filter.")
    incident_id: str | None = Field(default=None, description="Incident id filter.")
    severity: Literal["debug", "info", "warning", "error", "critical"] | None = Field(default=None, description="Severity filter.")
    limit: int = Field(default=100, ge=1, le=1000, description="Maximum events returned (1-1000).")
    order: Literal["asc", "desc"] = Field(default="desc", description="Newest-first (desc) or oldest-first (asc).")
    now: str | int | None = Field(default=None, description="Optional clock for auto-evaluation before querying.")


class RuleActionArgs(ToolParams):
    type: Literal["notify", "siren", "lights", "escalate"] = Field(description="Action type.")
    target: str | None = Field(default=None, description="notify: all|notifiers|contacts|owner or a configured notifier id.")
    notifier: str | None = Field(default=None, description="notify: configured notifier id.")
    url: str | None = Field(default=None, description="notify: ad-hoc http(s) JSON webhook URL.")
    title: str | None = Field(default=None, description="notify: alert title template.")
    message: str | None = Field(default=None, description="notify: message template; supports {site_name}, {event}, {zone}, {sensor}, {severity}.")
    priority: str | None = Field(default=None, description="notify: min|low|default|high|urgent.")
    device: str | None = Field(default=None, description="siren/lights: one device id; omitted means all devices of that kind.")
    devices: list[str] | None = Field(default=None, description="siren/lights: device ids.")
    pattern: Literal["on", "off", "pulse"] | None = Field(default=None, description="siren: on, off or pulse (default pulse).")
    duration_seconds: int | None = Field(default=None, ge=1, le=600, description="siren pulse duration in seconds.")
    state: Literal["on", "off"] | None = Field(default=None, description="lights: on or off.")
    brightness: int | None = Field(default=None, ge=0, le=100, description="lights: brightness 0-100.")


class RulesArgs(ToolParams):
    action: Literal["list", "add", "enable", "disable", "remove"] = Field(default="list", description="What to do with rules.")
    rule_id: str | None = Field(default=None, description="Rule id for add/enable/disable/remove.")
    name: str | None = Field(default=None, description="add: display name.")
    trigger_kind: str | None = Field(default=None, description="add: alarm, panic, sensor_open, sensor_tripped, sensor_closed, sensor_clear, sensor_tamper, sensor_offline, battery_low, duress_disarm, escalating, entry_delay_started, armed, disarm, device_command or arm_failed.")
    zone: str | None = Field(default=None, description="add: optional zone id filter on the trigger.")
    sensor: str | None = Field(default=None, description="add: optional sensor id filter on the trigger.")
    life_safety: bool | None = Field(default=None, description="add: optional life-safety filter (alarm triggers).")
    alarm_type: str | None = Field(default=None, description="add: optional alarm type filter: intrusion, life_safety, panic, duress.")
    actions: list[RuleActionArgs] | None = Field(default=None, description="add: ordered rule actions (notify, siren, lights, escalate).")
    cooldown_seconds: int | None = Field(default=None, ge=0, le=86400, description="add: per-rule cooldown seconds (default 60).")
    priority: int | None = Field(default=None, ge=0, le=1000, description="add: lower numbers run first (default 100).")
    enabled: bool | None = Field(default=True, description="add: whether the rule starts enabled.")
    now: str | int | None = Field(default=None, description="Optional clock: ISO-8601 UTC or epoch seconds.")


class DeviceCommandArgs(ToolParams):
    device_id: str = Field(min_length=1, description="Configured device id.")
    command: Literal["siren_on", "siren_off", "siren_pulse", "light_on", "light_off", "lock_unlock", "lock_lock", "snapshot", "on", "off"] = Field(description="Command; must match the device kind (siren/light/lock/camera/switch).")
    brightness: int | None = Field(default=None, ge=0, le=100, description="light_on brightness 0-100.")
    duration_seconds: int | None = Field(default=None, ge=1, le=600, description="siren_pulse duration (default from site settings).")
    now: str | int | None = Field(default=None, description="Optional clock: ISO-8601 UTC or epoch seconds.")


class EscalatePlanArgs(ToolParams):
    incident_id: str | None = Field(default=None, description="Incident id; omitted uses the active incident.")
    now: str | int | None = Field(default=None, description="Optional clock: ISO-8601 UTC or epoch seconds.")


class ConfirmCallArgs(ToolParams):
    confirm_token: str = Field(description="Explicit token returned by home_escalate_plan. Never use a boolean here; the token proves the plan was retrieved for this incident.")
    incident_id: str | None = Field(default=None, description="Incident id; omitted uses the active incident.")
    confirmed_by: str = Field(default="operator", description="Who confirmed the emergency call (human name or role).")
    now: str | int | None = Field(default=None, description="Optional clock: ISO-8601 UTC or epoch seconds.")


class IncidentArgs(ToolParams):
    action: Literal["open", "update", "acknowledge", "resolve", "close", "list", "get"] = Field(description="Incident operation.")
    incident_id: str | None = Field(default=None, description="Incident id; omitted for open/list or active/latest for get/update/acknowledge/close.")
    incident_type: str | None = Field(default=None, description="open: incident type, e.g. manual, suspicious_activity, medical.")
    summary: str | None = Field(default=None, description="open/update: summary text.")
    note: str | None = Field(default=None, description="update: internal note added to evidence and timeline.")
    evidence: str | None = Field(default=None, description="update: evidence note added to the incident.")
    severity: Literal["low", "medium", "high", "critical"] | None = Field(default=None, description="open/update: severity.")
    resolution: str | None = Field(default=None, description="resolve/close: how the incident was resolved.")
    status_filter: Literal["open", "escalating", "acknowledged", "resolved", "closed"] | None = Field(default=None, description="list: filter by status.")
    limit: int = Field(default=50, ge=1, le=200, description="list: maximum incidents.")
    now: str | int | None = Field(default=None, description="Optional clock: ISO-8601 UTC or epoch seconds.")


class ReportArgs(ToolParams):
    incident_id: str | None = Field(default=None, description="Incident id; omitted uses the active/latest incident, or a site report when no incident exists.")
    since: str | int | None = Field(default=None, description="Site report window start (ignored when an incident is selected).")
    until: str | int | None = Field(default=None, description="Site report window end.")
    now: str | int | None = Field(default=None, description="Optional clock: ISO-8601 UTC or epoch seconds.")


class UsersArgs(ToolParams):
    action: Literal["list", "add", "set_code", "remove", "unlock"] = Field(default="list", description="User-code operation.")
    user_id: str | None = Field(default=None, description="add/set_code/remove: user id.")
    name: str | None = Field(default=None, description="add/set_code: display name.")
    role: Literal["owner", "member", "guest"] | None = Field(default=None, description="add/set_code: role. Guests cannot arm/disarm.")
    code: str | None = Field(default=None, description="add/set_code: primary code (4-12 letters/digits). Hashed immediately; never stored or logged in plaintext.")
    duress_code: str | None = Field(default=None, description="add/set_code: optional duress code, hashed and flagged separately.")
    active: bool | None = Field(default=None, description="add/set_code: active flag (set_code keeps the current flag when omitted).")
    now: str | int | None = Field(default=None, description="Optional clock: ISO-8601 UTC or epoch seconds.")


class ScheduleCheckArgs(ToolParams):
    now: str | int | None = Field(default=None, description="Clock for schedule evaluation (ISO-8601 UTC or epoch).")


# ── tools ────────────────────────────────────────────────────────────────────


@plugin.tool(toolset=TOOLSET, emoji="🏠", summary="Import a validated home-security site configuration")
def home_import(ctx: ToolCall, args: ImportArgs) -> object:
    """Import a JSON or YAML site configuration: site name, country dial plan, timezone, zones,
    sensors (type, entry delay, 24h/life-safety, pets, modes), devices, contacts/keyholders and
    call tree, schedules, escalation timers, notifiers, authority gateway and rules.

    The file is read only after services.policy.check_read allows its absolute path. User codes
    are hashed with PBKDF2-HMAC-SHA256 (random salt) during import and never stored in plaintext.
    Re-importing resets runtime state to idle/disarmed and closes open incidents; the event log
    and incident history are preserved. Refuses during a non-idle state unless force=true.
    """
    try:
        return ops.import_site(ctx.services, args.path, now=args.now, force=args.force)
    except HomeSecurityError as exc:
        return _err(exc)


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="Alarm state, site summary, open sensors and active incident")
def home_status(ctx: ToolCall, args: StatusArgs) -> object:
    """Show the current alarm state machine position (idle/exit_pending/armed/entry_pending/
    alarm/escalating/acknowledged/resolved), arming mode, deadlines and remaining seconds,
    sensor counts, open sensors, keypad lockout, active incident and recent evaluated changes.
    detail='site' adds zones, devices, masked contacts, call tree, schedules, users metadata,
    rule counts, notifier ids and whether an authority voice gateway is configured; detail='full'
    adds every sensor. Never returns codes, hashes, tokens or full webhook URLs.
    """
    try:
        return ops.status(ctx.services, now=args.now, detail=args.detail)
    except HomeSecurityError as exc:
        return _err(exc)


@plugin.tool(toolset=TOOLSET, emoji="🛰️", summary="List sensors or ingest one sensor report")
def home_sensors(ctx: ToolCall, args: SensorsArgs) -> object:
    """action='list': show sensors with open/closed/tripped/clear state, active flag, online/
    offline, tamper, battery, life-safety, pet immunity, mode bypass and staleness. Filters:
    zone, active_only, life_safety, online, sensor_id.

    action='ingest': report one sensor by sensor_id: status (open/closed/tripped/clear),
    online true/false, tamper true/false, battery 0-100 and an optional note. It updates state,
    appends events, applies rules and drives the alarm: a 24h/life-safety sensor alarms from any
    state; an armed intrusion sensor starts entry delay or alarms immediately; interior motion
    during entry delay alarms immediately; open/close during exit delay is checked at expiry.
    """
    try:
        if args.action == "ingest":
            if not args.sensor_id:
                return ToolError("sensor_id is required for action='ingest'.", {"reason": "invalid_input", "field": "sensor_id"})
            return ops.sensor_ingest(
                ctx.services, args.sensor_id, now=args.now, status=args.status, online=args.online,
                tamper=args.tamper, battery=args.battery, note=args.note,
            )
        result = ops.sensors_list(
            ctx.services, now=args.now, zone=args.zone, active_only=args.active_only,
            life_safety=args.life_safety, online=args.online,
        )
        if args.sensor_id:
            result["sensors"] = [s for s in result["sensors"] if s["sensor_id"] == args.sensor_id]
            result["count"] = len(result["sensors"])
        return result
    except HomeSecurityError as exc:
        return _err(exc)


@plugin.tool(toolset=TOOLSET, emoji="🔐", summary="Arm in away, home, night or vacation mode")
def home_arm(ctx: ToolCall, args: ArmArgs) -> object:
    """Arm the system. Requires state idle; any open protected sensor blocks arming with
    reason zone_open (life-safety sensors never block arming). If the exit delay is above zero
    the system enters exit_pending; call home_evaluate or any later call with now at/after
    exit_deadline to finish arming (or fail back to idle if a protected sensor is still open).
    mode decides which sensors are active: away/vacation arm all non-life sensors; home/night
    bypass interior zones unless their modes include that mode. A supplied code is verified;
    guest codes cannot arm and duress codes cannot arm.
    """
    try:
        return ops.arm(ctx.services, args.mode, code=args.code, now=args.now)
    except HomeSecurityError as exc:
        return _err(exc)


@plugin.tool(toolset=TOOLSET, emoji="🔓", summary="Disarm with a user code; duress opens a silent incident")
def home_disarm(ctx: ToolCall, args: DisarmArgs) -> object:
    """Disarm with a user code. Owner/member codes disarm; guest codes are refused. A duress
    code disarms silently: no siren is requested, a critical duress incident is opened and the
    built-in silent-duress rule notifies configured webhooks. Five bad codes in five minutes
    lock the keypad for five minutes (reason locked_out); the code itself is never stored or
    logged. Disarming from alarm/escalating/acknowledged moves the state to resolved and
    resolves the incident; the next evaluate returns it to idle.
    """
    try:
        return ops.disarm(ctx.services, args.code, now=args.now)
    except HomeSecurityError as exc:
        return _err(exc)


@plugin.tool(toolset=TOOLSET, emoji="🚨", summary="Trigger an immediate panic/life-safety alarm")
def home_panic(ctx: ToolCall, args: PanicArgs) -> object:
    """Trigger an immediate panic alarm (life-safety priority) from any state, opening a
    critical incident and firing matching response rules. It does not dial emergency services.
    If already in an alarm it records another panic event against the active incident and
    escalates severity. Optional zone/sensor/note add context; optional code is verified.
    """
    try:
        return ops.panic(ctx.services, code=args.code, zone=args.zone, sensor=args.sensor,
                         note=args.note, now=args.now)
    except HomeSecurityError as exc:
        return _err(exc)


@plugin.tool(toolset=TOOLSET, emoji="⏱️", summary="Evaluate due delays, escalation and siren pulse expiry")
def home_evaluate(ctx: ToolCall, args: EvaluateArgs) -> object:
    """Advance the explicit clock and evaluate everything due at now: resolved->idle, exit
    deadline (arm, or fail safe to idle if a protected sensor is open), armed intrusion scan,
    entry deadline (alarm if not disarmed), alarm->escalating when the escalation timer is due,
    and siren pulse auto-off. Returns every transition and the resulting state. Other tools
    auto-evaluate at the start of each call too.
    """
    try:
        return ops.evaluate(ctx.services, now=args.now)
    except HomeSecurityError as exc:
        return _err(exc)


@plugin.tool(toolset=TOOLSET, emoji="📜", summary="Query the append-only event log")
def home_events(ctx: ToolCall, args: EventsArgs) -> object:
    """Query the append-only SQLite event log (triggers reject UPDATE and DELETE). Filter by
    since/until (ISO date/datetime or epoch, inclusive; date-only covers the whole UTC day),
    kinds, zone, sensor, incident_id, severity, limit and order. Returns events with id, UTC
    timestamp, kind, severity, zone/sensor, incident_id, actor, summary and JSON data, plus
    total/has_more and current state. Auto-evaluates due timers before querying.
    """
    try:
        return ops.events_query(
            ctx.services, now=args.now, since=args.since, until=args.until, kinds=args.kinds,
            zone=args.zone, sensor=args.sensor, incident_id=args.incident_id,
            severity=args.severity, limit=args.limit, order=args.order,
        )
    except HomeSecurityError as exc:
        return _err(exc)


@plugin.tool(toolset=TOOLSET, emoji="⚙️", summary="List, add, enable, disable or remove response rules")
def home_rules(ctx: ToolCall, args: RulesArgs) -> object:
    """List rules with their cooldown fire statistics, or manage them. action='add' takes
    trigger_kind plus optional zone/sensor/life_safety/alarm_type filters and an ordered actions
    list: notify (webhook/ntfy), siren, lights, escalate. Built-in rules cover life-safety
    alarms, intrusion alarms, silent duress, escalation, tamper, offline sensors and low
    battery; a custom rule with a built-in id overrides it. Per-rule cooldown plus dedupe key
    (trigger kind + zone + sensor + alarm type) prevents repeat notifications. Built-ins can be
    disabled but not removed.
    """
    try:
        if args.action == "add":
            if not args.trigger_kind:
                return ToolError("trigger_kind is required for action='add'.", {"reason": "invalid_input", "field": "trigger_kind"})
            if not args.actions:
                return ToolError("actions is required for action='add'.", {"reason": "invalid_input", "field": "actions"})
            trigger = {"kind": args.trigger_kind}
            if args.zone is not None:
                trigger["zone"] = args.zone
            if args.sensor is not None:
                trigger["sensor"] = args.sensor
            if args.life_safety is not None:
                trigger["life_safety"] = args.life_safety
            if args.alarm_type is not None:
                trigger["alarm_type"] = args.alarm_type
            payload: dict[str, object] = {
                "trigger": trigger,
                "actions": [action.model_dump(exclude_none=True) for action in args.actions],
            }
            if args.rule_id:
                payload["id"] = args.rule_id
            if args.name:
                payload["name"] = args.name
            if args.cooldown_seconds is not None:
                payload["cooldown_seconds"] = args.cooldown_seconds
            if args.priority is not None:
                payload["priority"] = args.priority
            if args.enabled is not None:
                payload["enabled"] = args.enabled
            return ops.rules_action(ctx.services, "add", rule_payload=payload, now=args.now)
        return ops.rules_action(ctx.services, args.action, rule_id=args.rule_id, now=args.now)
    except HomeSecurityError as exc:
        return _err(exc)


@plugin.tool(toolset=TOOLSET, emoji="🔌", summary="Send a siren, light, lock or snapshot command to a device")
def home_device_command(ctx: ToolCall, args: DeviceCommandArgs) -> object:
    """Send a command to a configured device. siren_on/siren_off/siren_pulse for sirens;
    light_on/light_off (optional brightness) for lights; lock_lock/lock_unlock for locks;
    snapshot for cameras; on/off for switches. The driver is 'simulated' (local SQLite state,
    no network; snapshots are metadata only) or 'webhook' (POST to the device's configured URL
    via services.http.request, optional Bearer token from a declared secret). Each command is
    logged; a webhook failure is reported honestly as a ToolError and leaves local state
    unchanged. The command must match the device kind (reason unsupported_command otherwise).
    """
    try:
        return ops.device_command(
            ctx.services, args.device_id, args.command, brightness=args.brightness,
            duration_seconds=args.duration_seconds, now=args.now,
        )
    except HomeSecurityError as exc:
        return _err(exc)


@plugin.tool(toolset=TOOLSET, emoji="☎️", summary="Build call tree, dial number, read-aloud script and confirm token")
def home_escalate_plan(ctx: ToolCall, args: EscalatePlanArgs) -> object:
    """Build the escalation plan for the active (or given) incident: ordered call tree with
    cumulative call-after seconds, the country dial plan emergency number (911, 112, 999, 000,
    111, ...), recommended service and number, a read-aloud operator script, the incident's
    one-time confirm token, and whether a voice gateway is configured. This only plans: it does
    not dial, confirm or send a call request. A human must confirm the call before passing the
    token to home_confirm_authority_call.
    """
    try:
        return ops.escalate_plan(ctx.services, args.incident_id, now=args.now)
    except HomeSecurityError as exc:
        return _err(exc)


@plugin.tool(toolset=TOOLSET, emoji="✅", summary="Record human-confirmed emergency call; relay to voice gateway if configured")
def home_confirm_authority_call(ctx: ToolCall, args: ConfirmCallArgs) -> object:
    """Requires the explicit confirm_token from home_escalate_plan for this incident. Only then
    it logs the human-confirmed dial event (authority_call_confirmed); if an authority voice
    gateway webhook is configured it POSTs the call request and returns status='call_requested'
    (the gateway owns the call), otherwise it marks status='ready_to_dial' and a human must dial
    manually. The plugin never dials emergency services itself and always reports dialled=false.
    Wrong tokens are rejected and logged without leaking the token; an already confirmed plan is
    not confirmed twice. A failed gateway request keeps the confirmation and can be retried with
    the same token (reason call_request_failed).
    """
    try:
        return ops.confirm_authority_call(
            ctx.services, args.confirm_token, incident_id=args.incident_id,
            now=args.now, confirmed_by=args.confirmed_by,
        )
    except HomeSecurityError as exc:
        return _err(exc)


@plugin.tool(toolset=TOOLSET, emoji="🗂️", summary="Open, update, acknowledge, close, list or get incidents")
def home_incident(ctx: ToolCall, args: IncidentArgs) -> object:
    """Manage incidents. action='open' creates a manual incident (type, summary, severity,
    note/evidence); 'update' changes summary/severity and appends note/evidence; 'acknowledge'
    moves an alarm to acknowledged (or acknowledges a manual incident); 'resolve'/'close' closes
    the incident and resolves an active alarm to resolved; 'list' filters by status; 'get'
    returns the incident, merged timeline, evidence and authority status. Incident responses hide
    the confirm token (retrieve it only through home_escalate_plan).
    """
    try:
        return ops.incident_action(
            ctx.services, args.action, incident_id=args.incident_id,
            incident_type=args.incident_type, summary=args.summary, note=args.note,
            evidence=args.evidence, severity=args.severity, resolution=args.resolution,
            status_filter=args.status_filter, limit=args.limit, now=args.now,
        )
    except HomeSecurityError as exc:
        return _err(exc)


@plugin.tool(toolset=TOOLSET, emoji="📝", summary="Render a Markdown incident report or site activity report")
def home_report(ctx: ToolCall, args: ReportArgs) -> object:
    """Render a Markdown report from the local append-only audit trail. With an incident id (or
    an active/latest incident) it includes incident metadata, chronology, actions taken, sensor
    evidence, escalation/authority state, call tree and the full audit trail. With no incident
    it renders a site activity report for since..until (default last 7 days), with chronology
    and a sensor snapshot. Reports state plainly that the plugin never dials emergency services
    and are operational evidence, not legal advice.
    """
    try:
        return ops.report(ctx.services, args.incident_id, since=args.since, until=args.until, now=args.now)
    except HomeSecurityError as exc:
        return _err(exc)


@plugin.tool(toolset=TOOLSET, emoji="👤", summary="List or manage hashed user codes and lockout")
def home_users(ctx: ToolCall, args: UsersArgs) -> object:
    """Manage users and codes: list (role, active, credential labels incl. duress flags, no
    hashes/salts), add, set_code (replace all credentials for a user), remove (deactivate) or
    unlock (clear keypad lockout). Codes are 4-12 letters/digits, hashed immediately with
    PBKDF2-HMAC-SHA256 and a random salt; plaintext is never stored, logged or returned.
    Roles: owner, member (both can disarm), guest (cannot arm/disarm). duress_code is stored as
    a separate flagged credential. Codes must be unique across users.
    """
    try:
        return ops.users_action(
            ctx.services, args.action, user_id=args.user_id, name=args.name, role=args.role,
            code=args.code, duress_code=args.duress_code, active=args.active, now=args.now,
        )
    except HomeSecurityError as exc:
        return _err(exc)


@plugin.tool(toolset=TOOLSET, emoji="🗓️", summary="Apply due timezone-aware auto arm/disarm schedules")
def home_schedule_check(ctx: ToolCall, args: ScheduleCheckArgs) -> object:
    """Check auto arm/disarm schedules at now. Each schedule has days, local HH:MM, timezone
    (site timezone or UTC if unspecified) and a grace window (default 300s). A schedule is due
    once per local date inside [scheduled, scheduled+window). Arm schedules arm only from idle
    (zone_open is reported as skipped, never forced); disarm schedules disarm pending/armed
    states but never clear an active alarm. Each due schedule is marked handled before acting
    and logged as schedule_applied or schedule_skipped with the reason.
    """
    try:
        return ops.schedule_check(ctx.services, now=args.now)
    except HomeSecurityError as exc:
        return _err(exc)


__all__ = [
    "plugin", "TOOLSET", "ImportArgs", "StatusArgs", "SensorsArgs", "ArmArgs", "DisarmArgs",
    "PanicArgs", "EvaluateArgs", "EventsArgs", "RulesArgs", "RuleActionArgs", "DeviceCommandArgs",
    "EscalatePlanArgs", "ConfirmCallArgs", "IncidentArgs", "ReportArgs", "UsersArgs",
    "ScheduleCheckArgs",
]