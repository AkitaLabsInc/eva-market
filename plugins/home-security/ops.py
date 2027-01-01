"""Public operations behind the home-security tools and CLI.

Each function is synchronous, opens one SQLite connection, and either returns plain data
or raises HomeSecurityError. Mutating operations commit intentional audit events before
re-raising an expected error so blocked attempts and lockouts survive in the log.
"""

from __future__ import annotations

import hmac
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import notify, reporting, security, state, store, timeutil
from . import rules as rulelib
from .constants import ACTIVE_ALARM_STATES, ARM_MODES, STATES
from .errors import HomeSecurityError
from .rules import slug

_INCIDENT_STATUSES = ("open", "escalating", "acknowledged", "resolved", "closed")


# ── small helpers ────────────────────────────────────────────────────────────


def _mask_phone(phone: str) -> str:
    text = str(phone or "")
    if len(text) <= 4:
        return "*" * len(text)
    return text[:2] + "*" * (len(text) - 4) + text[-2:]


def _event_summaries(changed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"id": ev["id"], "kind": ev["kind"], "summary": ev["summary"], "severity": ev["severity"]} for ev in changed]


def _incident_timeline(conn, incident_id: str) -> list[dict[str, Any]]:
    """Events tagged with the incident plus trigger events referenced by evidence."""
    rows = conn.execute(
        "SELECT * FROM events WHERE incident_id = ? ORDER BY ts, event_id", (incident_id,)
    ).fetchall()
    events = {int(row["event_id"]): store.event_public(row) for row in rows}
    for item in store.get_evidence(conn, incident_id):
        ref = item.get("ref_id")
        if ref is not None and int(ref) not in events:
            row = conn.execute("SELECT * FROM events WHERE event_id = ?", (int(ref),)).fetchone()
            if row:
                events[int(ref)] = store.event_public(row)
    return sorted(events.values(), key=lambda ev: (int(ev["ts"]), int(ev["id"])))


def _incident_or_error(conn, incident_id: str | None = None, *, active_only: bool = False) -> dict[str, Any]:
    if incident_id:
        incident = store.get_incident(conn, incident_id)
        if incident is None:
            raise HomeSecurityError(f"Unknown incident {incident_id!r}.", "unknown_incident", incident_id=str(incident_id)[:60])
        return incident
    if active_only:
        incident = store.active_incident(conn)
    else:
        incident = store.active_incident(conn)
        if incident is None:
            latest = store.get_incidents(conn, limit=1)
            incident = latest[0] if latest else None
    if incident is None:
        raise HomeSecurityError("No incident found.", "no_incident")
    return incident


def _service_number(site: dict[str, Any], service: str) -> str:
    return str(site["dial_plan"].get(service) or site["dial_number"])


def _sensor_type_phrase(sensor: dict[str, Any] | None) -> str:
    if not sensor:
        return "an alarm"
    mapping = {
        "smoke": "a smoke alarm", "co": "a carbon monoxide alarm", "water": "a water leak alarm",
        "freeze": "a low-temperature alarm", "heat": "a heat alarm", "panic": "a panic alarm",
        "motion": "a motion detector", "door": "a door contact", "contact": "a door/window contact",
        "window": "a window contact", "glass": "a glass-break detector",
    }
    return mapping.get(sensor["type"], f"a {sensor['type']} sensor alarm")


def _alarm_phrase(incident: dict[str, Any], sensor: dict[str, Any] | None) -> str:
    alarm_type = incident.get("alarm_type") or incident.get("type") or "intrusion"
    if alarm_type == "intrusion":
        return "an intrusion alarm"
    if alarm_type == "panic":
        return "a panic alarm"
    if alarm_type == "duress":
        return "a silent duress alarm"
    if alarm_type == "manual":
        return "a reported security incident"
    if alarm_type == "life_safety":
        return _sensor_type_phrase(sensor)
    return f"a {str(alarm_type).replace('_', ' ')} alarm"


def _service_label(service: str) -> str:
    return {
        "police": "police", "fire": "fire and rescue", "medical": "ambulance and medical services",
        "primary": "emergency services",
    }.get(service, "emergency services")


def _read_aloud_script(site: dict[str, Any], incident: dict[str, Any], sensor: dict[str, Any] | None,
                       zone: dict[str, Any] | None) -> str:
    location = site.get("address") or site["name"]
    zone_name = zone["name"] if zone else (incident.get("trigger_zone") or "the property")
    sensor_name = sensor["name"] if sensor else (incident.get("trigger_sensor") or "a sensor")
    phrase = _alarm_phrase(incident, sensor)
    service = incident.get("authority_service") or "primary"
    number = incident.get("authority_service_number") or site["dial_number"]
    parts = [
        f"This is a security alert for {site['name']}, located at {location}.",
        f"{phrase.capitalize()} has been triggered at {sensor_name} in {zone_name}.",
        f"Please dispatch {_service_label(service)} to {location} (dial {number}).",
        f"Reference incident {incident['incident_id']}.",
    ]
    primary_contact = incident.get("_primary_contact")
    if primary_contact:
        parts.append(f"The primary account contact is {primary_contact['name']} ({primary_contact['phone']}).")
    return " ".join(parts)


def _authority_context(conn, site: dict[str, Any], incident: dict[str, Any], *,
                       include_token: bool = False) -> dict[str, Any]:
    call_tree = store.get_call_tree(conn)
    cumulative = 0
    tree = []
    for entry in call_tree:
        delay = int(entry.get("delay_seconds") or 0)
        cumulative += delay
        tree.append({
            "order": entry.get("position"), "contact_id": entry.get("contact_id"),
            "name": entry.get("name"), "phone": entry.get("phone"), "role": entry.get("role"),
            "keyholder": bool(entry.get("keyholder")), "channels": entry.get("channels", []),
            "delay_seconds": delay, "call_after_seconds": cumulative,
        })
    sensor = store.get_sensor(conn, incident.get("trigger_sensor"))
    zone = store.get_zone(conn, incident.get("trigger_zone"))
    service = incident.get("authority_service") or state._recommended_service(
        str(incident.get("alarm_type") or incident.get("type") or "manual"), sensor["type"] if sensor else None
    )
    number = incident.get("authority_service_number") or _service_number(site, service)
    inc_for_script = dict(incident)
    inc_for_script["authority_service"] = service
    inc_for_script["authority_service_number"] = number
    if call_tree:
        inc_for_script["_primary_contact"] = {"name": call_tree[0]["name"], "phone": call_tree[0]["phone"]}
    script = _read_aloud_script(site, inc_for_script, sensor, zone)
    gateway = site.get("authority_gateway")
    context: dict[str, Any] = {
        "dial_number": site["dial_number"],
        "country": site["country"],
        "dial_plan": site["dial_plan"],
        "service": service,
        "service_number": number,
        "recommended_service": service,
        "call_tree": tree,
        "read_aloud_script": script,
        "script_instruction": (
            "For a human to read only after they confirm and place the call. "
            "This plugin never dials emergency services."
        ),
        "authority_status": incident.get("authority_status") or "not_confirmed",
        "authority_confirmed_at": incident.get("authority_confirmed_iso")
        or (timeutil.iso(incident["authority_confirmed_at"]) if incident.get("authority_confirmed_at") is not None else None),
        "authority_confirmed_by": incident.get("authority_confirmed_by"),
        "authority_webhook_configured": bool(gateway and gateway.get("webhook_url")),
        "never_dials_emergency_services": True,
    }
    if include_token:
        row = store.get_incident_row(conn, incident["incident_id"])
        context["confirm_token"] = row["authority_token"] if row and row["authority_token"] else None
        context["confirm_token_required"] = True
    context["authority_service_number"] = number
    return context


# ── import / status ──────────────────────────────────────────────────────────


def import_site(services: Any, path: str, *, now: int | None = None, force: bool = False) -> dict[str, Any]:
    now = timeutil.parse_now(now)
    config = config_mod.load_config_file(services, path, now)
    warnings: list[str] = []
    with store.open_db(services.data_dir) as conn:
        try:
            old_site = store.get_site(conn)
            old_state = store.get_state(conn)
            if old_site and old_state["state"] != "idle" and not force:
                raise HomeSecurityError(
                    f"Cannot replace the site configuration while the system is {old_state['state']}. "
                    "Resolve/disarm first or pass force=true.",
                    "invalid_state", state=old_state["state"],
                )
            closed: list[str] = []
            open_rows = conn.execute(
                "SELECT incident_id FROM incidents WHERE status NOT IN ('closed', 'resolved') ORDER BY opened_at"
            ).fetchall()
            if old_site:
                for row in open_rows:
                    incident_id = row["incident_id"]
                    conn.execute(
                        "UPDATE incidents SET status = 'closed', closed_at = ?, updated_at = ?, resolution = ? WHERE incident_id = ?",
                        (int(now), int(now), "site configuration replaced", incident_id),
                    )
                    state.emit(
                        conn, services, now, "incident_closed",
                        f"Incident {incident_id} closed because the site configuration was replaced.",
                        severity="warning", incident_id=incident_id, actor="system",
                        data={"reason": "config_reimport"}, run_rules=False,
                    )
                    closed.append(incident_id)
            store.write_config(conn, config, config.get("source_path", str(path)), now)
            state.emit(
                conn, services, now, "site_imported",
                f"Site configuration imported for {config['site']['name']}.",
                severity="info", actor="system",
                data={
                    "site": config["site"]["name"], "country": config["site"]["country"],
                    "zones": len(config["zones"]), "sensors": len(config["sensors"]),
                    "devices": len(config["devices"]), "contacts": len(config["contacts"]),
                    "users": len(config["users"]), "schedules": len(config["schedules"]),
                    "rules": len(config["rules"]),
                },
                run_rules=False,
            )
        except HomeSecurityError:
            conn.commit()
            raise
        if not config["users"]:
            warnings.append("No user codes are configured; disarm and code-authenticated actions are unavailable until home_users adds one.")
        if not config["notifiers"]:
            warnings.append("No notifier webhooks are configured; rule notify actions will be skipped.")
        if not config["authority_gateway"]:
            warnings.append("No authority voice gateway is configured; confirmation will mark the incident ready_to_dial rather than sending a call request.")
        return {
            "imported": True,
            "site": config["site"],
            "summary": config_mod.public_config_summary(config),
            "counts": {
                "zones": len(config["zones"]), "sensors": len(config["sensors"]),
                "devices": len(config["devices"]), "contacts": len(config["contacts"]),
                "users": len(config["users"]), "schedules": len(config["schedules"]),
                "rules": len(config["rules"]), "notifiers": len(config["notifiers"]),
            },
            "warnings": warnings,
            "replaced": bool(old_site),
            "closed_incidents": closed,
            "state": state.state_public(conn, now),
            "now": timeutil.iso(now),
        }


def _site_detail(conn, site: dict[str, Any], now: int) -> dict[str, Any]:
    zones = store.get_zones(conn)
    sensors = store.get_sensors(conn)
    devices = store.get_devices(conn)
    contacts = store.get_contacts(conn)
    call_tree = store.get_call_tree(conn)
    schedules = store.get_schedules(conn)
    users = store.get_users(conn)
    rules = store.get_rules(conn)
    zone_summary = []
    for zone in zones:
        zone_summary.append({
            "zone_id": zone["zone_id"], "name": zone["name"], "kind": zone["kind"],
            "life_safety": zone["life_safety"], "modes": zone["modes"],
            "entry_delay": zone["entry_delay"], "exit_delay": zone["exit_delay"],
            "sensor_count": sum(1 for s in sensors if s["zone_id"] == zone["zone_id"]),
        })
    return {
        "site": {
            "name": site["name"], "address": site.get("address"), "country": site["country"],
            "country_name": site.get("country_name"), "timezone": site["timezone"],
            "dial_number": site["dial_number"], "dial_plan": site["dial_plan"],
            "source_path": site.get("source_path"), "imported_at": timeutil.iso(site.get("imported_at")),
        },
        "defaults": site["defaults"],
        "zones": zone_summary,
        "devices": [
            {
                "device_id": d["device_id"], "name": d["name"], "kind": d["kind"],
                "zone_id": d.get("zone_id"), "driver": d["driver"], "state": d["state"],
                "details": d.get("details", {}), "webhook_configured": bool(d.get("webhook_url")),
                "last_command": d.get("last_command"), "updated_at": timeutil.iso(d.get("updated_at")),
            }
            for d in devices
        ],
        "contacts": [
            {
                "contact_id": c["contact_id"], "name": c["name"], "phone_masked": _mask_phone(c["phone"]),
                "role": c["role"], "priority": c["priority"], "keyholder": c["keyholder"],
                "channels": c["channels"], "notify_url_configured": bool(c.get("notify_url")),
            }
            for c in contacts
        ],
        "call_tree": [
            {"order": e.get("position"), "contact_id": e.get("contact_id"), "name": e.get("name"),
             "delay_seconds": e.get("delay_seconds")}
            for e in call_tree
        ],
        "schedules": [
            {"schedule_id": s["schedule_id"], "name": s["name"], "action": s["action"],
             "mode": s.get("mode"), "days": s["days"], "at": s["at"], "timezone": s["timezone"],
             "window_seconds": s["window_seconds"], "enabled": s["enabled"],
             "last_triggered_on": s.get("last_triggered_on")}
            for s in schedules
        ],
        "users": [
            {"user_id": u["user_id"], "name": u["name"], "role": u["role"], "active": u["active"],
             "credential_count": u["credential_count"],
             "has_duress_code": any(c["duress"] for c in u["credentials_meta"])}
            for u in users
        ],
        "rules": {"count": len(rules), "enabled": sum(1 for r in rules if r["enabled"]),
                  "builtin": sum(1 for r in rules if r["builtin"])},
        "notifiers": [
            {"id": n["id"], "kind": n["kind"], "enabled": n["enabled"], "priority": n["priority"],
             "token_configured": bool(n.get("token_env")), "url_configured": bool(n.get("url"))}
            for n in site["notifiers"]
        ],
        "authority_gateway_configured": bool(site.get("authority_gateway")),
        "escalation": site.get("escalation"),
    }


def status(services: Any, now: int | None = None, detail: str = "summary") -> dict[str, Any]:
    now = timeutil.parse_now(now)
    detail = str(detail or "summary").lower()
    if detail not in ("summary", "site", "full"):
        raise HomeSecurityError("detail must be summary, site or full.", "invalid_input", field="detail")
    with store.open_db(services.data_dir) as conn:
        site = store.get_site(conn)
        if site is None:
            return {
                "configured": False, "now": timeutil.iso(now),
                "message": "No site configuration imported. Run home_import with a JSON or YAML site config.",
                "alarm": state.state_public(conn, now),
            }
        changes = state.tick(conn, services, now)
        alarm = state.state_public(conn, now)
        sensors = store.get_sensors(conn)
        supervision = int(site["defaults"].get("supervision_seconds", 0))
        current_mode = alarm["mode"]
        sensor_rows = [state.sensor_public(s, current_mode=current_mode, now=now, supervision_seconds=supervision) for s in sensors]
        open_sensors = [s for s in sensor_rows if s["active"]]
        counts = {
            "sensors": len(sensor_rows),
            "open": len(open_sensors),
            "online": sum(1 for s in sensor_rows if s["online"]),
            "offline": sum(1 for s in sensor_rows if not s["online"]),
            "tamper": sum(1 for s in sensor_rows if s["tamper"]),
            "low_battery": sum(1 for s in sensor_rows if s["battery"] is not None and s["battery"] <= 20),
            "stale": sum(1 for s in sensor_rows if s["stale"]),
            "bypassed": sum(1 for s in sensor_rows if s["bypassed_for_current_mode"]),
            "life_safety": sum(1 for s in sensor_rows if s["life_safety"]),
        }
        incident = store.active_incident(conn)
        # A resolved incident is still shown until the next tick returns the system to idle.
        if incident is None and alarm.get("incident_id"):
            incident = store.get_incident(conn, alarm["incident_id"])
        result: dict[str, Any] = {
            "configured": True,
            "now": timeutil.iso(now),
            "site": {
                "name": site["name"], "address": site.get("address"), "country": site["country"],
                "timezone": site["timezone"], "dial_number": site["dial_number"],
            },
            "alarm": alarm,
            "counts": counts,
            "open_sensors": open_sensors,
            "active_incident": incident,
            "lockout": security.lockout_status(conn, now),
            "evaluated_changes": changes,
            "detail": detail,
        }
        if detail in ("site", "full"):
            result["site_detail"] = _site_detail(conn, site, now)
        if detail == "full":
            result["sensors"] = sensor_rows
        return result


# ── sensors ──────────────────────────────────────────────────────────────────


def sensors_list(services: Any, now: int | None = None, *, zone: str | None = None,
                 active_only: bool = False, life_safety: bool | None = None,
                 online: bool | None = None) -> dict[str, Any]:
    now = timeutil.parse_now(now)
    with store.open_db(services.data_dir) as conn:
        site = state.require_site(conn)
        state.tick(conn, services, now)
        zones = {z["zone_id"]: z for z in store.get_zones(conn)}
        if zone and zone not in zones:
            raise HomeSecurityError(f"Unknown zone {zone!r}.", "invalid_input", field="zone")
        alarm = state.state_public(conn, now)
        supervision = int(site["defaults"].get("supervision_seconds", 0))
        rows = []
        for sensor in store.get_sensors(conn):
            if zone and sensor["zone_id"] != zone:
                continue
            if active_only and not sensor["active"]:
                continue
            if life_safety is not None and bool(sensor["life_safety"]) != bool(life_safety):
                continue
            if online is not None and bool(sensor["online"]) != bool(online):
                continue
            item = state.sensor_public(
                sensor, current_mode=alarm["mode"], now=now, supervision_seconds=supervision
            )
            item["zone_name"] = zones.get(sensor["zone_id"], {}).get("name")
            rows.append(item)
        return {
            "now": timeutil.iso(now),
            "count": len(rows),
            "sensors": rows,
            "filters": {"zone": zone, "active_only": bool(active_only), "life_safety": life_safety, "online": online},
            "counts": {
                "open": sum(1 for s in rows if s["active"]),
                "online": sum(1 for s in rows if s["online"]),
                "offline": sum(1 for s in rows if not s["online"]),
                "tamper": sum(1 for s in rows if s["tamper"]),
                "low_battery": sum(1 for s in rows if s["battery"] is not None and s["battery"] <= 20),
                "stale": sum(1 for s in rows if s["stale"]),
                "life_safety": sum(1 for s in rows if s["life_safety"]),
                "bypassed": sum(1 for s in rows if s["bypassed_for_current_mode"]),
            },
            "state": alarm,
        }


def sensor_ingest(services: Any, sensor_id: str, *, now: int | None = None, status: str | None = None,
                  online: bool | None = None, tamper: bool | None = None, battery: int | None = None,
                  note: str | None = None, actor: str = "sensor") -> dict[str, Any]:
    now = timeutil.parse_now(now)
    if status is None and online is None and tamper is None and battery is None and note is None:
        raise HomeSecurityError(
            "Provide at least one of status, online, tamper or battery.", "invalid_input", field="report"
        )
    with store.open_db(services.data_dir) as conn:
        try:
            result = state.ingest_sensor(
                conn, services, now, sensor_id, status=status, online=online, tamper=tamper,
                battery=battery, note=note, actor=actor,
            )
        except HomeSecurityError:
            conn.commit()
            raise
        result["now"] = timeutil.iso(now)
        return result


# ── arm / disarm / panic / evaluate ──────────────────────────────────────────


def arm(services: Any, mode: str, *, code: str | None = None, now: int | None = None) -> dict[str, Any]:
    now = timeutil.parse_now(now)
    with store.open_db(services.data_dir) as conn:
        try:
            return state.arm(conn, services, now, mode, code=code)
        except HomeSecurityError:
            conn.commit()
            raise


def disarm(services: Any, code: str, *, now: int | None = None) -> dict[str, Any]:
    if not isinstance(code, str) or not code:
        raise HomeSecurityError("A code is required.", "bad_code")
    now = timeutil.parse_now(now)
    with store.open_db(services.data_dir) as conn:
        try:
            return state.disarm(conn, services, now, code)
        except HomeSecurityError:
            conn.commit()
            raise


def panic(services: Any, *, code: str | None = None, zone: str | None = None, sensor: str | None = None,
          note: str | None = None, now: int | None = None) -> dict[str, Any]:
    now = timeutil.parse_now(now)
    with store.open_db(services.data_dir) as conn:
        try:
            return state.panic(conn, services, now, code=code, zone_id=zone, sensor_id=sensor, note=note)
        except HomeSecurityError:
            conn.commit()
            raise


def evaluate(services: Any, now: int | None = None) -> dict[str, Any]:
    now = timeutil.parse_now(now)
    with store.open_db(services.data_dir) as conn:
        return state.evaluate(conn, services, now)


# ── events / rules ───────────────────────────────────────────────────────────


def events_query(services: Any, now: int | None = None, *, since: str | int | None = None,
                 until: str | int | None = None, kinds: list[str] | None = None,
                 zone: str | None = None, sensor: str | None = None,
                 incident_id: str | None = None, severity: str | None = None,
                 limit: int = 100, order: str = "desc") -> dict[str, Any]:
    now = timeutil.parse_now(now)
    since_ts = timeutil.parse_bound(since, end=False, field="since")
    until_ts = timeutil.parse_bound(until, end=True, field="until")
    if since_ts is not None and until_ts is not None and since_ts > until_ts:
        raise HomeSecurityError("since must not be after until.", "invalid_input", field="window")
    limit = int(limit)
    if not 1 <= limit <= 1000:
        raise HomeSecurityError("limit must be 1-1000.", "invalid_input", field="limit")
    order = str(order or "desc").lower()
    if order not in ("asc", "desc"):
        raise HomeSecurityError("order must be asc or desc.", "invalid_input", field="order")
    if severity and severity not in ("debug", "info", "warning", "error", "critical"):
        raise HomeSecurityError("severity must be debug, info, warning, error or critical.", "invalid_input", field="severity")
    with store.open_db(services.data_dir) as conn:
        state.require_site(conn)
        state.tick(conn, services, now)
        clauses = []
        params: list[Any] = []
        if since_ts is not None:
            clauses.append("ts >= ?")
            params.append(since_ts)
        if until_ts is not None:
            clauses.append("ts <= ?")
            params.append(until_ts)
        if kinds:
            clean = [str(k).strip() for k in kinds if str(k).strip()]
            if clean:
                clauses.append("kind IN (" + ",".join("?" for _ in clean) + ")")
                params.extend(clean)
        for column, value in (("zone_id", zone), ("sensor_id", sensor), ("incident_id", incident_id), ("severity", severity)):
            if value:
                clauses.append(f"{column} = ?")
                params.append(value)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        total = int(conn.execute(f"SELECT COUNT(*) AS n FROM events{where}", tuple(params)).fetchone()["n"])
        rows = conn.execute(
            f"SELECT * FROM events{where} ORDER BY ts {order.upper()}, event_id {order.upper()} LIMIT ?",
            tuple(params + [limit]),
        ).fetchall()
        events = [store.event_public(row) for row in rows]
        return {
            "now": timeutil.iso(now),
            "events": events, "count": len(events), "total": total, "has_more": total > len(events),
            "order": order,
            "filters": {"since": timeutil.iso(since_ts), "until": timeutil.iso(until_ts),
                        "kinds": kinds or [], "zone": zone, "sensor": sensor,
                        "incident_id": incident_id, "severity": severity, "limit": limit},
            "state": state.state_public(conn, now),
        }


def rules_action(services: Any, action: str = "list", *, rule_id: str | None = None,
                 rule_payload: dict[str, Any] | None = None, now: int | None = None) -> dict[str, Any]:
    now = timeutil.parse_now(now)
    action = str(action or "list").lower()
    if action not in ("list", "add", "enable", "disable", "remove"):
        raise HomeSecurityError("action must be list, add, enable, disable or remove.", "invalid_input", field="action")
    with store.open_db(services.data_dir) as conn:
        state.require_site(conn)
        state.tick(conn, services, now)
        if action == "list":
            rules = store.get_rules(conn)
            for rule in rules:
                fires = conn.execute(
                    "SELECT dedupe_key, event_id, last_fired_at, fire_count FROM rule_fires WHERE rule_id = ? ORDER BY last_fired_at DESC LIMIT 20",
                    (rule["id"],),
                ).fetchall()
                rule["fires"] = [
                    {"dedupe_key": f["dedupe_key"], "event_id": f["event_id"],
                     "last_fired_at": timeutil.iso(f["last_fired_at"]), "fire_count": f["fire_count"]}
                    for f in fires
                ]
                rule["last_fired_at"] = timeutil.iso(fires[0]["last_fired_at"]) if fires else None
            return {"now": timeutil.iso(now), "count": len(rules), "rules": rules}
        if action == "add":
            if not rule_payload:
                raise HomeSecurityError("rule_payload is required for add.", "invalid_input", field="rule_payload")
            existing = store.get_rules(conn)
            ids = {r["id"] for r in existing}
            try:
                normalized = rulelib.normalize_rule(rule_payload, index=len(existing) + 1, builtin=False)
            except HomeSecurityError as exc:
                raise HomeSecurityError(exc.message, "invalid_input", field="rule") from exc
            if normalized["id"] in ids:
                raise HomeSecurityError(f"A rule with id {normalized['id']!r} already exists.", "duplicate_rule", rule_id=normalized["id"])
            conn.execute(
                """INSERT INTO rules(rule_id, name, trigger_json, actions_json, cooldown_seconds, priority, enabled, builtin, created_at)
                   VALUES(?, ?, ?, ?, ?, ?, ?, 0, ?)""",
                (
                    normalized["id"], normalized["name"], json.dumps(normalized["trigger"], sort_keys=True),
                    json.dumps(normalized["actions"], sort_keys=True), normalized["cooldown_seconds"],
                    normalized["priority"], int(bool(normalized["enabled"])), int(now),
                ),
            )
            state.emit(
                conn, services, now, "rule_added", f"Rule '{normalized['name']}' added ({normalized['id']}).",
                severity="info", actor="operator", data={"rule_id": normalized["id"],
                                                         "trigger": normalized["trigger"]["kind"],
                                                         "actions": [a["type"] for a in normalized["actions"]]},
                run_rules=False,
            )
            normalized["last_fired_at"] = None
            normalized["fires"] = []
            return {"now": timeutil.iso(now), "added": True, "rule": normalized}
        rule = store.get_rule(conn, rule_id)
        if rule is None:
            raise HomeSecurityError(f"Unknown rule {rule_id!r}.", "unknown_rule", rule_id=str(rule_id)[:60])
        if action in ("enable", "disable"):
            enabled = action == "enable"
            conn.execute("UPDATE rules SET enabled = ? WHERE rule_id = ?", (int(enabled), rule["id"]))
            state.emit(
                conn, services, now, "rule_updated",
                f"Rule '{rule['name']}' {'enabled' if enabled else 'disabled'}.",
                severity="info", actor="operator", data={"rule_id": rule["id"], "enabled": enabled},
                run_rules=False,
            )
            updated = store.get_rule(conn, rule["id"])
            return {"now": timeutil.iso(now), "rule_id": rule["id"], "enabled": enabled, "rule": updated}
        # remove
        if rule["builtin"]:
            raise HomeSecurityError(
                f"Rule {rule['id']!r} is built in; disable it instead of removing it.",
                "builtin_rule", rule_id=rule["id"],
            )
        conn.execute("DELETE FROM rules WHERE rule_id = ?", (rule["id"],))
        store.delete_rule_fires_for(conn, rule["id"])
        state.emit(
            conn, services, now, "rule_removed", f"Rule '{rule['name']}' removed.",
            severity="info", actor="operator", data={"rule_id": rule["id"]}, run_rules=False,
        )
        return {"now": timeutil.iso(now), "removed": True, "rule_id": rule["id"]}


# ── device command ───────────────────────────────────────────────────────────


def device_command(services: Any, device_id: str, command: str, *, brightness: int | None = None,
                   duration_seconds: int | None = None, now: int | None = None) -> dict[str, Any]:
    now = timeutil.parse_now(now)
    with store.open_db(services.data_dir) as conn:
        site = state.require_site(conn)
        state.tick(conn, services, now)
        device = store.get_device(conn, device_id)
        if device is None:
            raise HomeSecurityError(f"Unknown device {device_id!r}.", "unknown_device", device=str(device_id)[:60])
        st = store.get_state(conn)
        incident_id = st.get("incident_id") if (st["state"] in ACTIVE_ALARM_STATES or st.get("alarm_type") == "duress") else None
        if command == "siren_pulse" and duration_seconds is None:
            duration_seconds = int(site["defaults"].get("siren_pulse_seconds", 30))
        try:
            result = state.execute_device_logged(
                conn, services, device, command, now, actor="operator", incident_id=incident_id,
                brightness=brightness, duration_seconds=duration_seconds,
            )
        except HomeSecurityError as exc:
            conn.commit()
            raise
        if not result.get("ok"):
            reason = result.get("reason") or "device_webhook_failed"
            message = result.get("error") or "Device command failed."
            conn.commit()
            raise HomeSecurityError(
                str(message), str(reason), device=device_id,
                device_kind=result.get("device_kind"),
                http_status=result.get("remote_status") if isinstance(result.get("remote_status"), int) else None,
            )
        result["now"] = timeutil.iso(now)
        result["state_detail"] = state.state_public(conn, now)
        return result


# ── escalation / authority call ──────────────────────────────────────────────


def escalate_plan(services: Any, incident_id: str | None = None, *, now: int | None = None) -> dict[str, Any]:
    now = timeutil.parse_now(now)
    with store.open_db(services.data_dir) as conn:
        site = state.require_site(conn)
        state.tick(conn, services, now)
        incident = _incident_or_error(conn, incident_id, active_only=incident_id is None)
        context = _authority_context(conn, site, incident, include_token=True)
        state.emit(
            conn, services, now, "authority_plan_generated",
            f"Escalation plan generated for incident {incident['incident_id']}.",
            severity="info", incident_id=incident["incident_id"], actor="operator",
            data={"dial_number": context["dial_number"], "service": context["service"],
                  "call_tree_count": len(context["call_tree"]), "confirm_token_issued": True},
            run_rules=False,
        )
        return {
            "now": timeutil.iso(now),
            "site": {"name": site["name"], "address": site.get("address"), "country": site["country"]},
            "incident_id": incident["incident_id"],
            "incident": incident,
            **context,
            "confirm_required": True,
            "ready_to_dial": context["authority_status"] == "ready_to_dial",
            "call_requested": context["authority_status"] == "call_requested",
        }


def confirm_authority_call(services: Any, confirm_token: str, *, incident_id: str | None = None,
                           now: int | None = None, confirmed_by: str = "operator") -> dict[str, Any]:
    now = timeutil.parse_now(now)
    if not isinstance(confirm_token, str) or not confirm_token.strip():
        raise HomeSecurityError(
            "An explicit confirm_token is required. Get it from home_escalate_plan after a human confirms the call.",
            "confirm_token_required",
        )
    confirmed_by = str(confirmed_by or "operator").strip()[:80] or "operator"
    with store.open_db(services.data_dir) as conn:
        try:
            site = state.require_site(conn)
            state.tick(conn, services, now)
            incident = _incident_or_error(conn, incident_id, active_only=incident_id is None)
            raw = store.get_incident_row(conn, incident["incident_id"])
            assert raw is not None
            if raw["status"] in ("closed", "resolved"):
                raise HomeSecurityError(
                    f"Incident {incident['incident_id']} is {raw['status']}; a call cannot be confirmed for it.",
                    "invalid_state", state=raw["status"],
                )
            expected = str(raw["authority_token"] or "")
            supplied = confirm_token.strip()
            if not expected or not hmac.compare_digest(supplied, expected):
                state.emit(
                    conn, services, now, "authority_call_token_rejected",
                    "Authority call confirmation rejected: token did not match the incident.",
                    severity="warning", incident_id=incident["incident_id"], actor=confirmed_by,
                    run_rules=False,
                )
                conn.commit()
                raise HomeSecurityError(
                    "The confirmation token does not match this incident. Use the token returned by home_escalate_plan.",
                    "invalid_token",
                )
            status = raw["authority_status"] or "not_confirmed"
            if status in ("ready_to_dial", "call_requested"):
                conn.commit()
                raise HomeSecurityError(
                    "This authority call was already confirmed; check the incident before doing anything else.",
                    "already_confirmed", incident_id=incident["incident_id"],
                    authority_status=status,
                )
            if raw["authority_confirmed_at"] is None:
                conn.execute(
                    "UPDATE incidents SET authority_confirmed_at = ?, authority_confirmed_by = ?, authority_status = 'confirming', updated_at = ? WHERE incident_id = ?",
                    (int(now), confirmed_by, int(now), incident["incident_id"]),
                )
                state.emit(
                    conn, services, now, "authority_call_confirmed",
                    f"Human confirmation recorded for incident {incident['incident_id']} by {confirmed_by}; no call has been placed by this plugin.",
                    severity="warning", incident_id=incident["incident_id"], actor=confirmed_by,
                    data={"dial_number": raw["authority_dial"], "service": raw["authority_service"],
                          "service_number": raw["authority_service_number"]},
                    run_rules=False,
                )
            incident = store.get_incident(conn, incident["incident_id"])
            assert incident is not None
            context = _authority_context(conn, site, incident, include_token=False)
            gateway = site.get("authority_gateway")
            if not gateway or not gateway.get("webhook_url"):
                conn.execute(
                    "UPDATE incidents SET authority_status = 'ready_to_dial', updated_at = ? WHERE incident_id = ?",
                    (int(now), incident["incident_id"]),
                )
                state.emit(
                    conn, services, now, "authority_call_ready_to_dial",
                    f"Incident {incident['incident_id']} marked ready_to_dial; no voice gateway is configured. A human must dial {context['dial_number']}.",
                    severity="warning", incident_id=incident["incident_id"], actor=confirmed_by,
                    data={"dial_number": context["dial_number"], "service_number": context["service_number"]},
                    run_rules=False,
                )
                return {
                    "now": timeutil.iso(now),
                    "incident_id": incident["incident_id"],
                    "status": "ready_to_dial",
                    "confirmed": True,
                    "request_sent": False,
                    "dialled": False,
                    "dial_number": context["dial_number"],
                    "service_number": context["service_number"],
                    "service": context["service"],
                    "read_aloud_script": context["read_aloud_script"],
                    "call_tree": context["call_tree"],
                    "message": (
                        "Confirmation recorded and the incident is ready_to_dial. No voice gateway is configured; "
                        f"a human must dial {context['dial_number']} now."
                    ),
                }
            payload = {
                "source": "eva-home-security", "version": 1, "site": site["name"],
                "incident_id": incident["incident_id"], "incident_type": incident.get("type"),
                "dial_number": context["dial_number"], "service": context["service"],
                "service_number": context["service_number"], "read_aloud_script": context["read_aloud_script"],
                "call_tree": context["call_tree"], "confirmed_at": int(now),
                "confirmed_at_iso": timeutil.iso(now), "confirmed_by": confirmed_by,
                "instruction": "Human-confirmed emergency call request; the gateway must place the call. The home-security plugin never dials itself.",
            }
            response = notify.post_json(
                services, str(gateway["webhook_url"]), payload,
                token_env=gateway.get("token_env"), timeout=float(gateway.get("timeout_seconds", 15)),
            )
            if response.get("ok"):
                conn.execute(
                    "UPDATE incidents SET authority_status = 'call_requested', updated_at = ? WHERE incident_id = ?",
                    (int(now), incident["incident_id"]),
                )
                state.emit(
                    conn, services, now, "authority_call_requested",
                    f"Human-confirmed call request sent to the configured voice gateway for incident {incident['incident_id']} (HTTP {response.get('status')}).",
                    severity="warning", incident_id=incident["incident_id"], actor=confirmed_by,
                    data={"dial_number": context["dial_number"], "service": context["service"],
                          "http_status": response.get("status"), "dialled_by_plugin": False},
                    run_rules=False,
                )
                return {
                    "now": timeutil.iso(now),
                    "incident_id": incident["incident_id"],
                    "status": "call_requested",
                    "confirmed": True,
                    "request_sent": True,
                    "dialled": False,
                    "dial_number": context["dial_number"],
                    "service_number": context["service_number"],
                    "service": context["service"],
                    "http_status": response.get("status"),
                    "read_aloud_script": context["read_aloud_script"],
                    "call_tree": context["call_tree"],
                    "message": "The configured voice gateway accepted the call request. This plugin did not dial; the gateway owns the call.",
                }
            conn.execute(
                "UPDATE incidents SET authority_status = 'dispatch_failed', updated_at = ? WHERE incident_id = ?",
                (int(now), incident["incident_id"]),
            )
            state.emit(
                conn, services, now, "authority_call_failed",
                f"Voice gateway request failed for incident {incident['incident_id']}: {response.get('error') or 'unknown error'}.",
                severity="warning", incident_id=incident["incident_id"], actor=confirmed_by,
                data={"dial_number": context["dial_number"], "http_status": response.get("status")},
                run_rules=False,
            )
            conn.commit()
            raise HomeSecurityError(
                "The human confirmation was recorded, but the voice gateway request failed. "
                f"Dial {context['dial_number']} manually or retry with the same token.",
                "call_request_failed",
                incident_id=incident["incident_id"],
                http_status=response.get("status") if isinstance(response.get("status"), int) else None,
            )
        except HomeSecurityError:
            conn.commit()
            raise


# ── incidents / report ───────────────────────────────────────────────────────


def _incident_payload(conn, incident_id: str) -> dict[str, Any]:
    incident = store.get_incident(conn, incident_id)
    assert incident is not None
    timeline = _incident_timeline(conn, incident_id)
    evidence = store.get_evidence(conn, incident_id)
    incidents = [incident]
    authority = {
        "dial_number": incident.get("authority_dial"),
        "service": incident.get("authority_service"),
        "service_number": incident.get("authority_service_number"),
        "authority_status": incident.get("authority_status"),
        "confirmed_at": incident.get("authority_confirmed_iso"),
        "confirmed_by": incident.get("authority_confirmed_by"),
        "has_confirm_token": incident.get("has_confirm_token"),
        "dialled_by_plugin": False,
    }
    return {
        "found": True, "incident": incidents[0], "timeline": timeline,
        "events": timeline, "evidence": evidence, "authority": authority,
    }


def _get_incident_for_action(conn, incident_id: str | None, *, required: bool = True) -> dict[str, Any] | None:
    if incident_id:
        return _incident_or_error(conn, incident_id)
    active = store.active_incident(conn)
    if active is not None:
        return active
    st = store.get_state(conn)
    if st.get("incident_id"):
        return store.get_incident(conn, st["incident_id"])
    if required:
        raise HomeSecurityError("No incident found.", "no_incident")
    return None


def incident_action(services: Any, action: str, *, incident_id: str | None = None,
                    incident_type: str | None = None, summary: str | None = None,
                    note: str | None = None, evidence: str | None = None,
                    severity: str | None = None, resolution: str | None = None,
                    status_filter: str | None = None, limit: int = 50,
                    now: int | None = None) -> dict[str, Any]:
    now = timeutil.parse_now(now)
    action = str(action or "").lower()
    if action not in ("open", "update", "acknowledge", "resolve", "close", "list", "get"):
        raise HomeSecurityError(
            "action must be open, update, acknowledge, resolve, close, list or get.",
            "invalid_input", field="action",
        )
    with store.open_db(services.data_dir) as conn:
        site = state.require_site(conn)
        state.tick(conn, services, now)
        if action == "list":
            if status_filter and status_filter not in _INCIDENT_STATUSES:
                raise HomeSecurityError(f"status_filter must be one of {', '.join(_INCIDENT_STATUSES)}.", "invalid_input", field="status_filter")
            limit = int(limit)
            if not 1 <= limit <= 200:
                raise HomeSecurityError("limit must be 1-200.", "invalid_input", field="limit")
            incidents = store.get_incidents(conn, limit=limit, status=status_filter)
            return {"now": timeutil.iso(now), "count": len(incidents), "incidents": incidents}
        if action == "get":
            if incident_id:
                payload = _incident_payload(conn, _incident_or_error(conn, incident_id)["incident_id"])
            else:
                incident = _get_incident_for_action(conn, None, required=False)
                if incident is None:
                    return {"now": timeutil.iso(now), "found": False, "incident": None, "timeline": [], "events": [], "evidence": []}
                payload = _incident_payload(conn, incident["incident_id"])
            payload["now"] = timeutil.iso(now)
            return payload
        if action == "open":
            text = str(summary or "").strip()
            if not text:
                raise HomeSecurityError("summary is required to open an incident.", "invalid_input", field="summary")
            inc_severity = str(severity or "medium").lower()
            if inc_severity not in ("low", "medium", "high", "critical"):
                raise HomeSecurityError("severity must be low, medium, high or critical.", "invalid_input", field="severity")
            inc_type = slug(incident_type or "manual", "manual")
            new_id = state.open_incident(
                conn, site, now, incident_type=inc_type, severity=inc_severity,
                title=text[:120], summary=text[:1000], alarm_type=inc_type,
            )
            if note or evidence:
                store.add_evidence(conn, new_id, now, "note", str(evidence or note)[:1000],
                                   payload={"note": note, "evidence": evidence})
            state.emit(
                conn, services, now, "incident_opened",
                f"Manual incident opened: {text[:200]}", severity="warning", incident_id=new_id,
                actor="operator", data={"type": inc_type, "severity": inc_severity}, run_rules=False,
            )
            payload = _incident_payload(conn, new_id)
            payload["now"] = timeutil.iso(now)
            return payload
        # update / acknowledge / resolve / close need an incident.
        incident = _get_incident_for_action(conn, incident_id)
        assert incident is not None
        inc_id = incident["incident_id"]
        if action == "update":
            if incident["status"] == "closed":
                raise HomeSecurityError("Cannot update a closed incident.", "invalid_state", state="closed")
            fields: dict[str, Any] = {"updated_at": int(now)}
            if summary is not None:
                clean = str(summary).strip()
                if not clean:
                    raise HomeSecurityError("summary cannot be blank.", "invalid_input", field="summary")
                fields["summary"] = clean[:1000]
                fields["title"] = clean[:120]
            if severity is not None:
                inc_severity = str(severity).lower()
                if inc_severity not in ("low", "medium", "high", "critical"):
                    raise HomeSecurityError("severity must be low, medium, high or critical.", "invalid_input", field="severity")
                fields["severity"] = inc_severity
            assignments = ", ".join(f"{key} = ?" for key in fields)
            conn.execute(f"UPDATE incidents SET {assignments} WHERE incident_id = ?", (*fields.values(), inc_id))
            text = str(evidence or note or "").strip()
            if text:
                store.add_evidence(conn, inc_id, now, "note", text[:1000], payload={"note": note, "evidence": evidence})
            state.emit(
                conn, services, now, "incident_updated",
                f"Incident {inc_id} updated" + (f": {text[:160]}" if text else "."),
                severity="info", incident_id=inc_id, actor="operator",
                data={"summary_updated": summary is not None, "severity": fields.get("severity"),
                      "note_added": bool(text)}, run_rules=False,
            )
            payload = _incident_payload(conn, inc_id)
            payload["now"] = timeutil.iso(now)
            return payload
        if incident["status"] == "closed":
            raise HomeSecurityError("Incident is already closed.", "invalid_state", state="closed")
        st = store.get_state(conn)
        linked = st.get("incident_id") == inc_id
        if action == "acknowledge":
            if incident["status"] == "acknowledged":
                raise HomeSecurityError("Incident is already acknowledged.", "invalid_state", state="acknowledged")
            if incident["status"] in ("resolved",):
                raise HomeSecurityError("Incident is already resolved.", "invalid_state", state="resolved")
            conn.execute(
                "UPDATE incidents SET status = 'acknowledged', updated_at = ? WHERE incident_id = ?",
                (int(now), inc_id),
            )
            if linked and st["state"] in ("alarm", "escalating"):
                store.update_state(conn, now, state="acknowledged", acknowledged_at=now)
                state.emit(
                    conn, services, now, "alarm_acknowledged",
                    f"Alarm acknowledged by operator for incident {inc_id}.",
                    severity="info", incident_id=inc_id, actor="operator", run_rules=False,
                )
            else:
                state.emit(
                    conn, services, now, "incident_acknowledged",
                    f"Incident {inc_id} acknowledged by operator.",
                    severity="info", incident_id=inc_id, actor="operator", run_rules=False,
                )
            payload = _incident_payload(conn, inc_id)
            payload["now"] = timeutil.iso(now)
            return payload
        # resolve / close
        resolution_text = str(resolution or ("closed by operator" if action == "close" else "resolved by operator")).strip()[:500]
        conn.execute(
            "UPDATE incidents SET status = 'closed', updated_at = ?, closed_at = ?, resolution = ? WHERE incident_id = ?",
            (int(now), int(now), resolution_text, inc_id),
        )
        if linked and st["state"] in ACTIVE_ALARM_STATES:
            store.update_state(
                conn, now, state="resolved", resolved_at=now, mode="disarmed",
                exit_deadline=None, entry_deadline=None, incident_id=inc_id,
            )
            state.emit(
                conn, services, now, "alarm_resolved",
                f"Alarm resolved by operator for incident {inc_id}: {resolution_text}",
                severity="info", incident_id=inc_id, actor="operator", run_rules=False,
            )
        state.emit(
            conn, services, now, "incident_closed",
            f"Incident {inc_id} closed: {resolution_text}",
            severity="info", incident_id=inc_id, actor="operator",
            data={"action": action, "resolution": resolution_text}, run_rules=False,
        )
        payload = _incident_payload(conn, inc_id)
        payload["now"] = timeutil.iso(now)
        return payload


def report(services: Any, incident_id: str | None = None, *, since: str | int | None = None,
           until: str | int | None = None, now: int | None = None) -> dict[str, Any]:
    now = timeutil.parse_now(now)
    with store.open_db(services.data_dir) as conn:
        site = state.require_site(conn)
        state.tick(conn, services, now)
        incident = None
        if incident_id:
            incident = _incident_or_error(conn, incident_id)
        else:
            incident = store.active_incident(conn)
            if incident is None:
                st = store.get_state(conn)
                if st.get("incident_id"):
                    incident = store.get_incident(conn, st["incident_id"])
                if incident is None:
                    latest = store.get_incidents(conn, limit=1)
                    incident = latest[0] if latest else None
        if incident is not None:
            inc_full = _incident_payload(conn, incident["incident_id"])
            events = inc_full["timeline"]
            evidence = inc_full["evidence"]
            sensors = {s["sensor_id"]: s for s in store.get_sensors(conn)}
            call_tree = store.get_call_tree(conn)
            authority = _authority_context(conn, site, inc_full["incident"], include_token=False)
            markdown = reporting.render_incident_report(
                site, inc_full["incident"], events, evidence, sensors, call_tree,
                generated_at=now, authority=authority,
            )
            return {
                "format": "markdown", "incident_id": incident["incident_id"],
                "markdown": markdown, "event_count": len(events),
                "generated_at": timeutil.iso(now), "site": site["name"],
            }
        since_ts = timeutil.parse_bound(since, end=False, field="since")
        until_ts = timeutil.parse_bound(until, end=True, field="until")
        if since_ts is None:
            since_ts = int(now) - 7 * 86400
        if until_ts is None:
            until_ts = int(now)
        if since_ts > until_ts:
            raise HomeSecurityError("since must not be after until.", "invalid_input", field="window")
        rows = conn.execute(
            "SELECT * FROM events WHERE ts >= ? AND ts <= ? ORDER BY ts ASC, event_id ASC",
            (since_ts, until_ts),
        ).fetchall()
        events = [store.event_public(row) for row in rows]
        sensors = store.get_sensors(conn)
        markdown = reporting.render_site_report(
            site, events, sensors, generated_at=now, since=since_ts, until=until_ts,
            state=store.get_state(conn),
        )
        return {
            "format": "markdown", "incident_id": None, "markdown": markdown,
            "event_count": len(events), "generated_at": timeutil.iso(now),
            "site": site["name"], "window": {"since": timeutil.iso(since_ts), "until": timeutil.iso(until_ts)},
        }


# ── users ────────────────────────────────────────────────────────────────────


def _ensure_unique_code(conn, code: str, *, exclude_user: str | None = None) -> None:
    for cred in store.get_credential_material(conn):
        if exclude_user and cred["user_id"] == exclude_user:
            continue
        if security.verify_code(code, cred):
            raise HomeSecurityError("That code is already in use by another credential.", "duplicate_code")


def _user_public(conn, user_id: str) -> dict[str, Any]:
    for user in store.get_users(conn):
        if user["user_id"] == user_id:
            return user
    raise HomeSecurityError(f"Unknown user {user_id!r}.", "unknown_user", user_id=str(user_id)[:60])


def users_action(services: Any, action: str, *, user_id: str | None = None, name: str | None = None,
                 role: str | None = None, code: str | None = None, duress_code: str | None = None,
                 active: bool | None = None, now: int | None = None) -> dict[str, Any]:
    now = timeutil.parse_now(now)
    action = str(action or "list").lower()
    if action not in ("list", "add", "set_code", "remove", "unlock"):
        raise HomeSecurityError("action must be list, add, set_code, remove or unlock.", "invalid_input", field="action")
    with store.open_db(services.data_dir) as conn:
        state.require_site(conn)
        state.tick(conn, services, now)
        if action == "list":
            users = store.get_users(conn)
            for user in users:
                user["created_at_iso"] = timeutil.iso(user.get("created_at"))
                for cred in user["credentials_meta"]:
                    cred["created_at_iso"] = timeutil.iso(cred.get("created_at"))
            return {"now": timeutil.iso(now), "count": len(users), "users": users,
                    "lockout": security.lockout_status(conn, now)}
        if action == "unlock":
            security.reset_lockout(conn)
            state.emit(conn, services, now, "auth_unlocked", "Keypad lockout cleared by operator.",
                       severity="warning", actor="operator", run_rules=False)
            return {"now": timeutil.iso(now), "unlocked": True, "lockout": security.lockout_status(conn, now)}
        if not user_id or not str(user_id).strip():
            raise HomeSecurityError("user_id is required.", "invalid_input", field="user_id")
        uid = slug(user_id, "user")
        if action == "remove":
            existing = store.get_users(conn)
            if not any(u["user_id"] == uid for u in existing):
                raise HomeSecurityError(f"Unknown user {uid!r}.", "unknown_user", user_id=uid)
            conn.execute("UPDATE users SET active = 0 WHERE user_id = ?", (uid,))
            conn.execute("UPDATE credentials SET active = 0 WHERE user_id = ?", (uid,))
            state.emit(
                conn, services, now, "user_removed", f"User {uid} deactivated; their codes no longer work.",
                severity="warning", actor="operator", data={"user_id": uid}, run_rules=False,
            )
            remaining_owners = [u for u in store.get_users(conn) if u["active"] and u["role"] == "owner"]
            return {"now": timeutil.iso(now), "removed": True, "user_id": uid,
                    "owner_warning": not remaining_owners, "user": _user_public(conn, uid)}
        user_role = str(role or ("member" if action == "add" else "")).lower() or None
        if user_role is not None and user_role not in ("owner", "member", "guest"):
            raise HomeSecurityError("role must be owner, member or guest.", "invalid_input", field="role")
        if code is None and duress_code is None:
            raise HomeSecurityError("Provide code and/or duress_code.", "invalid_input", field="code")
        clean_codes: list[tuple[str, str, bool]] = []
        if code is not None:
            clean_codes.append(("primary", security.validate_code(code), False))
        if duress_code is not None:
            clean_codes.append(("duress", security.validate_code(duress_code), True))
        if len({plain for _, plain, _ in clean_codes}) != len(clean_codes):
            raise HomeSecurityError("code and duress_code must be different.", "invalid_input", field="duress_code")
        if action == "add":
            existing = store.get_users(conn)
            if any(u["user_id"] == uid for u in existing):
                raise HomeSecurityError(f"User {uid!r} already exists; use set_code to change codes.", "duplicate_user", user_id=uid)
            for _, plain, _ in clean_codes:
                _ensure_unique_code(conn, plain)
            display = str(name or uid).strip()[:80] or uid
            conn.execute(
                "INSERT INTO users(user_id, name, role, active, created_at) VALUES(?, ?, ?, ?, ?)",
                (uid, display, user_role or "member", int(active if active is not None else True), int(now)),
            )
            for label, plain, is_duress in clean_codes:
                material = security.hash_code(plain)
                conn.execute(
                    """INSERT INTO credentials(user_id, label, duress, hash, salt, iterations, active, created_at)
                       VALUES(?, ?, ?, ?, ?, ?, 1, ?)""",
                    (uid, label, int(is_duress), material["hash"], material["salt"], material["iterations"], int(now)),
                )
                del plain
            state.emit(
                conn, services, now, "user_added", f"User {uid} added with role {user_role or 'member'}.",
                severity="info", actor="operator",
                data={"user_id": uid, "role": user_role or "member", "credentials": len(clean_codes),
                      "duress": any(is_duress for _, _, is_duress in clean_codes)}, run_rules=False,
            )
            return {"now": timeutil.iso(now), "added": True, "user": _user_public(conn, uid), "user_id": uid}
        if action == "set_code":
            existing_user = _user_public(conn, uid)
            for _, plain, _ in clean_codes:
                _ensure_unique_code(conn, plain, exclude_user=uid)
            conn.execute("DELETE FROM credentials WHERE user_id = ?", (uid,))
            for label, plain, is_duress in clean_codes:
                material = security.hash_code(plain)
                conn.execute(
                    """INSERT INTO credentials(user_id, label, duress, hash, salt, iterations, active, created_at)
                       VALUES(?, ?, ?, ?, ?, ?, 1, ?)""",
                    (uid, label, int(is_duress), material["hash"], material["salt"], material["iterations"], int(now)),
                )
                del plain
            updates = ["active = ?"]
            values: list[Any] = [int(active if active is not None else bool(existing_user["active"]))]
            if name is not None:
                updates.append("name = ?")
                values.append(str(name).strip()[:80] or uid)
            if user_role is not None:
                updates.append("role = ?")
                values.append(user_role)
            values.append(uid)
            conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE user_id = ?", tuple(values))
            state.emit(
                conn, services, now, "user_code_set",
                f"Credentials replaced for user {uid}; role {user_role or existing_user['role']}.",
                severity="info", actor="operator",
                data={"user_id": uid, "credentials": len(clean_codes),
                      "duress": any(is_duress for _, _, is_duress in clean_codes)}, run_rules=False,
            )
            return {"now": timeutil.iso(now), "updated": True, "user": _user_public(conn, uid), "user_id": uid}
        raise HomeSecurityError(f"Unsupported action {action!r}.", "invalid_input", field="action")


# ── schedules ────────────────────────────────────────────────────────────────


def _schedule_due(schedule: dict[str, Any], now: int) -> tuple[dict[str, Any] | None, str | None]:
    tz = timeutil.tzinfo(schedule["timezone"])
    local = datetime.fromtimestamp(int(now), tz=tz)
    if local.weekday() not in schedule["days"]:
        return None, None
    hour, minute = (int(part) for part in schedule["at"].split(":"))
    scheduled = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    scheduled_ts = int(scheduled.timestamp())
    window = int(schedule["window_seconds"] or 0)
    if window > 0:
        if not (scheduled_ts <= int(now) < scheduled_ts + window):
            return None, None
    elif int(now) != scheduled_ts:
        return None, None
    sched_date = scheduled.date().isoformat()
    if schedule.get("last_triggered_on") == sched_date:
        return None, None
    return {
        "scheduled_for": timeutil.iso(scheduled_ts),
        "scheduled_date": sched_date,
        "local": local.isoformat(),
    }, sched_date


def schedule_check(services: Any, now: int | None = None) -> dict[str, Any]:
    now = timeutil.parse_now(now)
    entries: list[dict[str, Any]] = []
    with store.open_db(services.data_dir) as conn:
        state.require_site(conn)
        state.tick(conn, services, now)
        schedules = store.get_schedules(conn)
        for schedule in schedules:
            if not schedule["enabled"]:
                continue
            due, sched_date = _schedule_due(schedule, now)
            if due is None:
                continue
            # Mark handled before acting so a failing arm cannot retrigger every minute.
            conn.execute(
                "UPDATE schedules SET last_triggered_on = ?, last_triggered_at = ? WHERE schedule_id = ?",
                (sched_date, int(now), schedule["schedule_id"]),
            )
            actor = f"schedule:{schedule['schedule_id']}"
            result_state: dict[str, Any]
            applied = False
            reason: str | None = None
            if schedule["action"] == "arm":
                st = store.get_state(conn)
                if st["state"] != "idle":
                    result_state = {"state": st["state"], "mode": st["mode"]}
                    reason = f"system_{st['state']}"
                else:
                    try:
                        armed = state.arm(conn, services, now, schedule["mode"], actor=actor)
                        applied = True
                        result_state = {"state": armed["state"], "mode": armed["mode"],
                                        "exit_delay": armed.get("exit_delay")}
                    except HomeSecurityError as exc:
                        result_state = {"state": store.get_state(conn)["state"]}
                        reason = exc.reason
            else:
                disarmed = state.schedule_disarm(conn, services, now, actor)
                applied = bool(disarmed.get("applied"))
                reason = disarmed.get("reason")
                result_state = {"state": disarmed.get("state"), "mode": "disarmed"}
            state.emit(
                conn, services, now, "schedule_applied" if applied else "schedule_skipped",
                f"Schedule {schedule['schedule_id']} ({schedule['action']}"
                + (f" {schedule['mode']}" if schedule.get("mode") else "")
                + f") {'applied' if applied else 'skipped'}" + (f": {reason}" if reason else "."),
                severity="info" if applied else "warning", actor=actor,
                data={"schedule_id": schedule["schedule_id"], "action": schedule["action"],
                      "mode": schedule.get("mode"), "applied": applied, "reason": reason,
                      "scheduled_for": due["scheduled_for"], "result": result_state},
                run_rules=False,
            )
            entries.append({
                "schedule_id": schedule["schedule_id"], "name": schedule["name"],
                "action": schedule["action"], "mode": schedule.get("mode"),
                "at": schedule["at"], "timezone": schedule["timezone"], "days": schedule["days"],
                "scheduled_for": due["scheduled_for"], "applied": applied, "reason": reason,
                "state_after": result_state,
            })
        return {
            "now": timeutil.iso(now),
            "checked": len(schedules),
            "due": len(entries),
            "applied": sum(1 for entry in entries if entry["applied"]),
            "skipped": sum(1 for entry in entries if not entry["applied"]),
            "entries": entries,
            "state": state.state_public(conn, now),
        }