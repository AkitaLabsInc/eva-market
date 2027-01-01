"""Alarm state machine, sensor supervision, rules execution and escalation.

The explicit-clock design makes every delay testable: callers pass ``now`` (UTC epoch
seconds). A tick evaluates exit/entry deadlines, escalation timers and siren pulse expiry;
sensor ingest and alarm transitions emit append-only events and fire matching rules.

State transitions:
    idle -> exit_pending -> armed -> entry_pending -> alarm -> escalating
         -> acknowledged -> resolved -> idle
Life-safety and panic alarms can jump from idle/disarmed straight to alarm because a
24h/life-safety zone is never bypassed by arming.
"""

from __future__ import annotations

import json
import secrets as pysecrets
from datetime import datetime, timezone
from typing import Any

from . import devices as device_driver
from . import notify, security, store, timeutil
from . import rules as rulelib
from .constants import (
    ACTIVE_ALARM_STATES,
    ARM_MODES,
    PENDING_STATES,
)
from .errors import HomeSecurityError

MAX_RULE_DEPTH = 4


# ── shared helpers ───────────────────────────────────────────────────────────


def require_site(conn) -> dict[str, Any]:
    site = store.get_site(conn)
    if site is None:
        raise HomeSecurityError(
            "No site configuration has been imported. Run home_import with a JSON or YAML site config first.",
            "not_configured",
        )
    return site


def _sensor_snapshot(sensor: dict[str, Any]) -> dict[str, Any]:
    return {
        "sensor_id": sensor["sensor_id"], "name": sensor["name"], "zone_id": sensor["zone_id"],
        "type": sensor["type"], "state": sensor["state"], "active": bool(sensor["active"]),
        "life_safety": bool(sensor["life_safety"]), "online": bool(sensor["online"]),
        "tamper": bool(sensor["tamper"]), "battery": sensor.get("battery"),
        "last_seen": sensor.get("last_seen"), "last_change": sensor.get("last_change"),
        "entry_delay": sensor.get("entry_delay"), "modes": sensor.get("modes", []),
    }


def sensor_public(sensor: dict[str, Any], *, current_mode: str | None = None, now: int | None = None,
                  supervision_seconds: int = 0) -> dict[str, Any]:
    """Sensor row -> tool output, including bypass and supervision status."""
    modes = list(sensor.get("modes") or [])
    item: dict[str, Any] = {
        "sensor_id": sensor["sensor_id"], "name": sensor["name"], "zone_id": sensor["zone_id"],
        "type": sensor["type"], "state": sensor["state"], "active": bool(sensor["active"]),
        "life_safety": bool(sensor["life_safety"]), "online": bool(sensor["online"]),
        "tamper": bool(sensor["tamper"]), "battery": sensor.get("battery"),
        "pets": bool(sensor.get("pets")), "enabled": bool(sensor.get("enabled", True)),
        "entry_delay": sensor.get("entry_delay"), "exit_delay": sensor.get("exit_delay"),
        "modes": modes,
        "last_seen": timeutil.iso(sensor.get("last_seen")),
        "last_change": timeutil.iso(sensor.get("last_change")),
        "last_seen_iso": timeutil.iso(sensor.get("last_seen")),
        "last_change_iso": timeutil.iso(sensor.get("last_change")),
    }
    armed_mode = current_mode if current_mode in ARM_MODES else None
    item["bypassed_for_current_mode"] = bool(
        armed_mode and not sensor["life_safety"] and armed_mode not in modes
    )
    stale = False
    if supervision_seconds and now is not None and sensor.get("last_seen") is not None:
        stale = int(now) - int(sensor["last_seen"]) > int(supervision_seconds)
    item["stale"] = stale
    return item


def state_public(conn, now: int) -> dict[str, Any]:
    """Arming state with ISO timestamps and seconds remaining to the next deadline."""
    st = store.get_state(conn)
    exit_deadline = st.get("exit_deadline")
    entry_deadline = st.get("entry_deadline")
    escalation_due = st.get("escalation_due_at")
    remaining: dict[str, int] = {}
    for key, value in (
        ("exit", exit_deadline), ("entry", entry_deadline), ("escalation", escalation_due),
    ):
        if value is not None:
            remaining[key] = max(0, int(value) - int(now))
    return {
        "state": st["state"],
        "mode": st["mode"],
        "alarm_type": st.get("alarm_type"),
        "severity": st.get("severity"),
        "trigger_sensor": st.get("trigger_sensor"),
        "trigger_zone": st.get("trigger_zone"),
        "incident_id": st.get("incident_id"),
        "last_armed_mode": st.get("last_armed_mode"),
        "updated_at": st.get("updated_at"),
        "updated_iso": timeutil.iso(st.get("updated_at")),
        "exit_deadline": timeutil.iso(exit_deadline),
        "entry_deadline": timeutil.iso(entry_deadline),
        "alarm_at": timeutil.iso(st.get("alarm_at")),
        "escalation_due_at": timeutil.iso(escalation_due),
        "acknowledged_at": timeutil.iso(st.get("acknowledged_at")),
        "resolved_at": timeutil.iso(st.get("resolved_at")),
        "remaining_seconds": remaining,
        "version": st.get("version", 0),
    }


def _open_sensors_for_mode(conn, mode: str) -> list[dict[str, Any]]:
    return [
        sensor for sensor in store.get_sensors(conn)
        if sensor["enabled"] and sensor["active"] and not sensor["life_safety"] and mode in sensor["modes"]
    ]


def _arm_exit_delay(conn, site: dict[str, Any], mode: str) -> int:
    delay = int(site["defaults"]["exit_delay"])
    for zone in store.get_zones(conn):
        if zone.get("exit_delay_set") and (mode in zone.get("modes", []) or zone.get("life_safety")):
            delay = max(delay, int(zone["exit_delay"]))
    for sensor in store.get_sensors(conn):
        if sensor.get("exit_delay_set") and sensor["enabled"] and mode in sensor.get("modes", []):
            delay = max(delay, int(sensor["exit_delay"]))
    return max(0, min(delay, 3600))


# ── event + rule engine ──────────────────────────────────────────────────────


def emit(
    conn,
    services: Any,
    now: int,
    kind: str,
    summary: str,
    *,
    severity: str = "info",
    zone_id: str | None = None,
    sensor_id: str | None = None,
    incident_id: str | None = None,
    actor: str = "system",
    data: dict[str, Any] | None = None,
    run_rules: bool = True,
    depth: int = 0,
) -> dict[str, Any]:
    """Append one event and (optionally) fire matching rules for it."""
    event_id = store.insert_event(
        conn, now, kind, summary, severity=severity, zone_id=zone_id, sensor_id=sensor_id,
        incident_id=incident_id, actor=actor, data=data,
    )
    event = store.get_event(conn, event_id)
    applied: list[dict[str, Any]] = []
    if run_rules and depth < MAX_RULE_DEPTH:
        applied = apply_rules(conn, services, now, event, depth=depth)
    return {"event": event, "rules": applied}


def _event_context(site: dict[str, Any], event: dict[str, Any], now: int) -> dict[str, Any]:
    data = event.get("data") or {}
    return {
        "site_name": site["name"],
        "address": site.get("address") or "",
        "event": event.get("kind"),
        "kind": event.get("kind"),
        "severity": event.get("severity"),
        "zone": event.get("zone_id") or "unassigned",
        "sensor": event.get("sensor_id") or "unassigned",
        "alarm_type": data.get("alarm_type") or "",
        "incident_id": event.get("incident_id") or "",
        "message": event.get("summary") or "",
        "ts": timeutil.iso(now),
        "battery": data.get("battery", ""),
        "sensor_type": data.get("sensor_type") or "",
    }


def _priority_for_event(event: dict[str, Any]) -> str:
    if event.get("severity") == "critical":
        return "urgent"
    if event.get("severity") == "error" or event.get("kind") in ("alarm", "escalating", "duress_disarm"):
        return "high"
    return "default"


def _default_alert_message(site: dict[str, Any], event: dict[str, Any]) -> str:
    kind = event.get("kind")
    data = event.get("data") or {}
    where = []
    if event.get("zone_id"):
        where.append(f"zone {event['zone_id']}")
    if event.get("sensor_id"):
        where.append(f"sensor {event['sensor_id']}")
    suffix = f" ({'; '.join(where)})" if where else ""
    if kind == "alarm":
        alarm_type = str(data.get("alarm_type") or "intrusion").replace("_", " ")
        return f"{alarm_type.title()} alarm at {site['name']}{suffix}. {event.get('summary')}"
    if kind == "escalating":
        return f"Alarm at {site['name']} has escalated without acknowledgement. Immediate human response required."
    if kind == "duress_disarm":
        return f"Duress code entered at {site['name']}. The system was disarmed silently; check on the occupants."
    if kind in ("sensor_tamper", "sensor_offline", "battery_low"):
        return f"{event.get('summary')} at {site['name']}{suffix}."
    return f"{event.get('summary')} at {site['name']}{suffix}."


def _notify_recipients(conn, site: dict[str, Any], action: dict[str, Any]) -> list[dict[str, Any]]:
    """Resolve notify action recipients. Each returned item has id, kind and delivery info."""
    notifiers = [n for n in site.get("notifiers", []) if n.get("enabled", True)]
    target = action.get("target") or "all"
    notifier_id = action.get("notifier")
    if action.get("url"):
        return [{
            "id": "ad_hoc_webhook", "kind": "json", "url": action["url"],
            "token_env": None, "enabled": True,
        }]
    if notifier_id:
        match = next((n for n in notifiers if n["id"] == notifier_id), None)
        return [match] if match else []
    if target in ("all", "notifiers"):
        return notifiers
    if target in ("contacts", "owner"):
        contacts = store.get_contacts(conn)
        result = []
        for contact in contacts:
            if target == "owner" and contact.get("role") != "owner":
                continue
            if contact.get("notify_url"):
                result.append({
                    "id": contact["contact_id"], "kind": "contact", "url": contact["notify_url"],
                    "enabled": True, "contact": contact,
                })
        return result
    return []


def apply_rules(conn, services: Any, now: int, event: dict[str, Any], *, depth: int = 0) -> list[dict[str, Any]]:
    """Run matching rules once per cooldown/dedupe window and execute their actions."""
    site = require_site(conn)
    applied: list[dict[str, Any]] = []
    for rule in store.get_rules(conn):
        if not rule["enabled"]:
            continue
        if event.get("kind") == "escalating" and rule["builtin"] and rule["id"] == "builtin_escalating":
            if not site["defaults"].get("notify_on_escalation", True):
                continue
        if not rulelib.rule_matches(rule, event):
            continue
        trigger = rule.get("trigger") or {}
        dedupe_key = ":".join([
            str(trigger.get("kind") or ""),
            str(event.get("zone_id") or "-"),
            str(event.get("sensor_id") or "-"),
            str((event.get("data") or {}).get("alarm_type") or "-"),
        ])
        row = conn.execute(
            "SELECT event_id, last_fired_at, fire_count FROM rule_fires WHERE rule_id = ? AND dedupe_key = ?",
            (rule["id"], dedupe_key),
        ).fetchone()
        if row is not None:
            if int(row["event_id"] or -1) == int(event["id"]):
                applied.append({"rule_id": rule["id"], "status": "deduped", "reason": "same_event"})
                continue
            if int(now) - int(row["last_fired_at"]) < int(rule["cooldown_seconds"]):
                applied.append({
                    "rule_id": rule["id"], "status": "cooldown",
                    "retry_after": int(rule["cooldown_seconds"]) - (int(now) - int(row["last_fired_at"])),
                })
                continue
        if row is None:
            conn.execute(
                "INSERT INTO rule_fires(rule_id, dedupe_key, event_id, last_fired_at, fire_count) VALUES(?, ?, ?, ?, 1)",
                (rule["id"], dedupe_key, int(event["id"]), int(now)),
            )
        else:
            conn.execute(
                "UPDATE rule_fires SET event_id = ?, last_fired_at = ?, fire_count = fire_count + 1 WHERE rule_id = ? AND dedupe_key = ?",
                (int(event["id"]), int(now), rule["id"], dedupe_key),
            )
        fired = emit(
            conn, services, now, "rule_fired",
            f"Rule '{rule['name']}' fired for {event.get('kind')}.",
            severity="info", zone_id=event.get("zone_id"), sensor_id=event.get("sensor_id"),
            incident_id=event.get("incident_id"), actor="rules",
            data={"rule_id": rule["id"], "trigger_event_id": event["id"], "dedupe_key": dedupe_key},
            run_rules=False, depth=depth + 1,
        )
        outcomes: list[dict[str, Any]] = []
        for action in rule.get("actions", []):
            try:
                outcome = _execute_action(conn, services, site, event, action, now, depth=depth + 1)
            except HomeSecurityError as exc:
                outcome = {"type": action.get("type"), "ok": False, "error": exc.message, "reason": exc.reason}
            outcomes.append(outcome)
        applied.append({
            "rule_id": rule["id"], "rule_name": rule["name"], "status": "fired",
            "event_id": fired["event"]["id"], "actions": outcomes,
        })
    return applied


def _execute_action(conn, services: Any, site: dict[str, Any], event: dict[str, Any],
                    action: dict[str, Any], now: int, *, depth: int) -> dict[str, Any]:
    kind = action["type"]
    if kind == "escalate":
        result = _go_escalating(conn, services, now, actor="rules", reason="rule action", depth=depth)
        return {"type": "escalate", "ok": bool(result), "transition": result}
    if kind in ("siren", "lights"):
        return _execute_physical_action(conn, services, site, event, action, now, depth=depth)
    if kind == "notify":
        return _execute_notify_action(conn, services, site, event, action, now, depth=depth)
    return {"type": kind, "ok": False, "error": "unsupported action"}


def _execute_physical_action(conn, services: Any, site: dict[str, Any], event: dict[str, Any],
                             action: dict[str, Any], now: int, *, depth: int) -> dict[str, Any]:
    all_devices = store.get_devices(conn)
    results = []
    if action["type"] == "siren":
        pattern = action.get("pattern", "pulse")
        command = {"on": "siren_on", "off": "siren_off", "pulse": "siren_pulse"}[pattern]
        targets = _target_devices(all_devices, "siren", action.get("device"), action.get("devices"))
        duration = action.get("duration_seconds") or site["defaults"].get("siren_pulse_seconds", 30)
        for device in targets:
            results.append(execute_device_logged(
                conn, services, device, command, now, actor="rules", incident_id=event.get("incident_id"),
                depth=depth, duration_seconds=duration if command == "siren_pulse" else None,
            ))
    else:
        command = "light_on" if action.get("state", "on") == "on" else "light_off"
        targets = _target_devices(all_devices, "light", action.get("device"), action.get("devices"))
        for device in targets:
            results.append(execute_device_logged(
                conn, services, device, command, now, actor="rules", incident_id=event.get("incident_id"),
                depth=depth, brightness=action.get("brightness"),
            ))
    if not targets:
        return {"type": action["type"], "ok": True, "skipped": True, "reason": "no matching devices", "devices": []}
    return {"type": action["type"], "ok": all(item.get("ok") for item in results), "devices": results}


def _target_devices(all_devices: list[dict[str, Any]], kind: str, single: str | None,
                    many: list[str] | None) -> list[dict[str, Any]]:
    wanted: list[str] = []
    if single:
        wanted.append(single)
    if many:
        wanted.extend(many)
    if wanted:
        return [d for d in all_devices if d["device_id"] in wanted and d["kind"] == kind]
    return [d for d in all_devices if d["kind"] == kind]


def _execute_notify_action(conn, services: Any, site: dict[str, Any], event: dict[str, Any],
                           action: dict[str, Any], now: int, *, depth: int) -> dict[str, Any]:
    recipients = _notify_recipients(conn, site, action)
    context = _event_context(site, event, now)
    title = notify.render_template(str(action.get("title") or f"Home security: {event.get('kind')}"), context)
    message = notify.render_template(
        str(action.get("message") or _default_alert_message(site, event)), context
    )
    priority = action.get("priority") or _priority_for_event(event)
    payload = {
        "source": "eva-home-security", "version": 1, "site": site["name"],
        "event_kind": event.get("kind"), "event_id": event.get("id"),
        "incident_id": event.get("incident_id"), "severity": event.get("severity"),
        "alarm_type": (event.get("data") or {}).get("alarm_type"),
        "zone": event.get("zone_id"), "sensor": event.get("sensor_id"),
        "title": title, "message": message, "priority": str(priority), "ts": timeutil.iso(now),
        "tags": "rotating_light,warning" if event.get("kind") in ("alarm", "escalating", "panic", "duress_disarm") else "warning",
    }
    if not recipients:
        return {"type": "notify", "ok": True, "skipped": True, "reason": "no notifiers configured", "deliveries": []}
    deliveries = []
    for recipient in recipients:
        if recipient.get("kind") == "contact":
            response = notify.send_contact_webhook(services, recipient.get("contact") or {"id": recipient["id"]}, payload)
        else:
            response = notify.send_notifier(services, recipient, payload)
        ok = bool(response.get("ok"))
        summary = (
            f"Notification to {response.get('notifier_id')} ({response.get('kind')}) sent"
            + (f" — HTTP {response.get('status')}" if response.get("status") else "")
            if ok else
            f"Notification to {response.get('notifier_id')} ({response.get('kind')}) failed: {response.get('error') or 'unknown error'}"
        )
        emit(
            conn, services, now, "notify_sent" if ok else "notify_failed", summary,
            severity="info" if ok else "warning", zone_id=event.get("zone_id"),
            sensor_id=event.get("sensor_id"), incident_id=event.get("incident_id"),
            actor="rules", data={
                "notifier_id": response.get("notifier_id"), "notifier_kind": response.get("kind"),
                "status": response.get("status"), "ok": ok, "event_id": event.get("id"),
            },
            run_rules=False, depth=depth + 1,
        )
        deliveries.append({"notifier_id": response.get("notifier_id"), "kind": response.get("kind"),
                           "ok": ok, "status": response.get("status"), "error": response.get("error")})
    return {
        "type": "notify", "ok": all(item["ok"] for item in deliveries),
        "deliveries": deliveries, "title": title,
    }


# ── devices ──────────────────────────────────────────────────────────────────


def execute_device_logged(
    conn, services: Any, device: dict[str, Any], command: str, now: int, *,
    actor: str = "system", incident_id: str | None = None, depth: int = 0,
    brightness: int | None = None, duration_seconds: int | None = None, run_rules: bool = False,
) -> dict[str, Any]:
    """Execute a device command, append an event even on failure, and return the result."""
    try:
        result = device_driver.execute(
            conn, services, device, command, now, brightness=brightness, duration_seconds=duration_seconds
        )
    except HomeSecurityError as exc:
        emit(
            conn, services, now, "device_command", f"{device['device_id']} {command} failed: {exc.message}",
            severity="error", zone_id=device.get("zone_id"), sensor_id=None, incident_id=incident_id,
            actor=actor, data={"device_id": device["device_id"], "command": command, "ok": False,
                               "reason": exc.reason, "simulated": device.get("driver") == "simulated"},
            run_rules=run_rules, depth=depth + 1,
        )
        return {"ok": False, "device_id": device["device_id"], "device_kind": device["kind"],
                "command": command, "error": exc.message, "reason": exc.reason,
                "simulated": device.get("driver") == "simulated"}
    ok = bool(result.get("ok"))
    state_label = result.get("state") or "unknown"
    if result.get("simulated"):
        summary = f"{device['device_id']}: {command} -> {state_label} (simulated)."
    elif ok:
        summary = f"{device['device_id']}: {command} accepted by device webhook (HTTP {result.get('remote_status')})."
    else:
        summary = f"{device['device_id']}: {command} webhook failed — {result.get('error') or 'no response'}."
    emit(
        conn, services, now, "device_command", summary,
        severity="info" if ok else "warning", zone_id=device.get("zone_id"), incident_id=incident_id,
        actor=actor, data={
            "device_id": device["device_id"], "device_kind": device["kind"], "command": command,
            "driver": result.get("driver"), "previous_state": result.get("previous_state"),
            "state": state_label, "ok": ok, "simulated": bool(result.get("simulated")),
            "remote_status": result.get("remote_status"), "pulse_until": result.get("pulse_until"),
        },
        run_rules=run_rules, depth=depth + 1,
    )
    return result


# ── incidents ────────────────────────────────────────────────────────────────


def _recommended_service(alarm_type: str, sensor_type: str | None) -> str:
    if alarm_type == "intrusion" or alarm_type == "panic" or alarm_type == "duress":
        return "police"
    if alarm_type == "life_safety":
        if sensor_type in ("co",):
            return "medical"
        if sensor_type in ("water", "freeze"):
            return "primary"
        return "fire"
    return "primary"


def _new_incident_id(conn, now: int) -> str:
    stamp = datetime.fromtimestamp(int(now), tz=timezone.utc).strftime("%Y%m%d-%H%M%S")
    for _ in range(20):
        candidate = f"inc-{stamp}-{pysecrets.token_hex(2)}"
        if store.get_incident_row(conn, candidate) is None:
            return candidate
    return f"inc-{stamp}-{pysecrets.token_hex(4)}"


def open_incident(
    conn, site: dict[str, Any], now: int, *,
    incident_type: str, severity: str, title: str, summary: str,
    trigger_event_id: int | None = None, sensor_id: str | None = None,
    zone_id: str | None = None, alarm_type: str | None = None,
    resolution: str | None = None,
) -> str:
    """Insert an incident row with a fresh one-time human confirmation token."""
    incident_id = _new_incident_id(conn, now)
    token = "CONFIRM-" + pysecrets.token_hex(4).upper()
    sensor = store.get_sensor(conn, sensor_id)
    service = _recommended_service(alarm_type or incident_type, sensor["type"] if sensor else None)
    service_number = str(site["dial_plan"].get(service) or site["dial_number"])
    metadata = {"service_number": service_number, "service": service}
    conn.execute(
        """INSERT INTO incidents(
            incident_id, type, status, severity, title, summary, opened_at, updated_at, closed_at,
            trigger_event_id, trigger_sensor, trigger_zone, alarm_type, authority_token,
            authority_confirmed_at, authority_confirmed_by, authority_dial, authority_service,
            authority_service_number, authority_status, resolution, metadata_json
        ) VALUES(?, ?, 'open', ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, 'not_confirmed', ?, ?)""",
        (
            incident_id, incident_type, severity, title, summary, int(now), int(now),
            trigger_event_id, sensor_id, zone_id, alarm_type or incident_type, token,
            site["dial_number"], service, service_number, resolution, json.dumps(metadata),
        ),
    )
    return incident_id


def _incident_title(site: dict[str, Any], alarm_type: str, sensor: dict[str, Any] | None,
                    zone: dict[str, Any] | None) -> str:
    label = {
        "intrusion": "Intrusion alarm", "life_safety": "Life-safety alarm",
        "panic": "Panic alarm", "duress": "Silent duress alarm", "manual": "Manual incident",
    }.get(alarm_type, f"{alarm_type.replace('_', ' ').title()} alarm")
    where = ""
    if sensor and zone:
        where = f" — {sensor['name']} in {zone['name']}"
    elif sensor:
        where = f" — {sensor['name']}"
    elif zone:
        where = f" — {zone['name']}"
    return f"{label} at {site['name']}{where}"


def _add_evidence_for_event(conn, incident_id: str | None, now: int, event: dict[str, Any]) -> None:
    if not incident_id:
        return
    store.add_evidence(
        conn, incident_id, now, "event", f"Event #{event['id']}: {event['summary']}",
        ref_id=event["id"], sensor_id=event.get("sensor_id"), zone_id=event.get("zone_id"),
        payload={"kind": event.get("kind"), "severity": event.get("severity"),
                 "data": event.get("data") or {}},
    )


def _trigger_alarm(
    conn, services: Any, now: int, *, alarm_type: str, zone_id: str | None = None,
    sensor_id: str | None = None, trigger_event_id: int | None = None,
    actor: str = "system", summary: str | None = None, depth: int = 0,
) -> dict[str, Any]:
    """Enter the alarm state, open an incident and emit the alarm event (rules fire)."""
    site = require_site(conn)
    st = store.get_state(conn)
    if st["state"] in ACTIVE_ALARM_STATES:
        inc_id = st.get("incident_id")
        sensor = store.get_sensor(conn, sensor_id)
        if inc_id and sensor:
            store.add_evidence(
                conn, inc_id, now, "sensor_snapshot", f"Additional trigger: {sensor['name']} ({sensor_id}).",
                sensor_id=sensor_id, zone_id=zone_id or sensor["zone_id"], payload=_sensor_snapshot(sensor),
            )
        return {"already_in_alarm": True, "incident_id": inc_id, "state": st["state"], "rules": []}
    previous_state = st["state"]
    mode = "disarmed" if previous_state in ("idle", "resolved") else st["mode"]
    sensor = store.get_sensor(conn, sensor_id)
    zone = store.get_zone(conn, zone_id) or (store.get_zone(conn, sensor["zone_id"]) if sensor else None)
    if zone and not zone_id:
        zone_id = zone["zone_id"]
    if sensor and not zone_id:
        zone_id = sensor["zone_id"]
    defaults = site["defaults"]
    if alarm_type in ("life_safety", "panic"):
        delay = int(defaults.get("life_safety_escalation_delay", 0))
    else:
        delay = int(defaults.get("escalation_delay", 30))
    severity = "critical" if alarm_type in ("life_safety", "panic") else "error"
    title = _incident_title(site, alarm_type, sensor, zone)
    incident_id = open_incident(
        conn, site, now, incident_type=alarm_type, severity=severity, title=title,
        summary=summary or title, trigger_event_id=trigger_event_id, sensor_id=sensor_id,
        zone_id=zone_id, alarm_type=alarm_type,
    )
    store.update_state(
        conn, now, state="alarm", mode=mode, alarm_type=alarm_type, severity=severity,
        trigger_sensor=sensor_id, trigger_zone=zone_id, exit_deadline=None, entry_deadline=None,
        alarm_at=now, escalation_due_at=now + max(0, delay), acknowledged_at=None, resolved_at=None,
        incident_id=incident_id,
    )
    if sensor:
        store.add_evidence(
            conn, incident_id, now, "sensor_snapshot",
            f"Triggering sensor {sensor['name']} ({sensor_id}) state={sensor['state']}.",
            sensor_id=sensor_id, zone_id=zone_id, payload=_sensor_snapshot(sensor),
        )
    if trigger_event_id is not None:
        trigger_event = store.get_event(conn, int(trigger_event_id))
        if trigger_event:
            store.add_evidence(
                conn, incident_id, now, "trigger_event", f"Triggering event #{trigger_event['id']}: {trigger_event['summary']}",
                ref_id=trigger_event["id"], sensor_id=trigger_event.get("sensor_id"),
                zone_id=trigger_event.get("zone_id"),
                payload={"kind": trigger_event.get("kind"), "severity": trigger_event.get("severity"),
                         "data": trigger_event.get("data") or {}},
            )
    data = {
        "alarm_type": alarm_type,
        "life_safety": alarm_type in ("life_safety", "panic"),
        "priority": "life_safety" if alarm_type in ("life_safety", "panic") else "intrusion",
        "sensor_type": sensor["type"] if sensor else None,
        "previous_state": previous_state,
        "escalation_delay_seconds": max(0, delay),
        "escalation_due_at": now + max(0, delay),
    }
    out = emit(
        conn, services, now, "alarm", summary or title, severity=severity, zone_id=zone_id,
        sensor_id=sensor_id, incident_id=incident_id, actor=actor, data=data, depth=depth,
    )
    return {
        "already_in_alarm": False, "incident_id": incident_id, "event_id": out["event"]["id"],
        "state": store.get_state(conn)["state"], "rules": out["rules"],
    }


def _go_escalating(conn, services: Any, now: int, *, actor: str = "system",
                   reason: str | None = None, depth: int = 0) -> dict[str, Any] | None:
    """Move alarm -> escalating once the escalation timer is due."""
    site = require_site(conn)
    st = store.get_state(conn)
    if st["state"] != "alarm":
        return None
    incident_id = st.get("incident_id")
    store.update_state(conn, now, state="escalating", escalation_due_at=st.get("escalation_due_at") or now)
    if incident_id:
        conn.execute(
            "UPDATE incidents SET status = 'escalating', updated_at = ? WHERE incident_id = ?",
            (int(now), incident_id),
        )
    out = emit(
        conn, services, now, "escalating",
        f"Alarm at {site['name']} escalated without acknowledgement.",
        severity="critical", zone_id=st.get("trigger_zone"), sensor_id=st.get("trigger_sensor"),
        incident_id=incident_id, actor=actor,
        data={"reason": reason or "escalation timer elapsed", "alarm_type": st.get("alarm_type"),
              "escalation_due_at": st.get("escalation_due_at")},
        depth=depth,
    )
    return {"incident_id": incident_id, "event_id": out["event"]["id"], "state": "escalating"}


# ── tick / evaluate ──────────────────────────────────────────────────────────


def tick(conn, services: Any, now: int) -> list[dict[str, Any]]:
    """Advance timers due at *now* and return the transitions that occurred."""
    site = require_site(conn)
    changes: list[dict[str, Any]] = []
    st = store.get_state(conn)

    # resolved -> idle (a completed alarm returns to the ready state).
    if st["state"] == "resolved":
        old_incident = st.get("incident_id")
        store.update_state(
            conn, now, state="idle", mode="disarmed", alarm_type=None, severity="info",
            trigger_sensor=None, trigger_zone=None, exit_deadline=None, entry_deadline=None,
            alarm_at=None, escalation_due_at=None, acknowledged_at=None, resolved_at=None,
            incident_id=None,
        )
        out = emit(
            conn, services, now, "system_reset", "Alarm resolved; system returned to idle.",
            severity="info", incident_id=old_incident, actor="system", run_rules=False,
        )
        changes.append({"transition": "resolved->idle", "event_id": out["event"]["id"]})
        st = store.get_state(conn)

    # Exit delay expiry: arm only if no protected sensor is open, else fail safe.
    if st["state"] == "exit_pending" and st.get("exit_deadline") is not None and int(now) >= int(st["exit_deadline"]):
        open_sensors = _open_sensors_for_mode(conn, st["mode"])
        if open_sensors:
            first = open_sensors[0]
            store.update_state(
                conn, now, state="idle", mode="disarmed", exit_deadline=None,
                alarm_type=None, trigger_sensor=None, trigger_zone=None, incident_id=None,
            )
            out = emit(
                conn, services, now, "arm_failed",
                f"Arming failed: {first['name']} ({first['sensor_id']}) is still open at the end of the exit delay.",
                severity="warning", zone_id=first["zone_id"], sensor_id=first["sensor_id"],
                actor="system", data={"open_sensors": [s["sensor_id"] for s in open_sensors],
                                      "target_mode": st["mode"]},
            )
            changes.append({"transition": "exit_pending->idle", "reason": "zone_open", "event_id": out["event"]["id"]})
        else:
            mode = st["mode"]
            store.update_state(
                conn, now, state="armed", exit_deadline=None, last_armed_mode=mode,
                alarm_type=None, severity="info", trigger_sensor=None, trigger_zone=None,
            )
            out = emit(
                conn, services, now, "armed", f"System armed in {mode} mode.",
                severity="info", actor="system", data={"mode": mode},
            )
            changes.append({"transition": "exit_pending->armed", "event_id": out["event"]["id"]})
        st = store.get_state(conn)

    # Armed: catch any active protected sensor the stream has not already reported.
    if st["state"] == "armed":
        active_now = _open_sensors_for_mode(conn, st["mode"])
        if active_now:
            sensor = active_now[0]
            trigger = _intrusion_from_sensor(conn, services, now, sensor, trigger_event_id=None, actor="system", depth=0)
            changes.append({"transition": "armed->" + str(trigger.get("state")), "sensor_id": sensor["sensor_id"],
                            "event_id": trigger.get("event_id"), "incident_id": trigger.get("incident_id")})
            st = store.get_state(conn)

    # Entry delay expiry: alarm if the system was not disarmed in time.
    if st["state"] == "entry_pending" and st.get("entry_deadline") is not None and int(now) >= int(st["entry_deadline"]):
        delay_event = conn.execute(
            "SELECT event_id FROM events WHERE kind = 'entry_delay_started' AND sensor_id = ? ORDER BY event_id DESC LIMIT 1",
            (st.get("trigger_sensor"),),
        ).fetchone()
        result = _trigger_alarm(
            conn, services, now, alarm_type="intrusion", zone_id=st.get("trigger_zone"),
            sensor_id=st.get("trigger_sensor"), actor="system",
            trigger_event_id=int(delay_event["event_id"]) if delay_event else None,
            summary="Entry delay expired without a valid disarm code; intrusion alarm activated.",
        )
        changes.append({"transition": "entry_pending->alarm", "event_id": result.get("event_id"),
                        "incident_id": result.get("incident_id")})
        st = store.get_state(conn)

    # Escalation timer: alarm -> escalating.
    if st["state"] == "alarm" and st.get("escalation_due_at") is not None and int(now) >= int(st["escalation_due_at"]):
        result = _go_escalating(conn, services, now, actor="system")
        if result:
            changes.append({"transition": "alarm->escalating", "event_id": result.get("event_id"),
                            "incident_id": result.get("incident_id")})
            st = store.get_state(conn)

    # Siren pulse auto-off.
    for expired in device_driver.expire_pulses(conn, now):
        summary = (
            f"{expired['device_id']}: pulse duration elapsed -> off (simulated)."
            if expired.get("simulated") else
            f"{expired['device_id']}: pulse window elapsed -> local state off (no webhook sent)."
        )
        out = emit(
            conn, services, now, "device_command", summary,
            severity="info", incident_id=st.get("incident_id"), actor="system",
            data={"device_id": expired["device_id"], "command": "siren_off", "state": "off",
                  "previous_state": "pulsing", "simulated": bool(expired.get("simulated")),
                  "automatic": True},
            run_rules=False,
        )
        changes.append({"transition": f"siren:{expired['device_id']}->off", "event_id": out["event"]["id"]})
    return changes


def evaluate(conn, services: Any, now: int) -> dict[str, Any]:
    """Public tick: evaluate all due timers and return changes plus state."""
    changes = tick(conn, services, now)
    return {"now": timeutil.iso(now), "changes": changes, "state": state_public(conn, now)}


# ── sensor ingestion ─────────────────────────────────────────────────────────


def _current_incident_id(conn, st: dict[str, Any]) -> str | None:
    if st["state"] in ACTIVE_ALARM_STATES or st.get("alarm_type") == "duress":
        return st.get("incident_id")
    return None


def _intrusion_from_sensor(conn, services: Any, now: int, sensor: dict[str, Any], *,
                           trigger_event_id: int | None, actor: str, depth: int = 0) -> dict[str, Any]:
    """Start entry delay or alarm for an active intrusion sensor."""
    site = require_site(conn)
    st = store.get_state(conn)
    delay = int(sensor.get("entry_delay") or 0)
    if delay > 0:
        store.update_state(
            conn, now, state="entry_pending", entry_deadline=now + delay,
            trigger_sensor=sensor["sensor_id"], trigger_zone=sensor["zone_id"], severity="warning",
        )
        out = emit(
            conn, services, now, "entry_delay_started",
            f"Entry delay started ({delay}s): {sensor['name']} ({sensor['sensor_id']}) in {sensor['zone_id']}.",
            severity="warning", zone_id=sensor["zone_id"], sensor_id=sensor["sensor_id"],
            actor=actor, data={"entry_delay": delay, "entry_deadline": now + delay,
                               "sensor_type": sensor["type"], "life_safety": False,
                               "trigger_event_id": trigger_event_id},
            depth=depth,
        )
        return {"state": "entry_pending", "entry_deadline": timeutil.iso(now + delay),
                "event_id": out["event"]["id"], "rules": out["rules"]}
    result = _trigger_alarm(
        conn, services, now, alarm_type="intrusion", zone_id=sensor["zone_id"],
        sensor_id=sensor["sensor_id"], trigger_event_id=trigger_event_id, actor=actor,
        summary=f"Intrusion alarm: {sensor['name']} ({sensor['sensor_id']}) tripped in {sensor['zone_id']}.",
        depth=depth,
    )
    result["state"] = store.get_state(conn)["state"]
    return result


def ingest_sensor(
    conn, services: Any, now: int, sensor_id: str, *, status: str | None = None,
    online: bool | None = None, tamper: bool | None = None, battery: int | None = None,
    note: str | None = None, actor: str = "sensor", depth: int = 0,
) -> dict[str, Any]:
    """Apply a sensor report, append events and drive the alarm state machine."""
    site = require_site(conn)
    tick(conn, services, now)
    sensor = store.get_sensor(conn, sensor_id)
    if sensor is None:
        raise HomeSecurityError(f"Unknown sensor {sensor_id!r}.", "unknown_sensor", sensor=str(sensor_id)[:60])
    if status is not None:
        status = str(status).strip().lower()
        if status not in ("open", "closed", "tripped", "clear"):
            raise HomeSecurityError("status must be open, closed, tripped or clear.", "invalid_input", field="status")
    if battery is not None:
        if isinstance(battery, bool) or not isinstance(battery, int) or not 0 <= battery <= 100:
            raise HomeSecurityError("battery must be an integer 0-100.", "invalid_input", field="battery")

    changed: list[dict[str, Any]] = []
    active_event_id: int | None = None
    active_changed = False
    st_before = store.get_state(conn)
    raw_incident = _current_incident_id(conn, st_before)

    if status is not None:
        new_active = status in ("open", "tripped")
        if status != sensor["state"] or new_active != bool(sensor["active"]):
            old_state = sensor["state"]
            conn.execute(
                "UPDATE sensors SET state = ?, active = ?, last_change = ?, last_seen = ? WHERE sensor_id = ?",
                (status, int(new_active), int(now), int(now), sensor_id),
            )
            kind = f"sensor_{status}"
            severity = "critical" if (sensor["life_safety"] and new_active) else ("warning" if new_active else "info")
            summary = f"{sensor['name']} ({sensor_id}) {status} in zone {sensor['zone_id']}."
            data = {
                "sensor_type": sensor["type"], "life_safety": bool(sensor["life_safety"]),
                "previous_state": old_state, "state": status, "active": new_active,
                "entry_delay": sensor["entry_delay"], "pets": bool(sensor["pets"]),
                "note": note,
            }
            out = emit(
                conn, services, now, kind, summary, severity=severity, zone_id=sensor["zone_id"],
                sensor_id=sensor_id, incident_id=raw_incident, actor=actor, data=data, depth=depth,
            )
            changed.append(out["event"])
            if new_active:
                active_changed = True
                active_event_id = out["event"]["id"]
        else:
            conn.execute("UPDATE sensors SET last_seen = ? WHERE sensor_id = ?", (int(now), sensor_id))

    # Online/offline supervision flag.
    if online is not None and bool(online) != bool(sensor["online"]):
        new_online = bool(online)
        conn.execute(
            "UPDATE sensors SET online = ?, last_seen = ? WHERE sensor_id = ?",
            (int(new_online), int(now), sensor_id),
        )
        kind = "sensor_online" if new_online else "sensor_offline"
        out = emit(
            conn, services, now, kind,
            f"{sensor['name']} ({sensor_id}) {'online' if new_online else 'offline'} in zone {sensor['zone_id']}.",
            severity="info" if new_online else "warning", zone_id=sensor["zone_id"],
            sensor_id=sensor_id, incident_id=raw_incident, actor=actor,
            data={"sensor_type": sensor["type"], "life_safety": bool(sensor["life_safety"]),
                  "online": new_online, "note": note},
            depth=depth,
        )
        changed.append(out["event"])
        if not new_online and raw_incident:
            sensor_now = store.get_sensor(conn, sensor_id)
            if sensor_now:
                store.add_evidence(conn, raw_incident, now, "sensor_snapshot",
                                   f"Sensor {sensor['name']} went offline during the incident.",
                                   sensor_id=sensor_id, zone_id=sensor["zone_id"], payload=_sensor_snapshot(sensor_now))

    # Tamper flag.
    if tamper is not None and bool(tamper) != bool(sensor["tamper"]):
        new_tamper = bool(tamper)
        conn.execute(
            "UPDATE sensors SET tamper = ?, last_seen = ? WHERE sensor_id = ?",
            (int(new_tamper), int(now), sensor_id),
        )
        kind = "sensor_tamper" if new_tamper else "sensor_tamper_cleared"
        out = emit(
            conn, services, now, kind,
            f"{sensor['name']} ({sensor_id}) tamper {'detected' if new_tamper else 'cleared'}.",
            severity="warning" if new_tamper else "info", zone_id=sensor["zone_id"],
            sensor_id=sensor_id, incident_id=raw_incident, actor=actor,
            data={"sensor_type": sensor["type"], "life_safety": bool(sensor["life_safety"]),
                  "tamper": new_tamper, "note": note},
            depth=depth,
        )
        changed.append(out["event"])
        if new_tamper and raw_incident:
            sensor_now = store.get_sensor(conn, sensor_id)
            if sensor_now:
                store.add_evidence(conn, raw_incident, now, "sensor_snapshot",
                                   f"Tamper detected on {sensor['name']} during the incident.",
                                   sensor_id=sensor_id, zone_id=sensor["zone_id"], payload=_sensor_snapshot(sensor_now))

    # Battery level: low battery gets its own trigger kind for alert rules.
    if battery is not None and (sensor.get("battery") != battery):
        conn.execute(
            "UPDATE sensors SET battery = ?, last_seen = ? WHERE sensor_id = ?",
            (int(battery), int(now), sensor_id),
        )
        low = battery <= 20
        kind = "battery_low" if low else "sensor_battery"
        out = emit(
            conn, services, now, kind,
            f"{sensor['name']} ({sensor_id}) battery {battery}%" + (" — low." if low else "."),
            severity="warning" if low else "info", zone_id=sensor["zone_id"],
            sensor_id=sensor_id, incident_id=raw_incident, actor=actor,
            data={"sensor_type": sensor["type"], "life_safety": bool(sensor["life_safety"]),
                  "battery": battery, "low": low, "note": note},
            depth=depth,
        )
        changed.append(out["event"])

    conn.execute("UPDATE sensors SET last_seen = ? WHERE sensor_id = ?", (int(now), sensor_id))
    sensor = store.get_sensor(conn, sensor_id)
    assert sensor is not None

    trigger_result: dict[str, Any] | None = None
    if active_changed and sensor["enabled"]:
        st = store.get_state(conn)
        if sensor["life_safety"]:
            if st["state"] in ACTIVE_ALARM_STATES:
                if raw_incident:
                    store.add_evidence(conn, raw_incident, now, "sensor_snapshot",
                                       f"Life-safety sensor {sensor['name']} active during the incident.",
                                       sensor_id=sensor_id, zone_id=sensor["zone_id"],
                                       payload=_sensor_snapshot(sensor))
                trigger_result = {"state": st["state"], "already_in_alarm": True, "incident_id": st.get("incident_id")}
            else:
                trigger_result = _trigger_alarm(
                    conn, services, now, alarm_type="life_safety", zone_id=sensor["zone_id"],
                    sensor_id=sensor_id, trigger_event_id=active_event_id, actor=actor,
                    summary=f"Life-safety alarm: {sensor['name']} ({sensor_id}) tripped ({sensor['type']}).",
                    depth=depth,
                )
                trigger_result["state"] = store.get_state(conn)["state"]
        elif st["state"] == "armed" and st["mode"] in sensor["modes"]:
            trigger_result = _intrusion_from_sensor(
                conn, services, now, sensor, trigger_event_id=active_event_id, actor=actor, depth=depth
            )
        elif st["state"] == "entry_pending" and st["mode"] in sensor["modes"]:
            if int(sensor["entry_delay"]) == 0:
                # Interior motion during an entry delay is an immediate alarm.
                trigger_result = _trigger_alarm(
                    conn, services, now, alarm_type="intrusion", zone_id=sensor["zone_id"],
                    sensor_id=sensor_id, trigger_event_id=active_event_id, actor=actor,
                    summary=f"Intrusion alarm: immediate sensor {sensor['name']} tripped during entry delay.",
                    depth=depth,
                )
                trigger_result["state"] = store.get_state(conn)["state"]
            else:
                trigger_result = {"state": "entry_pending", "already_pending": True,
                                  "entry_deadline": timeutil.iso(st.get("entry_deadline"))}
        elif st["state"] in ACTIVE_ALARM_STATES and raw_incident:
            store.add_evidence(conn, raw_incident, now, "sensor_snapshot",
                               f"Additional active sensor {sensor['name']} during the incident.",
                               sensor_id=sensor_id, zone_id=sensor["zone_id"], payload=_sensor_snapshot(sensor))

    st_after = store.get_state(conn)
    incident_after = st_after.get("incident_id") if st_after["state"] in ACTIVE_ALARM_STATES or st_after.get("alarm_type") == "duress" else None
    return {
        "sensor": sensor_public(
            sensor, current_mode=st_after.get("mode"), now=now,
            supervision_seconds=int(site["defaults"].get("supervision_seconds", 0)),
        ),
        "changed": [
            {"id": ev["id"], "kind": ev["kind"], "summary": ev["summary"], "severity": ev["severity"]}
            for ev in changed
        ],
        "triggered": trigger_result is not None,
        "trigger": trigger_result,
        "state": state_public(conn, now),
        "incident_id": incident_after,
    }


# ── arm / disarm / panic ─────────────────────────────────────────────────────


def arm(conn, services: Any, now: int, mode: str, *, code: str | None = None,
        actor: str = "operator", depth: int = 0) -> dict[str, Any]:
    """Arm in away/home/night/vacation, honouring exit delay and open-zone checks."""
    site = require_site(conn)
    tick(conn, services, now)
    mode = str(mode or "").strip().lower()
    if mode not in ARM_MODES:
        raise HomeSecurityError(f"mode must be one of: {', '.join(ARM_MODES)}.", "invalid_input", field="mode")
    if code is not None:
        user, cred = security.authenticate(conn, code, now)
        if cred["duress"]:
            raise HomeSecurityError("A duress code cannot arm the system.", "forbidden_role", role=user["role"])
        if user["role"] == "guest":
            emit(conn, services, now, "arm_blocked", f"Guest user {user['user_id']} is not allowed to arm.",
                 severity="warning", actor=f"user:{user['user_id']}", data={"role": "guest", "mode": mode}, run_rules=False)
            raise HomeSecurityError("Guest codes cannot arm the system.", "forbidden_role", role="guest")
        actor = f"user:{user['user_id']}"
    st = store.get_state(conn)
    if st["state"] != "idle":
        raise HomeSecurityError(
            f"Cannot arm while the system is {st['state']}. Disarm or resolve the current state first.",
            "invalid_state", state=st["state"], current_mode=st["mode"],
        )
    open_sensors = _open_sensors_for_mode(conn, mode)
    if open_sensors:
        first = open_sensors[0]
        emit(
            conn, services, now, "arm_blocked",
            f"Arming blocked: {len(open_sensors)} protected sensor(s) open; first is {first['name']} ({first['sensor_id']}).",
            severity="warning", zone_id=first["zone_id"], sensor_id=first["sensor_id"], actor=actor,
            data={"mode": mode, "open_sensors": [s["sensor_id"] for s in open_sensors]}, run_rules=False,
        )
        raise HomeSecurityError(
            f"Cannot arm: {first['name']} ({first['sensor_id']}) is open in zone {first['zone_id']}.",
            "zone_open", sensor_id=first["sensor_id"], zone_id=first["zone_id"], open_count=len(open_sensors),
        )
    exit_delay = _arm_exit_delay(conn, site, mode)
    if exit_delay > 0:
        store.update_state(
            conn, now, state="exit_pending", mode=mode, alarm_type=None, severity="info",
            trigger_sensor=None, trigger_zone=None, exit_deadline=now + exit_delay,
            entry_deadline=None, alarm_at=None, escalation_due_at=None, acknowledged_at=None,
            resolved_at=None, incident_id=None,
        )
        out = emit(
            conn, services, now, "arming_started",
            f"Arming in {mode} mode; exit delay {exit_delay}s.",
            severity="info", actor=actor, data={"mode": mode, "exit_delay": exit_delay,
                                               "exit_deadline": now + exit_delay},
            depth=depth,
        )
        result = {"armed": False, "state": "exit_pending", "mode": mode, "exit_delay": exit_delay,
                  "exit_deadline": timeutil.iso(now + exit_delay), "event_id": out["event"]["id"]}
    else:
        store.update_state(
            conn, now, state="armed", mode=mode, alarm_type=None, severity="info",
            trigger_sensor=None, trigger_zone=None, exit_deadline=None, entry_deadline=None,
            alarm_at=None, escalation_due_at=None, acknowledged_at=None, resolved_at=None,
            incident_id=None, last_armed_mode=mode,
        )
        out = emit(
            conn, services, now, "armed", f"System armed in {mode} mode.",
            severity="info", actor=actor, data={"mode": mode, "exit_delay": 0}, depth=depth,
        )
        result = {"armed": True, "state": "armed", "mode": mode, "exit_delay": 0,
                  "event_id": out["event"]["id"]}
    result.update({"rules": out["rules"], "state_detail": state_public(conn, now)})
    return result


def _resolve_active_incident(conn, now: int, incident_id: str | None, resolution: str) -> None:
    if not incident_id:
        return
    conn.execute(
        """UPDATE incidents SET status = 'resolved', updated_at = ?, closed_at = ?, resolution = ?
           WHERE incident_id = ? AND status NOT IN ('closed')""",
        (int(now), int(now), resolution, incident_id),
    )


def _system_disarm(conn, services: Any, now: int, actor: str, *, depth: int = 0) -> dict[str, Any]:
    """Disarm without a code (schedule or resolved cleanup)."""
    st = store.get_state(conn)
    previous_state = st["state"]
    previous_mode = st["mode"]
    update: dict[str, Any] = {
        "state": "idle", "mode": "disarmed", "alarm_type": None, "severity": "info",
        "trigger_sensor": None, "trigger_zone": None, "exit_deadline": None,
        "entry_deadline": None, "alarm_at": None, "escalation_due_at": None,
        "acknowledged_at": None, "resolved_at": None, "incident_id": None,
    }
    if previous_state in ACTIVE_ALARM_STATES:
        update["state"] = "resolved"
        update["resolved_at"] = now
    store.update_state(conn, now, **update)
    incident_id = st.get("incident_id")
    if previous_state in ACTIVE_ALARM_STATES:
        _resolve_active_incident(conn, now, incident_id, f"resolved by {actor}")
        out = emit(conn, services, now, "alarm_resolved",
                   f"Alarm resolved by {actor}; system disarmed.", severity="info",
                   incident_id=incident_id, actor=actor, depth=depth)
    else:
        out = emit(conn, services, now, "disarm",
                   f"System disarmed by {actor} from {previous_state}/{previous_mode}.",
                   severity="info", actor=actor, data={"previous_state": previous_state,
                                                       "previous_mode": previous_mode},
                   depth=depth)
    return {"disarmed": True, "state": store.get_state(conn)["state"], "event_id": out["event"]["id"]}


def _duress_disarm(conn, services: Any, now: int, user: dict[str, Any], actor: str,
                   depth: int = 0) -> dict[str, Any]:
    site = require_site(conn)
    st = store.get_state(conn)
    previous_state = st["state"]
    old_incident = st.get("incident_id")
    if old_incident and previous_state in ACTIVE_ALARM_STATES:
        _resolve_active_incident(conn, now, old_incident, "replaced by silent duress incident")
        emit(conn, services, now, "alarm_resolved",
             "Prior alarm resolved when a duress code was entered.", severity="info",
             incident_id=old_incident, actor=actor, run_rules=False)
    title = f"Silent duress alarm at {site['name']}"
    summary = f"Duress code entered by {user['name']} ({user['user_id']}); system disarmed silently."
    incident_id = open_incident(
        conn, site, now, incident_type="duress", severity="critical", title=title, summary=summary,
        alarm_type="duress",
    )
    store.update_state(
        conn, now, state="idle", mode="disarmed", alarm_type="duress", severity="critical",
        trigger_sensor=None, trigger_zone=None, exit_deadline=None, entry_deadline=None,
        alarm_at=now, escalation_due_at=None, acknowledged_at=None, resolved_at=None,
        incident_id=incident_id,
    )
    store.add_evidence(conn, incident_id, now, "note", summary,
                       payload={"user_id": user["user_id"], "previous_state": previous_state})
    out = emit(
        conn, services, now, "duress_disarm", summary, severity="critical", incident_id=incident_id,
        actor=actor, data={"silent": True, "user_id": user["user_id"], "previous_state": previous_state},
        depth=depth,
    )
    return {
        "disarmed": True, "duress": True, "silent": True, "incident_id": incident_id,
        "event_id": out["event"]["id"], "state": store.get_state(conn)["state"],
        "state_detail": state_public(conn, now), "rules": out["rules"],
    }


def disarm(conn, services: Any, now: int, code: str, *, actor: str = "keypad",
           depth: int = 0) -> dict[str, Any]:
    """Disarm with a user code; a duress code disarms silently and opens a duress incident."""
    require_site(conn)
    tick(conn, services, now)
    user, cred = security.authenticate(conn, code, now)
    if cred["duress"]:
        return {**_duress_disarm(conn, services, now, user, f"user:{user['user_id']}", depth=depth),
                "user_id": user["user_id"], "role": user["role"]}
    if user["role"] == "guest":
        emit(conn, services, now, "disarm_blocked", f"Guest user {user['user_id']} is not allowed to disarm.",
             severity="warning", actor=f"user:{user['user_id']}", data={"role": "guest"}, run_rules=False)
        raise HomeSecurityError("Guest codes cannot disarm the system.", "forbidden_role", role="guest")
    actor = f"user:{user['user_id']}"
    st = store.get_state(conn)
    previous_state = st["state"]
    previous_mode = st["mode"]
    if previous_state == "idle":
        out = emit(conn, services, now, "disarm", "Disarm requested while already disarmed.",
                   severity="info", actor=actor, data={"already_disarmed": True, "user_id": user["user_id"]},
                   depth=depth)
        return {"disarmed": True, "already_disarmed": True, "duress": False, "state": "idle",
                "event_id": out["event"]["id"], "state_detail": state_public(conn, now),
                "user_id": user["user_id"], "role": user["role"]}
    incident_id = st.get("incident_id")
    if previous_state in ACTIVE_ALARM_STATES:
        store.update_state(
            conn, now, state="resolved", mode="disarmed", exit_deadline=None, entry_deadline=None,
            resolved_at=now, incident_id=incident_id,
        )
        _resolve_active_incident(conn, now, incident_id, f"resolved by disarm ({user['user_id']})")
        out = emit(conn, services, now, "alarm_resolved",
                   f"Alarm resolved by {actor}; system disarmed.", severity="info",
                   incident_id=incident_id, actor=actor, data={"previous_state": previous_state,
                                                               "user_id": user["user_id"]}, depth=depth)
        out2 = emit(conn, services, now, "disarm",
                    f"System disarmed by {actor} from {previous_state}/{previous_mode}.",
                    severity="info", incident_id=incident_id, actor=actor,
                    data={"previous_state": previous_state, "previous_mode": previous_mode,
                          "user_id": user["user_id"]}, run_rules=False)
        return {"disarmed": True, "duress": False, "state": "resolved", "incident_id": incident_id,
                "event_id": out["event"]["id"], "disarm_event_id": out2["event"]["id"],
                "state_detail": state_public(conn, now), "user_id": user["user_id"], "role": user["role"],
                "rules": out["rules"]}
    if previous_state in ("exit_pending", "armed", "entry_pending"):
        store.update_state(
            conn, now, state="idle", mode="disarmed", alarm_type=None, severity="info",
            trigger_sensor=None, trigger_zone=None, exit_deadline=None, entry_deadline=None,
            alarm_at=None, escalation_due_at=None, acknowledged_at=None, resolved_at=None,
            incident_id=None,
        )
        out = emit(conn, services, now, "disarm",
                   f"System disarmed by {actor} from {previous_state}/{previous_mode}.",
                   severity="info", actor=actor, data={"previous_state": previous_state,
                                                       "previous_mode": previous_mode,
                                                       "user_id": user["user_id"]}, depth=depth)
        return {"disarmed": True, "duress": False, "state": "idle", "event_id": out["event"]["id"],
                "state_detail": state_public(conn, now), "user_id": user["user_id"], "role": user["role"],
                "rules": out["rules"]}
    raise HomeSecurityError(f"Cannot disarm while the system is {previous_state}.", "invalid_state", state=previous_state)


def panic(conn, services: Any, now: int, *, code: str | None = None, zone_id: str | None = None,
          sensor_id: str | None = None, note: str | None = None, actor: str = "operator",
          depth: int = 0) -> dict[str, Any]:
    """Trigger an immediate panic (life-safety priority) alarm from any state."""
    site = require_site(conn)
    tick(conn, services, now)
    if code is not None:
        user, _cred = security.authenticate(conn, code, now)
        actor = f"user:{user['user_id']}"
    sensor = None
    if sensor_id is not None:
        sensor = store.get_sensor(conn, sensor_id)
        if sensor is None:
            raise HomeSecurityError(f"Unknown sensor {sensor_id!r}.", "unknown_sensor", sensor=str(sensor_id)[:60])
        if zone_id is None:
            zone_id = sensor["zone_id"]
    if zone_id is not None and store.get_zone(conn, zone_id) is None:
        raise HomeSecurityError(f"Unknown zone {zone_id!r}.", "invalid_input", field="zone")
    st = store.get_state(conn)
    if st["state"] in ACTIVE_ALARM_STATES:
        incident_id = st.get("incident_id")
        store.update_state(conn, now, severity="critical", alarm_type="panic")
        out = emit(
            conn, services, now, "panic",
            f"Panic triggered again while the system is in {st['state']}.",
            severity="critical", zone_id=zone_id, sensor_id=sensor_id, incident_id=incident_id,
            actor=actor, data={"note": note, "life_safety": True, "alarm_type": "panic",
                               "already_in_alarm": True}, depth=depth,
        )
        if incident_id:
            store.add_evidence(conn, incident_id, now, "note",
                               f"Panic pressed again: {note or 'no note supplied'}.",
                               sensor_id=sensor_id, zone_id=zone_id)
        return {"already_in_alarm": True, "incident_id": incident_id, "event_id": out["event"]["id"],
                "state": store.get_state(conn)["state"], "rules": out["rules"]}
    summary = f"Panic alarm activated at {site['name']}" + (f": {note}" if note else ".")
    alarm_result = _trigger_alarm(
        conn, services, now, alarm_type="panic", zone_id=zone_id,
        sensor_id=sensor_id, actor=actor, summary=summary, depth=depth,
    )
    incident_id = alarm_result.get("incident_id")
    extra = emit(
        conn, services, now, "panic", summary, severity="critical", zone_id=zone_id,
        sensor_id=sensor_id, incident_id=incident_id, actor=actor,
        data={"note": note, "life_safety": True, "alarm_type": "panic"}, depth=depth,
    )
    if incident_id:
        store.add_evidence(conn, incident_id, now, "note", f"Panic context: {note or 'no note supplied'}.",
                           sensor_id=sensor_id, zone_id=zone_id)
        if sensor:
            store.add_evidence(conn, incident_id, now, "sensor_snapshot",
                               f"Panic referenced sensor {sensor['name']} ({sensor['id'] if 'id' in sensor else sensor['sensor_id']}).",
                               sensor_id=sensor["sensor_id"], zone_id=zone_id, payload=_sensor_snapshot(sensor))
    return {
        "already_in_alarm": bool(alarm_result.get("already_in_alarm")),
        "incident_id": incident_id, "event_id": alarm_result.get("event_id"),
        "panic_event_id": extra["event"]["id"], "state": store.get_state(conn)["state"],
        "rules": alarm_result.get("rules", []) + extra["rules"],
    }


def schedule_disarm(conn, services: Any, now: int, actor: str) -> dict[str, Any]:
    """Disarm for a scheduled window. Never clears an active alarm."""
    st = store.get_state(conn)
    if st["state"] in ACTIVE_ALARM_STATES:
        return {"applied": False, "reason": "alarm_active", "state": st["state"]}
    if st["state"] == "idle":
        return {"applied": False, "reason": "already_disarmed", "state": "idle"}
    return {**_system_disarm(conn, services, now, actor), "applied": True}