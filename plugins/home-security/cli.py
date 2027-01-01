"""`eva homesec` CLI: status, arming, sensors, events, escalation, incidents and reports.

Codes are never accepted as ordinary chat text. On a real terminal the CLI prompts with
hidden input for arm/disarm/user codes; `--code` exists for scripts and tests, with the
usual shell-history caveat. Output never includes code material or bearer tokens.
"""

from __future__ import annotations

import json
from typing import Any

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin

from . import ops, timeutil
from .errors import HomeSecurityError

ROOT_HELP = """Usage: eva homesec <command> [options]

Commands:
  import PATH [--force]                 Import a JSON/YAML site configuration (policy-checked read)
  status [--detail summary|site|full]   Alarm state, site counts, open sensors, incident
  sensors [--zone Z] [--active]         List sensors with state, bypass, online and battery
  ingest SENSOR --status ...            Report sensor state/flags (open|closed|tripped|clear)
  arm MODE [--code CODE]                Arm away|home|night|vacation
  disarm [--code CODE]                  Disarm (prompts hidden on a terminal; guest codes refused)
  panic [--zone Z] [--sensor S]         Immediate panic alarm (never dials emergency services)
  evaluate                              Run due timers: exit/entry delays, escalation, siren pulse
  events [--incident ID] ...            Query the append-only event log
  rules                                 List response rules; rule-add JSON / rule ACTION ID
  device DEVICE COMMAND                 siren_on|off|pulse, light_on|off, lock_lock|unlock, snapshot
  escalate-plan [INCIDENT]              Call tree, dial number, read-aloud script, confirm token
  confirm-call TOKEN                    Record human confirmation; relay to voice gateway if configured
  incident ACTION [INCIDENT]            list|get|open|update|acknowledge|close
  report [INCIDENT]                     Markdown incident/site report from the append-only log
  users ACTION [USER]                   list|add|set_code|remove|unlock
  schedule-check                        Apply due auto arm/disarm schedules (timezone-aware)

Add --json to status, sensors, events, evaluate, rules, escalate-plan, confirm-call,
incident, report, users and schedule-check for structured output. The plugin never dials
emergency services itself; home_confirm_authority_call only records human confirmation and
optionally asks a configured voice gateway to place the call.
"""


def _json(data: Any) -> str:
    return json.dumps(data, indent=2, sort_keys=True, default=str)


def _text_status(result: dict[str, Any]) -> str:
    if not result.get("configured"):
        return result.get("message") or "No site configuration imported."
    lines = [
        f"{result['site']['name']} ({result['site']['country']}) — {result['alarm']['state']} / {result['alarm']['mode']}"
    ]
    if result["alarm"].get("incident_id"):
        lines.append(f"Incident: {result['alarm']['incident_id']}  Alarm type: {result['alarm'].get('alarm_type') or '—'}")
    counts = result["counts"]
    lines.append(
        f"Sensors: {counts['sensors']} total, {counts['open']} open, {counts['offline']} offline, "
        f"{counts['tamper']} tamper, {counts['low_battery']} low battery"
    )
    if result.get("lockout", {}).get("locked"):
        lines.append(f"Keypad locked for {result['lockout']['retry_after']}s")
    if result.get("active_incident"):
        inc = result["active_incident"]
        lines.append(f"Active incident: {inc['incident_id']} [{inc['type']}/{inc['status']}] {inc['summary']}")
    for change in result.get("evaluated_changes", []):
        lines.append(f"Evaluated: {change.get('transition')}")
    for sensor in result.get("open_sensors", []):
        lines.append(f"Open: {sensor['sensor_id']} ({sensor['name']}) in {sensor['zone_id']}")
    return "\n".join(lines)


def _text_sensors(result: dict[str, Any]) -> str:
    if not result["sensors"]:
        return "No sensors matched."
    lines = [f"{result['count']} sensor(s):"]
    for s in result["sensors"]:
        flags = []
        if s["life_safety"]:
            flags.append("life-safety")
        if s["active"]:
            flags.append("OPEN")
        if not s["online"]:
            flags.append("offline")
        if s["tamper"]:
            flags.append("tamper")
        if s["battery"] is not None:
            flags.append(f"battery {s['battery']}%")
        if s["bypassed_for_current_mode"]:
            flags.append("bypassed")
        if s["stale"]:
            flags.append("stale")
        lines.append(
            f"  {s['sensor_id']:<18} {s['type']:<9} {s['state']:<8} "
            f"{s['name']} [{s['zone_id']}] " + (" ".join(flags) or "ok")
        )
    return "\n".join(lines)


def _text_events(result: dict[str, Any]) -> str:
    if not result["events"]:
        return "No events matched."
    lines = [f"{result['count']} of {result['total']} event(s) ({result['order']}):"]
    for ev in result["events"]:
        where = f" {ev['sensor_id'] or ev['zone_id']}" if (ev.get("sensor_id") or ev.get("zone_id")) else ""
        lines.append(f"  #{ev['id']} {ev['at']} {ev['kind']} [{ev['severity']}]{where}: {ev['summary']}")
    return "\n".join(lines)


def _text_arm(result: dict[str, Any]) -> str:
    if result["state"] == "exit_pending":
        return f"Arming in {result['mode']} mode; exit delay {result['exit_delay']}s, armed at {result['exit_deadline']}."
    return f"Armed in {result['mode']} mode."


def _text_plan(result: dict[str, Any]) -> str:
    lines = [
        f"Incident {result['incident_id']} — dial {result['dial_number']} ({result['country']})",
        f"Recommended service: {result['recommended_service']} / {result['service_number']}",
        f"Authority status: {result['authority_status']}",
        f"Voice gateway configured: {'yes' if result['authority_webhook_configured'] else 'no'}",
        "Call tree:",
    ]
    if not result["call_tree"]:
        lines.append("  (none)")
    for entry in result["call_tree"]:
        lines.append(
            f"  {entry['order']}. {entry['name']} ({entry['role']}) {entry['phone']} — "
            f"call after {entry['call_after_seconds']}s (delay {entry['delay_seconds']}s)"
        )
    lines.extend([
        "",
        "Read-aloud script (only after a human confirms and dials):",
        result["read_aloud_script"],
        "",
        f"Confirm token: {result['confirm_token']}",
        "Pass this token to `eva homesec confirm-call TOKEN` only after a human confirms the call.",
        "This plugin never dials emergency services itself.",
    ])
    return "\n".join(lines)


def _text_confirm(result: dict[str, Any]) -> str:
    lines = [
        f"Incident {result['incident_id']}: {result['status']}",
        f"Dial {result['dial_number']} ({result['service']} / {result['service_number']})",
        f"Request sent to voice gateway: {'yes' if result['request_sent'] else 'no'}",
        f"Dialled by plugin: {'yes' if result['dialled'] else 'no'}",
        result.get("message", ""),
    ]
    return "\n".join(line for line in lines if line)


def _text_incident(result: dict[str, Any]) -> str:
    if result.get("incidents") is not None and result.get("incident") is None:
        if not result["incidents"]:
            return "No incidents recorded."
        lines = [f"{result['count']} incident(s):"]
        for inc in result["incidents"]:
            lines.append(f"  {inc['incident_id']} {inc['type']}/{inc['status']} {inc['severity']} {inc['title']}")
        return "\n".join(lines)
    inc = result.get("incident")
    if not inc:
        return "No incident found."
    lines = [
        f"{inc['incident_id']} [{inc['type']}/{inc['status']}] severity={inc['severity']}",
        f"Opened {inc.get('opened_iso')}  Closed {inc.get('closed_iso') or '—'}",
        f"Summary: {inc['summary']}",
        f"Timeline events: {len(result.get('timeline', []))}  Evidence notes: {len(result.get('evidence', []))}",
    ]
    auth = result.get("authority") or {}
    if auth:
        lines.append(f"Authority: status={auth.get('authority_status')} dial={auth.get('dial_number')} / {auth.get('service_number')}")
    return "\n".join(lines)


def _text_users(result: dict[str, Any]) -> str:
    if result.get("users") is not None:
        if not result["users"]:
            return "No users configured."
        lines = [f"{result['count']} user(s); lockout={'yes' if result['lockout']['locked'] else 'no'}:"]
        for u in result["users"]:
            creds = ", ".join(
                f"{c['label']}{' (duress)' if c['duress'] else ''}{'' if c['active'] else ' (off)'}"
                for c in u["credentials_meta"]
            ) or "none"
            lines.append(f"  {u['user_id']:<14} {u['role']:<6} {'active' if u['active'] else 'inactive'} — {creds}")
        return "\n".join(lines)
    if result.get("unlocked"):
        return "Keypad lockout cleared."
    user = result.get("user") or {}
    return f"User {user.get('user_id', result.get('user_id', '?'))}: {user.get('role', '')} {'active' if user.get('active', True) else 'inactive'}"


def _text_rules(result: dict[str, Any]) -> str:
    if result.get("rules") is not None:
        lines = [f"{result['count']} rule(s):"]
        for rule in result["rules"]:
            status = "on" if rule["enabled"] else "off"
            tag = "builtin" if rule["builtin"] else "custom"
            actions = ", ".join(a["type"] for a in rule["actions"])
            lines.append(
                f"  {rule['id']:<24} [{status}/{tag}] p{rule['priority']} {rule['name']} — "
                f"{rule['trigger'].get('kind')} -> {actions} (cooldown {rule['cooldown_seconds']}s)"
            )
        return "\n".join(lines)
    rule = result.get("rule") or {}
    return f"Rule {rule.get('id', result.get('rule_id', '?'))}: {'added' if result.get('added') else 'updated'}"


def _text_schedule(result: dict[str, Any]) -> str:
    if not result["entries"]:
        return f"Checked {result['checked']} schedule(s); none due at {result['now']}."
    lines = [f"Checked {result['checked']} schedule(s); {result['applied']} applied, {result['skipped']} skipped:"]
    for entry in result["entries"]:
        outcome = "applied" if entry["applied"] else f"skipped ({entry.get('reason') or 'no reason'})"
        lines.append(f"  {entry['schedule_id']} {entry['action']} {entry.get('mode') or ''} -> {outcome}")
    return "\n".join(lines)


def _now_arg(args: dict[str, Any]) -> Any:
    return args.get("now")


def _code_from_args(ctx: CliContext, args: dict[str, Any], name: str = "code") -> str | None:
    supplied = args.get(name)
    if supplied:
        return str(supplied)
    if ctx.interactive and ctx.ui is not None:
        return ctx.ui.ask(f"{name.replace('_', ' ').title()}: ", secret=True)
    return None


def register(plugin: Plugin) -> None:
    """Attach every homesec CLI command to *plugin*."""

    @plugin.cli_command("homesec", "Home alarm and safety control plane")
    def homesec_root(ctx: CliContext, args) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command("homesec import", "Import a site configuration file",
                        arguments=(CliArgument("path", help="JSON or YAML site config"),
                                   CliArgument("--force", flag=True, help="Replace configuration during an active state"),
                                   CliArgument("--now", help="Override clock (ISO-8601 or epoch)")))
    def homesec_import(ctx: CliContext, args) -> CliResult:
        try:
            result = ops.import_site(ctx.services, str(args.get("path") or ""), now=args.get("now"), force=bool(args.get("force")))
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        lines = [
            f"Imported {result['site']['name']} ({result['site']['country']}/{result['site']['dial_number']}): "
            f"{result['counts']['sensors']} sensors, {result['counts']['zones']} zones, "
            f"{result['counts']['devices']} devices, {result['counts']['contacts']} contacts, "
            f"{result['counts']['users']} users, {result['counts']['schedules']} schedules."
        ]
        lines.extend(f"Warning: {w}" for w in result.get("warnings", []))
        return CliResult("\n".join(lines), 0)

    @plugin.cli_command("homesec status", "Show alarm state, site counts and open sensors",
                        arguments=(CliArgument("--detail", choices=("summary", "site", "full"), default="summary"),
                                   CliArgument("--now", help="Override clock"),
                                   CliArgument("--json", flag=True, help="Emit JSON")))
    def homesec_status(ctx: CliContext, args) -> CliResult:
        try:
            result = ops.status(ctx.services, now=_now_arg(args), detail=str(args.get("detail") or "summary"))
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        return CliResult(_json(result) if args.get("json") else _text_status(result), 0)

    @plugin.cli_command("homesec sensors", "List sensors and their states",
                        arguments=(CliArgument("--zone", help="Filter by zone id"),
                                   CliArgument("--active", flag=True, help="Only open/tripped sensors"),
                                   CliArgument("--now", help="Override clock"),
                                   CliArgument("--json", flag=True, help="Emit JSON")))
    def homesec_sensors(ctx: CliContext, args) -> CliResult:
        try:
            result = ops.sensors_list(ctx.services, now=_now_arg(args), zone=args.get("zone"), active_only=bool(args.get("active")))
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        return CliResult(_json(result) if args.get("json") else _text_sensors(result), 0)

    @plugin.cli_command("homesec ingest", "Report a sensor status or flag",
                        arguments=(CliArgument("sensor", help="Sensor id"),
                                   CliArgument("--status", choices=("open", "closed", "tripped", "clear")),
                                   CliArgument("--online", flag=True, help="Mark sensor online"),
                                   CliArgument("--offline", flag=True, help="Mark sensor offline"),
                                   CliArgument("--tamper", flag=True, help="Mark tamper detected"),
                                   CliArgument("--clear-tamper", flag=True, help="Clear tamper"),
                                   CliArgument("--battery", kind=int, help="Battery percent 0-100"),
                                   CliArgument("--note", help="Optional note stored with the event"),
                                   CliArgument("--now", help="Override clock")))
    def homesec_ingest(ctx: CliContext, args) -> CliResult:
        online = True if args.get("online") else (False if args.get("offline") else None)
        tamper = True if args.get("tamper") else (False if args.get("clear_tamper") else None)
        try:
            result = ops.sensor_ingest(
                ctx.services, str(args.get("sensor") or ""), now=_now_arg(args),
                status=args.get("status"), online=online, tamper=tamper,
                battery=args.get("battery"), note=args.get("note"),
            )
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        lines = [
            f"{result['sensor']['sensor_id']}: state={result['sensor']['state']} active={result['sensor']['active']} "
            f"online={result['sensor']['online']} tamper={result['sensor']['tamper']} -> alarm {result['state']['state']}/{result['state']['mode']}"
        ]
        for ev in result.get("changed", []):
            lines.append(f"  event #{ev['id']} {ev['kind']}: {ev['summary']}")
        if result.get("trigger"):
            lines.append(f"Trigger: {result['trigger'].get('state') or result['trigger'].get('already_in_alarm')}")
        return CliResult("\n".join(lines), 0)

    @plugin.cli_command("homesec arm", "Arm the system in away/home/night/vacation mode",
                        arguments=(CliArgument("mode", choices=("away", "home", "night", "vacation")),
                                   CliArgument("--code", help="Optional user code (shell history caveat)"),
                                   CliArgument("--now", help="Override clock")))
    def homesec_arm(ctx: CliContext, args) -> CliResult:
        code = args.get("code")
        try:
            result = ops.arm(ctx.services, str(args.get("mode") or ""), code=code, now=_now_arg(args))
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        return CliResult(_text_arm(result), 0)

    @plugin.cli_command("homesec disarm", "Disarm with a user code",
                        arguments=(CliArgument("--code", help="User code (prefer the hidden prompt in a terminal)"),
                                   CliArgument("--now", help="Override clock")))
    def homesec_disarm(ctx: CliContext, args) -> CliResult:
        code = _code_from_args(ctx, args)
        if not code:
            return CliResult("Error: a code is required (--code or interactive prompt).", 1)
        try:
            result = ops.disarm(ctx.services, code, now=_now_arg(args))
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        if result.get("duress"):
            return CliResult(f"Disarmed; SILENT DURESS incident {result.get('incident_id')} opened. Local siren suppressed.", 0)
        if result.get("already_disarmed"):
            return CliResult("Already disarmed.", 0)
        return CliResult(f"Disarmed after {result['state']}; state now {result['state']}.", 0)

    @plugin.cli_command("homesec panic", "Trigger an immediate panic alarm",
                        arguments=(CliArgument("--code", help="Optional user code"),
                                   CliArgument("--zone", help="Optional zone id"),
                                   CliArgument("--sensor", help="Optional sensor id"),
                                   CliArgument("--note", help="Operator note"),
                                   CliArgument("--now", help="Override clock")))
    def homesec_panic(ctx: CliContext, args) -> CliResult:
        try:
            result = ops.panic(ctx.services, code=args.get("code"), zone=args.get("zone"),
                               sensor=args.get("sensor"), note=args.get("note"), now=_now_arg(args))
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        return CliResult(
            f"PANIC alarm active (incident {result['incident_id']}); state={result['state']}. "
            "No emergency call has been placed; use escalate-plan and a human confirmation.",
            0,
        )

    @plugin.cli_command("homesec evaluate", "Evaluate due timers",
                        arguments=(CliArgument("--now", help="Override clock"),
                                   CliArgument("--json", flag=True, help="Emit JSON")))
    def homesec_evaluate(ctx: CliContext, args) -> CliResult:
        try:
            result = ops.evaluate(ctx.services, now=_now_arg(args))
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        if args.get("json"):
            return CliResult(_json(result), 0)
        lines = [f"{result['now']}: {result['state']['state']} / {result['state']['mode']}"]
        if result["changes"]:
            lines.extend(f"  {change.get('transition')}" for change in result["changes"])
        else:
            lines.append("  no timers due")
        return CliResult("\n".join(lines), 0)

    @plugin.cli_command("homesec events", "Query the append-only event log",
                        arguments=(CliArgument("--since", help="Start (ISO date/time or epoch)"),
                                   CliArgument("--until", help="End (ISO date/time or epoch)"),
                                   CliArgument("--kind", repeat=True, help="Event kind filter (repeatable)"),
                                   CliArgument("--zone", help="Zone id filter"),
                                   CliArgument("--sensor", help="Sensor id filter"),
                                   CliArgument("--incident", help="Incident id filter"),
                                   CliArgument("--severity", choices=("debug", "info", "warning", "error", "critical")),
                                   CliArgument("--limit", kind=int, default=100),
                                   CliArgument("--order", choices=("asc", "desc"), default="desc"),
                                   CliArgument("--now", help="Override clock"),
                                   CliArgument("--json", flag=True, help="Emit JSON")))
    def homesec_events(ctx: CliContext, args) -> CliResult:
        try:
            result = ops.events_query(
                ctx.services, now=_now_arg(args), since=args.get("since"), until=args.get("until"),
                kinds=list(args.get("kind") or ()) or None, zone=args.get("zone"),
                sensor=args.get("sensor"), incident_id=args.get("incident"),
                severity=args.get("severity"), limit=int(args.get("limit") or 100),
                order=str(args.get("order") or "desc"),
            )
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        return CliResult(_json(result) if args.get("json") else _text_events(result), 0)

    @plugin.cli_command("homesec rules", "List response rules",
                        arguments=(CliArgument("--now", help="Override clock"),
                                   CliArgument("--json", flag=True, help="Emit JSON")))
    def homesec_rules(ctx: CliContext, args) -> CliResult:
        try:
            result = ops.rules_action(ctx.services, "list", now=_now_arg(args))
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        return CliResult(_json(result) if args.get("json") else _text_rules(result), 0)

    @plugin.cli_command("homesec rule-add", "Add a custom rule from a JSON object",
                        arguments=(CliArgument("payload", help="Rule JSON: trigger, actions, cooldown_seconds"),
                                   CliArgument("--now", help="Override clock")))
    def homesec_rule_add(ctx: CliContext, args) -> CliResult:
        try:
            payload = json.loads(str(args.get("payload") or ""))
        except ValueError as exc:
            return CliResult(f"Error: invalid JSON: {exc}", 1)
        try:
            result = ops.rules_action(ctx.services, "add", rule_payload=payload, now=_now_arg(args))
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        return CliResult(f"Rule {result['rule']['id']} added.", 0)

    @plugin.cli_command("homesec rule", "Enable, disable or remove a rule",
                        arguments=(CliArgument("action", choices=("enable", "disable", "remove")),
                                   CliArgument("rule_id", help="Rule id"),
                                   CliArgument("--now", help="Override clock")))
    def homesec_rule(ctx: CliContext, args) -> CliResult:
        try:
            result = ops.rules_action(ctx.services, str(args.get("action") or ""), rule_id=str(args.get("rule_id") or ""), now=_now_arg(args))
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        return CliResult(f"Rule {result.get('rule_id')}: {args.get('action')} ok.", 0)

    @plugin.cli_command("homesec device", "Send a command to a configured device",
                        arguments=(CliArgument("device_id", help="Device id"),
                                   CliArgument("cmd", choices=("siren_on", "siren_off", "siren_pulse", "light_on",
                                                               "light_off", "lock_unlock", "lock_lock", "snapshot", "on", "off")),
                                   CliArgument("--brightness", kind=int, help="0-100 for lights"),
                                   CliArgument("--duration", kind=int, help="Siren pulse seconds 1-600"),
                                   CliArgument("--now", help="Override clock")))
    def homesec_device(ctx: CliContext, args) -> CliResult:
        try:
            result = ops.device_command(
                ctx.services, str(args.get("device_id") or ""), str(args.get("cmd") or ""),
                brightness=args.get("brightness"), duration_seconds=args.get("duration"), now=_now_arg(args),
            )
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        return CliResult(
            f"{result['device_id']}: {result['command']} -> {result['state']} "
            f"({'simulated' if result.get('simulated') else 'webhook'})",
            0,
        )

    @plugin.cli_command("homesec escalate-plan", "Build the emergency call plan and read-aloud script",
                        arguments=(CliArgument("incident", optional=True, help="Incident id (default: active)"),
                                   CliArgument("--now", help="Override clock"),
                                   CliArgument("--json", flag=True, help="Emit JSON including the confirm token")))
    def homesec_escalate_plan(ctx: CliContext, args) -> CliResult:
        try:
            result = ops.escalate_plan(ctx.services, args.get("incident"), now=_now_arg(args))
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        return CliResult(_json(result) if args.get("json") else _text_plan(result), 0)

    @plugin.cli_command("homesec confirm-call", "Record human confirmation of an emergency call",
                        arguments=(CliArgument("confirm_token", help="Token from escalate-plan"),
                                   CliArgument("--incident", help="Incident id (default: active)"),
                                   CliArgument("--by", help="Who confirmed the call"),
                                   CliArgument("--now", help="Override clock"),
                                   CliArgument("--json", flag=True, help="Emit JSON")))
    def homesec_confirm_call(ctx: CliContext, args) -> CliResult:
        try:
            result = ops.confirm_authority_call(
                ctx.services, str(args.get("confirm_token") or ""), incident_id=args.get("incident"),
                confirmed_by=str(args.get("by") or "operator"), now=_now_arg(args),
            )
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        return CliResult(_json(result) if args.get("json") else _text_confirm(result), 0)

    @plugin.cli_command("homesec incident", "Open, update, acknowledge, close, list or get incidents",
                        arguments=(CliArgument("action", choices=("list", "get", "open", "update", "acknowledge", "resolve", "close")),
                                   CliArgument("incident", optional=True, help="Incident id"),
                                   CliArgument("--summary", help="Summary text"),
                                   CliArgument("--note", help="Operator note"),
                                   CliArgument("--evidence", help="Evidence note"),
                                   CliArgument("--type", help="Incident type (manual, etc.)"),
                                   CliArgument("--severity", choices=("low", "medium", "high", "critical")),
                                   CliArgument("--resolution", help="Resolution text"),
                                   CliArgument("--status", help="Filter for list"),
                                   CliArgument("--limit", kind=int, default=50),
                                   CliArgument("--now", help="Override clock"),
                                   CliArgument("--json", flag=True, help="Emit JSON")))
    def homesec_incident(ctx: CliContext, args) -> CliResult:
        try:
            result = ops.incident_action(
                ctx.services, str(args.get("action") or ""), incident_id=args.get("incident"),
                incident_type=args.get("type"), summary=args.get("summary"), note=args.get("note"),
                evidence=args.get("evidence"), severity=args.get("severity"),
                resolution=args.get("resolution"), status_filter=args.get("status"),
                limit=int(args.get("limit") or 50), now=_now_arg(args),
            )
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        return CliResult(_json(result) if args.get("json") else _text_incident(result), 0)

    @plugin.cli_command("homesec report", "Render a Markdown incident or site report",
                        arguments=(CliArgument("incident", optional=True, help="Incident id (default: active or latest)"),
                                   CliArgument("--since", help="Site report window start"),
                                   CliArgument("--until", help="Site report window end"),
                                   CliArgument("--now", help="Override clock"),
                                   CliArgument("--json", flag=True, help="Emit JSON with markdown")))
    def homesec_report(ctx: CliContext, args) -> CliResult:
        try:
            result = ops.report(
                ctx.services, args.get("incident"), since=args.get("since"),
                until=args.get("until"), now=_now_arg(args),
            )
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        return CliResult(_json(result) if args.get("json") else result["markdown"], 0)

    @plugin.cli_command("homesec users", "List or manage user codes",
                        arguments=(CliArgument("action", choices=("list", "add", "set_code", "remove", "unlock")),
                                   CliArgument("user", optional=True, help="User id"),
                                   CliArgument("--name", help="Display name"),
                                   CliArgument("--role", choices=("owner", "member", "guest")),
                                   CliArgument("--code", help="User code (hidden prompt preferred)"),
                                   CliArgument("--duress-code", help="Duress code (hidden prompt preferred)"),
                                   CliArgument("--now", help="Override clock"),
                                   CliArgument("--json", flag=True, help="Emit JSON")))
    def homesec_users(ctx: CliContext, args) -> CliResult:
        action = str(args.get("action") or "list")
        code = args.get("code")
        duress_code = args.get("duress_code")
        if action in ("add", "set_code") and not (code or duress_code):
            if ctx.interactive and ctx.ui is not None:
                code = ctx.ui.ask("New code: ", secret=True)
            else:
                return CliResult("Error: --code is required for non-interactive user changes.", 1)
        try:
            result = ops.users_action(
                ctx.services, action, user_id=args.get("user") or args.get("user_id"), name=args.get("name"),
                role=args.get("role"), code=code, duress_code=duress_code, now=_now_arg(args),
            )
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        return CliResult(_json(result) if args.get("json") else _text_users(result), 0)

    @plugin.cli_command("homesec schedule-check", "Apply due auto arm/disarm schedules",
                        arguments=(CliArgument("--now", help="Override clock"),
                                   CliArgument("--json", flag=True, help="Emit JSON")))
    def homesec_schedule_check(ctx: CliContext, args) -> CliResult:
        try:
            result = ops.schedule_check(ctx.services, now=_now_arg(args))
        except HomeSecurityError as exc:
            return CliResult(f"Error: {exc.message}", 1)
        return CliResult(_json(result) if args.get("json") else _text_schedule(result), 0)