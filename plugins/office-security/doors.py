"""Door state, door events, the alarm-rules engine, modes and end-of-day checks.

Door lock states: ``locked``, ``unlocked`` (until ``unlock_until`` when set), ``held_open``
and ``alarmed``. Door events (forced / held_open / tamper) run through configurable rules
with per-door cooldowns so a flapping sensor cannot flood the alarm log.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from . import db, drivers
from .config import find_door
from .schedules import active_schedule_names
from .util import OfficeError, dumps, iso, loads, parse_now

DOOR_EVENTS = ("forced", "held_open", "closed", "tamper", "sensor_offline", "sensor_online")
OPEN_STATES = ("unlocked", "held_open")
ARMED_MODES = ("after_hours", "secure", "lockdown")


# ── mode resolution ──────────────────────────────────────────────────────────


def mode_definition(config: dict, mode: str) -> dict:
    modes = config.get("modes") or {}
    return modes.get(mode) or modes.get("normal") or {"description": "", "doors": {"*": "normal"}, "allow_groups": []}


def effective_override(config: dict, mode: str, door_id: str) -> str:
    """The override value ('normal' | 'lock' | 'unlock' | 'after_hours') for one door."""
    doors = mode_definition(config, mode).get("doors") or {}
    if door_id in doors:
        return doors[door_id]
    if "*" in doors:
        return doors["*"]
    return "normal"


# ── state rows ───────────────────────────────────────────────────────────────


def ensure_states(conn: Any, config: dict, now: Any) -> None:
    at = iso(now)
    for door in config.get("doors") or []:
        conn.execute(
            "INSERT OR IGNORE INTO door_state (door_id, lock_state, sensor_online, updated_at) VALUES (?, 'locked', 1, ?)",
            (door["id"], at),
        )


def get_state(conn: Any, door_id: str, now: Any) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM door_state WHERE door_id = ?", (door_id,)).fetchone()
    if row is None:
        at = iso(now)
        conn.execute(
            "INSERT INTO door_state (door_id, lock_state, sensor_online, updated_at) VALUES (?, 'locked', 1, ?)",
            (door_id, at),
        )
        row = conn.execute("SELECT * FROM door_state WHERE door_id = ?", (door_id,)).fetchone()
    return {
        "door_id": row["door_id"],
        "lock_state": row["lock_state"],
        "unlock_until": row["unlock_until"],
        "held_since": row["held_since"],
        "sensor_online": bool(row["sensor_online"]),
        "last_event_at": row["last_event_at"],
        "updated_at": row["updated_at"],
    }


def _save_state(conn: Any, door_id: str, *, at: str, **fields: Any) -> None:
    if not fields:
        return
    columns = ", ".join(f"{key} = ?" for key in fields)
    conn.execute(f"UPDATE door_state SET {columns}, updated_at = ? WHERE door_id = ?", (*fields.values(), at, door_id))


def current_lock_state(state: dict, now: Any) -> str:
    """Effective lock state at ``now``: a timed unlock has expired once ``unlock_until`` passes."""
    lock = state.get("lock_state") or "locked"
    until = state.get("unlock_until")
    if lock == "unlocked" and until:
        try:
            if now > parse_now(until):
                return "locked"
        except OfficeError:
            pass
    return lock


def active_alarms(conn: Any, door_id: str | None = None) -> list[dict[str, Any]]:
    if door_id is None:
        rows = conn.execute("SELECT * FROM alarms WHERE status = 'active' ORDER BY id ASC").fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM alarms WHERE status = 'active' AND door_id = ? ORDER BY id ASC", (door_id,)
        ).fetchall()
    return [_alarm_row(row) for row in rows]


def _alarm_row(row: Any) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "ts": row["ts"],
        "rule_id": row["rule_id"],
        "door_id": row["door_id"],
        "kind": row["kind"],
        "severity": row["severity"],
        "message": row["message"],
        "status": row["status"],
        "cleared_at": row["cleared_at"],
    }


def public_door(config: dict, door: dict, state: dict, mode: str, now: Any) -> dict[str, Any]:
    effective = current_lock_state(state, now)
    return {
        "id": door["id"],
        "name": door["name"],
        "zone": door["zone"] or None,
        "exterior": door["exterior"],
        "controller": door["controller"],
        "lock_state": effective,
        "locked": effective == "locked",
        "unlocked": effective in OPEN_STATES,
        "held_open": effective == "held_open",
        "alarmed": effective == "alarmed",
        "sensor_online": state["sensor_online"],
        "unlock_until": state["unlock_until"] if effective == "unlocked" else None,
        "last_event_at": state["last_event_at"],
        "override": effective_override(config, mode, door["id"]),
        "held_open_seconds": door["held_open_seconds"],
    }


def _public(conn: Any, config: dict, door: dict, state: dict, mode: str, now: Any) -> dict[str, Any]:
    item = public_door(config, door, state, mode, now)
    alarm_rows = active_alarms(conn, door["id"])
    item["alarm_count"] = len(alarm_rows)
    item["active_alarms"] = [
        {"id": a["id"], "rule_id": a["rule_id"], "severity": a["severity"], "message": a["message"], "ts": a["ts"]}
        for a in alarm_rows
    ]
    return item


def list_doors(conn: Any, *, now: Any, door_id: str | None = None) -> dict[str, Any]:
    config = db.require_config(conn)
    ensure_states(conn, config, now)
    mode = db.get_mode(conn)["name"]
    doors = [find_door(config, door_id)] if door_id else list(config["doors"])
    rows = []
    for door in doors:
        state = get_state(conn, door["id"], now)
        rows.append(_public(conn, config, door, state, mode, now))
    return {"mode": mode, "count": len(rows), "doors": rows}


# ── device command logging ───────────────────────────────────────────────────


def record_command(conn: Any, at: str, door: dict, command: str, result: drivers.DriverResult) -> None:
    conn.execute(
        "INSERT INTO device_commands (ts, door_id, command, driver, ok, status, detail) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (at, door["id"], command, result.driver, 1 if result.ok else 0, result.status, result.detail),
    )


# ── alarm rules engine ───────────────────────────────────────────────────────


def _raise_alarm(conn: Any, rule: dict, door: dict, message: str, now: Any) -> tuple[dict | None, bool]:
    """Apply one rule with its per-door cooldown. Returns (alarm or None, suppressed)."""
    now_ts = now.timestamp()
    row = conn.execute(
        "SELECT last_fired FROM rule_fires WHERE rule_id = ? AND door_id = ?", (rule["id"], door["id"])
    ).fetchone()
    cooldown = float(rule.get("cooldown_seconds", 0) or 0)
    if row is not None and now_ts - float(row["last_fired"]) < cooldown:
        return None, True
    conn.execute(
        "INSERT INTO rule_fires (rule_id, door_id, last_fired) VALUES (?, ?, ?) "
        "ON CONFLICT(rule_id, door_id) DO UPDATE SET last_fired = excluded.last_fired",
        (rule["id"], door["id"], now_ts),
    )
    at = iso(now)
    cursor = conn.execute(
        "INSERT INTO alarms (ts, rule_id, door_id, kind, severity, message, status) VALUES (?, ?, ?, ?, ?, ?, 'active')",
        (at, rule["id"], door["id"], rule["on"], rule["severity"], message),
    )
    alarm = {
        "id": int(cursor.lastrowid),
        "ts": at,
        "rule_id": rule["id"],
        "door_id": door["id"],
        "kind": rule["on"],
        "severity": rule["severity"],
        "message": message,
        "status": "active",
    }
    db.add_event(
        conn, at, "alarm_raised", door_id=door["id"], actor="rules",
        detail={"alarm_id": alarm["id"], "rule_id": rule["id"], "severity": rule["severity"],
                "kind": rule["on"], "message": message},
    )
    return alarm, False


def _fire_rules(conn: Any, config: dict, door: dict, event_key: str, message: str, now: Any) -> tuple[list[dict], list[str]]:
    raised: list[dict] = []
    suppressed: list[str] = []
    for rule in config.get("rules") or []:
        if rule["on"] != event_key:
            continue
        alarm, was_suppressed = _raise_alarm(conn, rule, door, message, now)
        if alarm is not None:
            raised.append(alarm)
        if was_suppressed:
            suppressed.append(rule["id"])
    return raised, suppressed


# ── door events ──────────────────────────────────────────────────────────────


def apply_door_event(
    services: Any,
    conn: Any,
    *,
    door_id: str,
    event: str,
    seconds_open: int | None = None,
    note: str | None = None,
    now: Any,
) -> dict[str, Any]:
    config = db.require_config(conn)
    door = find_door(config, door_id)
    ensure_states(conn, config, now)
    state = get_state(conn, door["id"], now)
    mode = db.get_mode(conn)["name"]
    at = iso(now)
    kind = str(event or "").strip().lower()
    if kind not in DOOR_EVENTS:
        raise OfficeError(f"Unknown door event '{event}'. Use one of: {', '.join(DOOR_EVENTS)}.", "invalid_input")
    if seconds_open is not None and int(seconds_open) < 0:
        raise OfficeError("seconds_open cannot be negative.", "invalid_input")

    db.add_event(
        conn, at, "door_event", door_id=door["id"], actor="sensor",
        detail={"event": kind, "seconds_open": seconds_open, "note": note},
    )

    alarms: list[dict] = []
    suppressed: list[str] = []
    normal_opening = False
    below_threshold = False
    cleared = 0
    state_fields: dict[str, Any] = {"last_event_at": at}

    if kind == "closed":
        active = active_alarms(conn, door["id"])
        for alarm in active:
            conn.execute("UPDATE alarms SET status = 'cleared', cleared_at = ? WHERE id = ?", (at, alarm["id"]))
        cleared = len(active)
        if cleared:
            db.add_event(conn, at, "alarm_cleared", door_id=door["id"], actor="sensor",
                         detail={"count": cleared, "alarm_ids": [a["id"] for a in active]})
        state_fields.update({"lock_state": "locked", "unlock_until": None, "held_since": None})
    elif kind == "sensor_offline":
        state_fields["sensor_online"] = 0
    elif kind == "sensor_online":
        state_fields["sensor_online"] = 1
    elif kind == "tamper":
        alarms, suppressed = _fire_rules(conn, config, door, "door.tamper",
                                         f"Tamper detected on door '{door['name']}'.", now)
    elif kind == "forced":
        if current_lock_state(state, now) in OPEN_STATES:
            normal_opening = True
        else:
            alarms, suppressed = _fire_rules(conn, config, door, "door.forced",
                                             f"Door '{door['name']}' was forced open.", now)
            state_fields.update({"lock_state": "alarmed", "unlock_until": None})
    elif kind == "held_open":
        threshold = int(door["held_open_seconds"])
        if seconds_open is not None and int(seconds_open) < threshold:
            below_threshold = True
        else:
            duration = f" for {seconds_open} seconds" if seconds_open is not None else ""
            alarms, suppressed = _fire_rules(
                conn, config, door, "door.held_open",
                f"Door '{door['name']}' held open{duration} (limit {threshold} seconds).", now,
            )
            state_fields["lock_state"] = "held_open"
            if not state.get("held_since"):
                state_fields["held_since"] = at
    _save_state(conn, door["id"], at=at, **state_fields)
    if kind == "sensor_offline":
        db.add_event(conn, at, "sensor_offline", door_id=door["id"], actor="sensor", detail={"note": note})

    fresh = get_state(conn, door["id"], now)
    return {
        "door": door["id"],
        "door_name": door["name"],
        "event": kind,
        "at": at,
        "alarm_raised": bool(alarms),
        "alarms": alarms,
        "suppressed_rules": suppressed,
        "normal_opening": normal_opening,
        "below_threshold": below_threshold,
        "alarms_cleared": cleared,
        "door_state": _public(conn, config, door, fresh, mode, now),
    }


# ── modes ────────────────────────────────────────────────────────────────────


def set_mode(services: Any, conn: Any, *, mode: str, by: str | None, note: str | None, now: Any) -> dict[str, Any]:
    config = db.require_config(conn)
    name = str(mode or "").strip().lower()
    if name not in (config.get("modes") or {}):
        raise OfficeError(f"Unknown mode '{mode}'. Available: {', '.join(sorted(config.get('modes') or {}))}.", "invalid_mode")
    ensure_states(conn, config, now)
    at = iso(now)
    previous = db.get_mode(conn)["name"]
    definition = mode_definition(config, name)
    commands: list[dict[str, Any]] = []
    overrides: dict[str, str] = {}
    for door in config["doors"]:
        override = effective_override(config, name, door["id"])
        overrides[door["id"]] = override
        if override not in ("lock", "unlock", "after_hours"):
            continue
        action = "unlock" if override == "unlock" else "lock"
        result = drivers.command(services, door, action, now=now, config=config, note=f"mode:{name}")
        record_command(conn, at, door, action, result)
        if result.ok:
            if action == "lock":
                _save_state(conn, door["id"], at=at, lock_state="locked", unlock_until=None, held_since=None)
            else:
                _save_state(conn, door["id"], at=at, lock_state="unlocked", unlock_until=None, held_since=None)
        commands.append({
            "door": door["id"], "command": action, "ok": result.ok, "driver": result.driver,
            "status": result.status, "detail": result.detail,
        })
    db.set_mode_meta(conn, name, at, by, note)
    failures = sum(1 for item in commands if not item["ok"])
    db.add_event(
        conn, at, "mode_changed", actor=by or "operator",
        detail={"from": previous, "to": name, "note": note, "commands": len(commands), "failures": failures},
    )
    return {
        "mode": name,
        "previous": previous,
        "changed": previous != name,
        "since": at,
        "by": by,
        "note": note,
        "description": definition.get("description") or "",
        "allow_groups": definition.get("allow_groups") or [],
        "overrides": overrides,
        "commands": commands,
    }


def mode_info(conn: Any, now: Any) -> dict[str, Any]:
    config = db.require_config(conn)
    current = db.get_mode(conn)
    name = current["name"]
    definition = mode_definition(config, name)
    return {
        "mode": name,
        "since": current["since"],
        "by": current["by"] or None,
        "note": current["note"] or None,
        "description": definition.get("description") or "",
        "allow_groups": definition.get("allow_groups") or [],
        "overrides": {door["id"]: effective_override(config, name, door["id"]) for door in config["doors"]},
        "available": {key: mode_definition(config, key).get("description") or "" for key in sorted(config["modes"])},
    }


# ── schedule sweep ───────────────────────────────────────────────────────────


def schedule_check(services: Any, conn: Any, *, apply: bool, now: Any, door_id: str | None = None) -> dict[str, Any]:
    config = db.require_config(conn)
    ensure_states(conn, config, now)
    mode = db.get_mode(conn)["name"]
    at = iso(now)
    doors = [find_door(config, door_id)] if door_id else list(config["doors"])
    results: list[dict[str, Any]] = []
    changed = 0
    for door in doors:
        state = get_state(conn, door["id"], now)
        current = current_lock_state(state, now)
        override = effective_override(config, mode, door["id"])
        rule = door["access"]
        schedules = rule.get("schedules") or []
        active: list[str] = []
        if override in ("lock", "after_hours"):
            should = "locked"
        elif override == "unlock":
            should = "unlocked"
        elif not schedules:
            results.append({"door": door["id"], "name": door["name"], "override": override,
                            "current": current, "should_be": None, "action": "skipped",
                            "reason": "no_schedules"})
            continue
        elif not rule.get("scheduled_unlock", True):
            results.append({"door": door["id"], "name": door["name"], "override": override,
                            "current": current, "should_be": None, "action": "skipped",
                            "reason": "scheduled_unlock_disabled"})
            continue
        else:
            active = active_schedule_names(config, schedules, now)
            should = "unlocked" if active else "locked"

        item: dict[str, Any] = {
            "door": door["id"], "name": door["name"], "override": override, "current": current,
            "should_be": should, "active_schedules": active, "action": "none", "ok": None,
        }
        if current != should:
            if not apply:
                item["action"] = "would_unlock" if should == "unlocked" else "would_lock"
            else:
                action = "unlock" if should == "unlocked" else "lock"
                result = drivers.command(services, door, action, now=now, config=config, note="schedule_check")
                record_command(conn, at, door, action, result)
                item["ok"] = result.ok
                item["driver"] = result.driver
                if result.ok:
                    fields: dict[str, Any] = {"lock_state": "unlocked" if action == "unlock" else "locked"}
                    fields.update({"unlock_until": None, "held_since": None})
                    _save_state(conn, door["id"], at=at, **fields)
                    item["action"] = "unlocked" if action == "unlock" else "locked"
                    changed += 1
                    db.add_event(conn, at, "schedule_action", door_id=door["id"], actor="schedule",
                                 detail={"action": action, "driver": result.driver, "override": override})
                else:
                    item["action"] = "failed"
                    item["detail"] = result.detail
        results.append(item)

    counts = {
        "unlocked": sum(1 for r in results if r["action"] == "unlocked"),
        "locked": sum(1 for r in results if r["action"] == "locked"),
        "unchanged": sum(1 for r in results if r["action"] == "none"),
        "skipped": sum(1 for r in results if r["action"] == "skipped"),
        "failed": sum(1 for r in results if r["action"] == "failed"),
    }
    return {"at": at, "mode": mode, "applied": bool(apply), "changed": changed, "results": results, "counts": counts}


# ── closing checklist ────────────────────────────────────────────────────────


def closing_check(conn: Any, *, lights_off: bool | None, now: Any) -> dict[str, Any]:
    config = db.require_config(conn)
    ensure_states(conn, config, now)
    at = iso(now)
    mode = db.get_mode(conn)["name"]
    checks: list[dict[str, Any]] = []

    unlocked: list[str] = []
    offline: list[str] = []
    for door in config["doors"]:
        state = get_state(conn, door["id"], now)
        if current_lock_state(state, now) != "locked":
            unlocked.append(door["name"])
        if not state["sensor_online"]:
            offline.append(door["name"])
    checks.append({
        "id": "doors_locked", "label": "All doors locked", "ok": not unlocked,
        "detail": "All doors report locked." if not unlocked else f"Not locked: {', '.join(unlocked)}.",
    })
    armed = mode in ARMED_MODES
    checks.append({
        "id": "after_hours_armed", "label": "After-hours mode armed", "ok": armed,
        "detail": f"Mode is {mode}." if armed else
                  f"Mode is {mode}; set after_hours (or secure / lockdown) before closing.",
    })
    on_site = conn.execute("SELECT id, name FROM visitors WHERE status = 'on_site' ORDER BY id").fetchall()
    checks.append({
        "id": "visitors_out", "label": "All visitors checked out", "ok": not on_site,
        "detail": "No visitors on site." if not on_site else
                  "Still on site: " + ", ".join(f"{row['name']} ({row['id']})" for row in on_site) + ".",
    })
    checks.append({
        "id": "sensors_online", "label": "All door sensors online", "ok": not offline,
        "detail": "All door sensors report online." if not offline else f"Sensors offline: {', '.join(offline)}.",
    })
    if lights_off is True:
        checks.append({"id": "lights_off", "label": "Lights off", "ok": True,
                       "detail": "Caller attests the lights are off."})
    elif lights_off is False:
        checks.append({"id": "lights_off", "label": "Lights off", "ok": False,
                       "detail": "Caller reports the lights are still on."})
    else:
        checks.append({"id": "lights_off", "label": "Lights off", "ok": False,
                       "detail": "Lights were not attested (pass lights_off=true once visually verified)."})

    failed = [check["id"] for check in checks if not check["ok"]]
    passed = not failed
    result = {"passed": passed, "at": at, "mode": mode, "checks": checks, "failed": failed}
    db.add_event(conn, at, "closing_check", actor="closing", detail={"passed": passed, "failed": failed})
    db.set_json_meta(conn, "last_closing_check", result)
    return result