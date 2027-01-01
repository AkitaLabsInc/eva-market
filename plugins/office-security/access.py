"""Badge-swipe access decisions.

A swipe is evaluated in a fixed order so the denial reason is stable and auditable:

1. door exists, then badge exists (``unknown_badge``);
2. badge status (``lost`` / ``suspended`` / ``revoked``);
3. expiry (``expired``);
4. the active mode's door override:
   - ``unlock``  -> valid badge allowed without further rule checks;
   - ``lock``    -> denied ``mode_restricted`` unless the badge's groups intersect the
                    mode's ``allow_groups`` (then the normal rule still applies);
   - ``after_hours`` -> groups from the rule's ``after_hours_groups``, no schedule check;
   - ``normal``  -> groups, clearance (``no_clearance``), schedules (``not_in_schedule``),
                    escort (``escort_required``), anti-passback (``anti_passback_violation``).
5. An allowed swipe records presence, the anti-passback direction, and asks the device
   driver to unlock the door for ``door.unlock_seconds``.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from . import db, drivers, doors, people
from .config import find_door
from .doors import effective_override, ensure_states, get_state, mode_definition, record_command, _save_state
from .schedules import schedule_is_open
from .util import OfficeError, iso, parse_expiry

BADGE_QUERY = (
    "SELECT b.*, o.status AS override_status, o.note AS override_note, o.updated_at AS override_at "
    "FROM badges b LEFT JOIN badge_overrides o ON o.badge_id = b.id "
)


def badge_from_row(row: Any) -> dict[str, Any]:
    status = row["override_status"] or row["status"]
    return {
        "id": row["id"],
        "holder": row["holder"],
        "role": row["role"],
        "groups": db.loads(row["groups"], []) or [],
        "clearance": int(row["clearance"]),
        "expires": row["expires"],
        "status": status,
        "base_status": row["status"],
        "escort": row["escort"],
        "source": row["source"],
        "status_note": row["override_note"],
        "status_updated_at": row["override_at"],
    }


def find_badge(conn: Any, badge_id: str) -> dict[str, Any] | None:
    row = conn.execute(BADGE_QUERY + "WHERE b.id = ?", (str(badge_id).strip(),)).fetchone()
    return badge_from_row(row) if row is not None else None


def badge_public(badge: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": badge["id"], "holder": badge["holder"], "role": badge["role"], "groups": badge["groups"],
        "clearance": badge["clearance"], "status": badge["status"], "expires": badge["expires"],
        "escort": badge["escort"],
    }


def badge_is_expired(badge: dict[str, Any], now: Any) -> bool:
    expires = badge.get("expires")
    if not expires:
        return False
    moment, _date_only = parse_expiry(str(expires), field="expires")
    return bool(moment is not None and now > moment)


def last_direction(conn: Any, badge_id: str, door_id: str) -> str | None:
    row = conn.execute(
        "SELECT direction FROM last_direction WHERE badge_id = ? AND door_id = ?", (badge_id, door_id)
    ).fetchone()
    return row["direction"] if row is not None else None


def resolve_direction(conn: Any, badge_id: str, door_id: str, requested: str | None) -> str:
    value = str(requested or "auto").strip().lower()
    if value not in ("auto", "in", "out"):
        raise OfficeError("direction must be 'in', 'out' or 'auto'.", "invalid_input")
    if value != "auto":
        return value
    return "out" if last_direction(conn, badge_id, door_id) == "in" else "in"


def _in_groups(badge_groups: list[str], allowed: list[str]) -> bool:
    """Whether a badge is in a non-empty allow list ('*' matches every badge)."""
    if not allowed:
        return False
    if "*" in allowed:
        return True
    return bool(set(allowed) & set(badge_groups))


def evaluate_rule(
    config: dict[str, Any],
    conn: Any,
    rule: dict[str, Any],
    badge: dict[str, Any],
    door: dict[str, Any],
    direction: str,
    now: Any,
    *,
    groups_field: str = "groups",
    enforce_schedule: bool = True,
) -> tuple[bool, str, str]:
    """Return (allowed, reason, detail) for one door rule against a valid badge."""
    allowed_groups = list(rule.get(groups_field) or [])
    if allowed_groups and not _in_groups(badge["groups"], allowed_groups):
        return False, "no_clearance", f"badge groups {badge['groups']} are not in {groups_field} {allowed_groups}"
    required_clearance = int(rule.get("clearance", 0) or 0)
    if int(badge.get("clearance", 0) or 0) < required_clearance:
        return False, "no_clearance", f"clearance {badge['clearance']} is below the required {required_clearance}"
    if enforce_schedule and rule.get("schedules"):
        site_tz = config["site"]["timezone"]
        schedules = config.get("schedules") or {}
        opened = any(
            schedule_is_open(schedules[name], site_tz, now)
            for name in rule["schedules"]
            if name in schedules
        )
        if not opened:
            return False, "not_in_schedule", f"outside schedule(s): {', '.join(rule['schedules'])}"
    if rule.get("escort_required") and not badge.get("escort"):
        return False, "escort_required", "this door requires an escort and the badge has none assigned"
    if rule.get("anti_passback"):
        previous = last_direction(conn, badge["id"], door["id"])
        if direction == "in" and previous == "in":
            return False, "anti_passback_violation", "badge is already inside at this door (no exit recorded)"
        if direction == "out" and previous != "in":
            return False, "anti_passback_violation", "no matching entry on record for this door"
    return True, "allowed", ""


def _door_ref(door: dict[str, Any]) -> dict[str, Any]:
    return {"id": door["id"], "name": door["name"], "zone": door["zone"] or None}


def swipe(
    services: Any,
    conn: Any,
    *,
    badge_id: str,
    door_id: str,
    direction: str = "auto",
    now: Any,
) -> dict[str, Any]:
    config = db.require_config(conn)
    door = find_door(config, door_id)
    ensure_states(conn, config, now)
    at = iso(now)
    requested = str(direction or "auto").strip().lower()
    if requested not in ("auto", "in", "out"):
        raise OfficeError("direction must be 'in', 'out' or 'auto'.", "invalid_input")
    mode = db.get_mode(conn)["name"]
    override = effective_override(config, mode, door["id"])
    badge = find_badge(conn, badge_id)

    def deny(reason: str, detail: str, badge_pub: dict[str, Any] | None, dir_value: str) -> dict[str, Any]:
        seq = db.add_event(
            conn, at, "access_denied", door_id=door["id"], badge_id=str(badge_id), actor=(badge or {}).get("holder"),
            detail={"reason": reason, "direction": dir_value, "mode": mode, "override": override, "detail": detail},
        )
        return {
            "allowed": False, "reason": reason, "detail": detail, "badge": badge_pub,
            "door": _door_ref(door), "direction": dir_value, "at": at, "mode": mode,
            "override": override, "event_seq": seq, "unlock": None,
        }

    if badge is None:
        dir_value = requested if requested in ("in", "out") else "in"
        return deny("unknown_badge", f"no badge '{badge_id}' is enrolled", None, dir_value)

    dir_value = resolve_direction(conn, badge["id"], door["id"], requested)
    badge_pub = badge_public(badge)

    status = badge["status"]
    if status == "lost":
        return deny("lost", "badge is reported lost", badge_pub, dir_value)
    if status == "suspended":
        return deny("suspended", "badge is suspended", badge_pub, dir_value)
    if status == "revoked":
        return deny("revoked", "badge is revoked", badge_pub, dir_value)
    if status != "active":
        return deny("suspended", f"badge status is '{status}'", badge_pub, dir_value)
    if badge_is_expired(badge, now):
        return deny("expired", f"badge expired at {badge['expires']}", badge_pub, dir_value)

    rule = door["access"]
    allow_detail = ""
    if override == "unlock":
        allowed, reason, detail = True, "allowed", "door is held unlocked by the active mode"
        allow_detail = detail
    elif override == "lock":
        allow_groups = mode_definition(config, mode).get("allow_groups") or []
        if not _in_groups(badge["groups"], allow_groups):
            return deny("mode_restricted", f"mode '{mode}' locks this door and the badge is not in allow_groups", badge_pub, dir_value)
        allowed, reason, detail = evaluate_rule(config, conn, rule, badge, door, dir_value, now)
        allow_detail = detail or f"allowed in mode '{mode}'"
    elif override == "after_hours":
        allowed, reason, detail = evaluate_rule(
            config, conn, rule, badge, door, dir_value, now, groups_field="after_hours_groups", enforce_schedule=False
        )
        allow_detail = detail or "allowed in after_hours mode"
    else:
        allowed, reason, detail = evaluate_rule(config, conn, rule, badge, door, dir_value, now)
        allow_detail = detail or "allowed"

    if not allowed:
        return deny(reason, detail, badge_pub, dir_value)

    seq = db.add_event(
        conn, at, "access_allowed", door_id=door["id"], badge_id=badge["id"], actor=badge["holder"],
        detail={"direction": dir_value, "mode": mode, "override": override, "detail": allow_detail},
    )
    conn.execute(
        "INSERT INTO last_direction (badge_id, door_id, direction, at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(badge_id, door_id) DO UPDATE SET direction = excluded.direction, at = excluded.at",
        (badge["id"], door["id"], dir_value, at),
    )
    people.record_swipe_presence(conn, badge=badge, direction=dir_value, door_id=door["id"], at=at)

    result = drivers.command(
        services, door, "unlock", now=now, config=config,
        hold_seconds=door["unlock_seconds"], note=f"swipe:{badge['id']}",
    )
    record_command(conn, at, door, "unlock", result)
    unlock_info = {"issued": bool(result.ok), "driver": result.driver, "status": result.status, "detail": result.detail}
    if result.ok:
        _save_state(
            conn, door["id"], at=at, lock_state="unlocked",
            unlock_until=iso(now + timedelta(seconds=int(door["unlock_seconds"]))), held_since=None,
        )
        db.add_event(conn, at, "unlock_issued", door_id=door["id"], badge_id=badge["id"], actor="door",
                     detail={"driver": result.driver, "seconds": door["unlock_seconds"]})
    else:
        db.add_event(conn, at, "unlock_failed", door_id=door["id"], badge_id=badge["id"], actor="door",
                     detail={"driver": result.driver, "detail": result.detail})
    fresh = get_state(conn, door["id"], now)
    return {
        "allowed": True, "reason": "allowed", "detail": allow_detail, "badge": badge_pub,
        "door": _door_ref(door), "direction": dir_value, "at": at, "mode": mode,
        "override": override, "event_seq": seq, "unlock": unlock_info,
        "door_state": doors._public(conn, config, door, fresh, mode, now),
    }