"""Site overview and the panic button orchestration."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from . import db, doors, drivers, escalation, people
from .doors import active_alarms, current_lock_state, ensure_states, get_state
from .util import OfficeError, iso, parse_expiry


def site_overview(conn: Any, services: Any, now: Any) -> dict[str, Any]:
    """A compact dashboard of the configured site and its live state."""
    config = db.get_config(conn)
    if config is None:
        return {
            "configured": False,
            "hint": "No site configuration imported yet. Use office_import with a JSON or YAML config path.",
        }
    ensure_states(conn, config, now)
    mode = db.get_mode(conn)
    site = config["site"]
    door_rows = []
    for door in config["doors"]:
        state = get_state(conn, door["id"], now)
        door_rows.append((door, current_lock_state(state, now), state["sensor_online"]))
    unlocked = [door["name"] for door, lock, _ in door_rows if lock != "locked"]
    alarmed = [door["name"] for door, lock, _ in door_rows if lock == "alarmed"]
    offline = [door["name"] for door, _, online in door_rows if not online]

    badge_rows = people.list_badges(conn, now=now)["badges"]
    badge_counts = {"total": len(badge_rows), "active": 0, "suspended": 0, "lost": 0, "revoked": 0, "expired": 0}
    for badge in badge_rows:
        key = badge["status"] if badge["status"] in badge_counts else "active"
        badge_counts[key] += 1
        if badge["expired"]:
            badge_counts["expired"] += 1
    presence = people.presence_summary(conn)
    visitor_rows = conn.execute("SELECT * FROM visitors").fetchall()
    on_site_visitors = [row for row in visitor_rows if row["status"] == "on_site"]
    expected_visitors = [row for row in visitor_rows if row["status"] == "expected"]
    overdue_visitors = 0
    for row in visitor_rows:
        if row["status"] in ("expected", "on_site") and row["expires_at"]:
            try:
                moment, _ = parse_expiry(row["expires_at"])
            except OfficeError:
                moment = None
            if moment is not None and now > moment:
                overdue_visitors += 1

    open_incidents = conn.execute("SELECT COUNT(*) AS n FROM incidents WHERE status != 'closed'").fetchone()["n"]
    alarms = active_alarms(conn)
    closing = db.get_json_meta(conn, "last_closing_check")
    return {
        "configured": True,
        "site": {
            "name": site["name"], "address": site.get("address") or None,
            "country": site.get("country") or None, "timezone": site["timezone"],
            "dial_plan": site.get("dial_plan"),
        },
        "mode": {"name": mode["name"], "since": mode["since"], "by": mode["by"] or None,
                 "note": mode["note"] or None},
        "doors": {
            "total": len(door_rows), "unlocked": unlocked, "alarmed": alarmed, "sensors_offline": offline,
        },
        "badges": badge_counts,
        "presence": {"total": presence["total"], "counts": presence["counts"]},
        "visitors": {"on_site": len(on_site_visitors), "expected": len(expected_visitors),
                     "overdue": overdue_visitors},
        "open_incidents": int(open_incidents),
        "active_alarms": [
            {"id": alarm["id"], "rule_id": alarm["rule_id"], "door_id": alarm["door_id"],
             "severity": alarm["severity"], "message": alarm["message"], "ts": alarm["ts"]}
            for alarm in alarms
        ],
        "keyholders": [{"order": kh["order"], "name": kh["name"], "role": kh.get("role") or None}
                        for kh in config.get("keyholders") or []],
        "muster_points": config.get("muster_points") or [],
        "escalation_timers": config.get("escalation") or {},
        "alarm_rules": config.get("rules") or [],
        "device_driver": drivers.driver_name(services),
        "config": {"revision": int(db.get_meta(conn, "config_revision", "0") or "0"),
                   "imported_at": db.get_meta(conn, "config_imported_at"),
                   "source": db.get_meta(conn, "config_source")},
        "last_closing_check": closing,
    }


def panic(
    services: Any, conn: Any, *, kind: str = "duress", location: str | None = None,
    note: str | None = None, lockdown: bool = False, now: Any,
) -> dict[str, Any]:
    """Raise a panic alarm, optionally lock down, and return the escalation plan + token."""
    db.require_config(conn)
    at = iso(now)
    chosen = str(kind or "duress").strip().lower()
    if chosen not in ("duress", "intrusion", "medical", "fire", "other"):
        raise OfficeError("panic kind must be one of: duress, intrusion, medical, fire, other.", "invalid_input")
    message = f"Panic alarm ({chosen})" + (f" at {location}" if location else "")
    db.add_event(conn, at, "panic", actor="panic_button",
                 detail={"kind": chosen, "location": location, "note": note,
                         "lockdown_requested": bool(lockdown)})
    cursor = conn.execute(
        "INSERT INTO alarms (ts, rule_id, door_id, kind, severity, message, status) "
        "VALUES (?, 'panic', NULL, 'panic', 'critical', ?, 'active')",
        (at, message),
    )
    alarm_id = int(cursor.lastrowid)
    db.add_event(conn, at, "alarm_raised", actor="panic",
                 detail={"alarm_id": alarm_id, "rule_id": "panic", "severity": "critical",
                         "kind": "panic", "message": message})
    lockdown_result = None
    if lockdown:
        lockdown_result = doors.set_mode(
            services, conn, mode="lockdown", by="office_panic", note=f"panic: {chosen}", now=now
        )
    plan = escalation.build_plan(
        services, conn, kind=chosen, location=location, note=note, panic=True, now=now
    )
    return {
        "panic": {"at": at, "kind": chosen, "location": location or None, "note": note or None,
                  "alarm_id": alarm_id, "severity": "critical", "message": message},
        "lockdown": lockdown_result,
        "plan": plan,
    }