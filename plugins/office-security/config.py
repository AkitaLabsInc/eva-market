"""Site configuration: parse, validate, normalise and import.

The config file is JSON or YAML. ``normalize_config`` turns a raw mapping into the one
canonical shape stored in the plugin database: site, doors (with access rules), schedules,
badges, keyholders, muster points, modes, alarm rules and escalation timers.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import db
from .schedules import parse_clock, parse_days, validate_schedule
from .util import OfficeError, iso, parse_expiry, parse_now

MODES = ("normal", "lockdown", "shelter", "secure", "after_hours")
OVERRIDES = ("normal", "lock", "unlock", "after_hours")
BADGE_STATUSES = ("active", "suspended", "lost", "revoked")
SEVERITIES = ("info", "warning", "critical")
RULE_EVENTS = ("door.forced", "door.held_open", "door.tamper")

# Common emergency numbers by ISO country code; anything unlisted defaults to 112.
COUNTRY_EMERGENCY: dict[str, str] = {
    "US": "911", "CA": "911",
    "GB": "999", "UK": "999", "IE": "999", "HK": "999", "SG": "999", "MY": "999", "AE": "999", "KE": "999",
    "AU": "000",
    "NZ": "111",
    "JP": "119", "KR": "119",
    "CN": "110", "IN": "112", "BR": "190", "MX": "911", "ZA": "10111",
    "DE": "112", "FR": "112", "ES": "112", "IT": "112", "NL": "112", "BE": "112", "AT": "112",
    "CH": "112", "SE": "112", "NO": "112", "DK": "112", "FI": "112", "PL": "112", "PT": "112",
    "GR": "112", "CZ": "112", "RO": "112", "HU": "112", "BG": "112", "HR": "112", "SI": "112",
    "SK": "112", "EE": "112", "LV": "112", "LT": "112", "LU": "112", "IS": "112", "MT": "112", "CY": "112",
}


def default_emergency(country: str | None) -> str:
    code = (country or "").strip().upper()
    return COUNTRY_EMERGENCY.get(code, "112")


# ── small coercion helpers ───────────────────────────────────────────────────


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _as_int(value: object, field: str, errors: list[str], *, default: int | None = None, minimum: int | None = None) -> int | None:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        errors.append(f"{field} must be an integer, got a boolean.")
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        errors.append(f"{field} must be an integer, got {value!r}.")
        return default
    if minimum is not None and number < minimum:
        errors.append(f"{field} must be at least {minimum}.")
        return default
    return number


def _str_list(value: object, field: str, errors: list[str]) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, (list, tuple)):
        result: list[str] = []
        for item in value:
            text = _text(item)
            if not text:
                errors.append(f"{field} contains an empty value.")
                continue
            if text not in result:
                result.append(text)
        return result
    errors.append(f"{field} must be a string or list of strings.")
    return []


def _default_groups(role: str) -> list[str]:
    role = role.strip() or "employee"
    groups = [role]
    plural = role + ("es" if role.endswith(("s", "x", "ch", "sh")) else "s")
    if plural not in groups:
        groups.append(plural)
    return groups


# ── dial plan & modes & rules ────────────────────────────────────────────────


def _dial_plan(raw: dict, site_raw: dict, country: str, errors: list[str]) -> dict[str, str]:
    base = default_emergency(country)
    source = raw.get("dial_plan") if raw.get("dial_plan") is not None else site_raw.get("dial_plan")
    if source is None:
        return {"emergency": base, "police": base, "fire": base, "medical": base}
    if isinstance(source, str):
        number = source.strip()
        if not number:
            errors.append("dial_plan is empty.")
            return {"emergency": base, "police": base, "fire": base, "medical": base}
        return {"emergency": number, "police": number, "fire": number, "medical": number}
    if not isinstance(source, dict):
        errors.append("dial_plan must be a string or an object of service -> number.")
        return {"emergency": base, "police": base, "fire": base, "medical": base}
    emergency = _text(source.get("emergency")) or base
    plan = {"emergency": emergency, "police": emergency, "fire": emergency, "medical": emergency}
    for key in ("police", "fire", "medical", "security"):
        if source.get(key) not in (None, ""):
            number = _text(source.get(key))
            if not number:
                errors.append(f"dial_plan.{key} is empty.")
                continue
            plan[key] = number
    return plan


def _normalize_schedules(raw: object, site_timezone: str, errors: list[str]) -> dict[str, dict]:
    result: dict[str, dict] = {}
    if raw is None:
        return result
    if not isinstance(raw, dict):
        errors.append("schedules must be an object of name -> schedule.")
        return result
    for raw_name, body in raw.items():
        name = _text(raw_name)
        if not name:
            errors.append("A schedule name is empty.")
            continue
        if isinstance(body, list):
            body = {"windows": body}
        if not isinstance(body, dict):
            errors.append(f"Schedule '{name}' must be an object (or a list of windows).")
            continue
        windows: list[dict] = []
        raw_windows = body.get("windows") or []
        if not isinstance(raw_windows, list):
            errors.append(f"Schedule '{name}': windows must be a list.")
            raw_windows = []
        for index, window in enumerate(raw_windows):
            if not isinstance(window, dict):
                errors.append(f"Schedule '{name}' window {index + 1}: must be an object.")
                continue
            try:
                days = parse_days(window.get("days"))
            except OfficeError as exc:
                errors.append(f"Schedule '{name}' window {index + 1}: {exc}")
                continue
            try:
                start = parse_clock(window.get("start"), field=f"schedule '{name}' start")
                end = parse_clock(window.get("end"), field=f"schedule '{name}' end")
            except OfficeError as exc:
                errors.append(f"Schedule '{name}' window {index + 1}: {exc}")
                continue
            if start == end:
                errors.append(f"Schedule '{name}' window {index + 1}: start and end must differ.")
                continue
            windows.append({
                "days": days,
                "start": f"{start // 60:02d}:{start % 60:02d}" if start < 1440 else "24:00",
                "end": f"{end // 60:02d}:{end % 60:02d}" if end < 1440 else "24:00",
            })
        raw_holidays = body.get("holidays") or []
        holidays: list[str] = []
        if not isinstance(raw_holidays, list):
            errors.append(f"Schedule '{name}': holidays must be a list of YYYY-MM-DD dates.")
        else:
            holidays = [_text(item) for item in raw_holidays if _text(item)]
        schedule = {
            "timezone": _text(body.get("timezone") or body.get("tz")) or None,
            "windows": windows,
            "holidays": holidays,
        }
        try:
            validate_schedule(schedule, site_timezone=site_timezone, name=name)
        except OfficeError as exc:
            errors.append(str(exc))
            continue
        result[name] = schedule
    return result


def _normalize_rule(raw_rule: object, door_id: str, schedule_names: set[str], errors: list[str]) -> dict:
    rule_raw = raw_rule if isinstance(raw_rule, dict) else {}
    if raw_rule is not None and not isinstance(raw_rule, dict):
        errors.append(f"Door '{door_id}': access rule must be an object.")
    rule: dict[str, Any] = {
        "groups": _str_list(rule_raw.get("groups", rule_raw.get("group")), f"Door '{door_id}' access groups", errors),
        "schedules": _str_list(rule_raw.get("schedules", rule_raw.get("schedule")), f"Door '{door_id}' access schedules", errors),
        "clearance": _as_int(rule_raw.get("clearance", rule_raw.get("min_clearance", 0)), f"Door '{door_id}' clearance", errors, default=0, minimum=0),
        "anti_passback": bool(rule_raw.get("anti_passback", False)),
        "escort_required": bool(rule_raw.get("escort_required", False)),
        "scheduled_unlock": bool(rule_raw.get("scheduled_unlock", True)),
    }
    if "after_hours_groups" in rule_raw:
        rule["after_hours_groups"] = _str_list(rule_raw.get("after_hours_groups"), f"Door '{door_id}' after_hours_groups", errors)
    else:
        rule["after_hours_groups"] = list(rule["groups"])
    for name in rule["schedules"]:
        if name not in schedule_names:
            errors.append(f"Door '{door_id}' references unknown schedule '{name}'.")
    return rule


def _default_modes(doors: list[dict]) -> dict[str, dict]:
    exterior = [door["id"] for door in doors if door["exterior"]]
    return {
        "normal": {
            "description": "Normal operations: each door follows its own access rule.",
            "doors": {"*": "normal"},
            "allow_groups": [],
        },
        "lockdown": {
            "description": "Every door locked; only badges in allow_groups may use a locked door.",
            "doors": {"*": "lock"},
            "allow_groups": [],
        },
        "shelter": {
            "description": "Shelter in place: exterior doors locked, interior doors follow normal rules.",
            "doors": {"*": "normal", **{door_id: "lock" for door_id in exterior}},
            "allow_groups": [],
        },
        "secure": {
            "description": "Premises secured: every door locked.",
            "doors": {"*": "lock"},
            "allow_groups": [],
        },
        "after_hours": {
            "description": "After hours: door rules apply after_hours_groups and ignore schedules.",
            "doors": {"*": "after_hours"},
            "allow_groups": [],
        },
    }


def _normalize_modes(raw: object, doors: list[dict], errors: list[str]) -> dict[str, dict]:
    modes = _default_modes(doors)
    door_ids = {door["id"] for door in doors}
    if raw is None:
        return modes
    if not isinstance(raw, dict):
        errors.append("modes must be an object.")
        return modes
    for raw_name, body in raw.items():
        name = _text(raw_name)
        if name not in MODES:
            errors.append(f"Unknown mode '{name}'. Valid modes: {', '.join(MODES)}.")
            continue
        if not isinstance(body, dict):
            errors.append(f"Mode '{name}' must be an object.")
            continue
        mode = dict(modes[name])
        if "description" in body:
            mode["description"] = _text(body["description"])
        if "allow_groups" in body or "groups" in body:
            mode["allow_groups"] = _str_list(body.get("allow_groups", body.get("groups")), f"Mode '{name}' allow_groups", errors)
        if "doors" in body or "door_overrides" in body:
            raw_doors = body.get("doors", body.get("door_overrides"))
            if not isinstance(raw_doors, dict):
                errors.append(f"Mode '{name}': doors must be an object of door id -> override.")
            else:
                overrides: dict[str, str] = {}
                for door_key, value in raw_doors.items():
                    key = _text(door_key)
                    if key != "*" and key not in door_ids:
                        errors.append(f"Mode '{name}' references unknown door '{key}'.")
                        continue
                    override = _text(value).lower()
                    if override not in OVERRIDES:
                        errors.append(
                            f"Mode '{name}' door '{key}': override must be one of {', '.join(OVERRIDES)}."
                        )
                        continue
                    overrides[key] = override
                mode["doors"] = overrides
        modes[name] = mode
    return modes


def _normalize_rules(raw: object, errors: list[str]) -> list[dict]:
    if raw is None:
        return [
            {"id": "forced-door", "on": "door.forced", "severity": "critical", "cooldown_seconds": 60},
            {"id": "held-open", "on": "door.held_open", "severity": "warning", "cooldown_seconds": 300},
            {"id": "tamper", "on": "door.tamper", "severity": "critical", "cooldown_seconds": 300},
        ]
    if not isinstance(raw, list):
        errors.append("rules must be a list.")
        return []
    rules: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            errors.append(f"Rule {index + 1}: must be an object.")
            continue
        rule_id = _text(item.get("id")) or f"rule-{index + 1}"
        if rule_id in seen:
            errors.append(f"Duplicate rule id '{rule_id}'.")
            continue
        on = _text(item.get("on") or item.get("event")).lower()
        if on and not on.startswith("door."):
            on = f"door.{on}"
        if on not in RULE_EVENTS:
            errors.append(f"Rule '{rule_id}': on must be one of {', '.join(RULE_EVENTS)}.")
            continue
        default_severity = "critical" if on in ("door.forced", "door.tamper") else "warning"
        severity = _text(item.get("severity")).lower() or default_severity
        if severity not in SEVERITIES:
            errors.append(f"Rule '{rule_id}': severity must be one of {', '.join(SEVERITIES)}.")
            continue
        cooldown = _as_int(item.get("cooldown_seconds", item.get("cooldown", 60)), f"Rule '{rule_id}' cooldown", errors, default=60, minimum=0)
        seen.add(rule_id)
        rules.append({"id": rule_id, "on": on, "severity": severity, "cooldown_seconds": cooldown if cooldown is not None else 60})
    return rules


def _normalize_keyholders(raw: object, errors: list[str]) -> list[dict]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        errors.append("keyholders must be a list.")
        return []
    entries: list[tuple[int, int, dict]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            errors.append(f"Keyholder {index + 1}: must be an object.")
            continue
        name = _text(item.get("name"))
        phone = _text(item.get("phone"))
        if not name:
            errors.append(f"Keyholder {index + 1}: name is required.")
            continue
        if not phone:
            errors.append(f"Keyholder '{name}': phone is required.")
            continue
        priority = _as_int(item.get("priority", item.get("order", index)), f"Keyholder '{name}' priority", errors, default=index, minimum=0)
        entry = {
            "name": name,
            "role": _text(item.get("role")),
            "phone": phone,
            "alt_phone": _text(item.get("alt_phone") or item.get("alternate") or item.get("alternate_phone")) or None,
            "email": _text(item.get("email")) or None,
            "priority": priority if priority is not None else index,
        }
        entries.append((entry["priority"], index, entry))
    entries.sort(key=lambda row: (row[0], row[1]))
    return [
        {"order": order, **{k: v for k, v in entry.items() if k != "priority"}}
        for order, (_, _, entry) in enumerate(entries, start=1)
    ]


def _normalize_muster_points(raw: object, errors: list[str]) -> list[dict]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        errors.append("muster_points must be a list.")
        return []
    points: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            errors.append(f"Muster point {index + 1}: must be a string or an object.")
            continue
        name = _text(item.get("name"))
        if not name:
            errors.append(f"Muster point {index + 1}: name is required.")
            continue
        point_id = _text(item.get("id")) or f"MP-{index + 1}"
        if point_id in seen:
            errors.append(f"Duplicate muster point id '{point_id}'.")
            continue
        seen.add(point_id)
        points.append({"id": point_id, "name": name, "location": _text(item.get("location")) or None})
    return points


# ── doors ────────────────────────────────────────────────────────────────────


def _normalize_doors(raw: Any, access_rules: dict, schedule_names: set[str], errors: list[str]) -> list[dict]:
    if not isinstance(raw, list) or not raw:
        errors.append("doors must be a non-empty list of door objects.")
        return []
    doors: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if isinstance(item, str):
            item = {"id": item}
        if not isinstance(item, dict):
            errors.append(f"Door {index + 1}: must be an object or a door id string.")
            continue
        door_id = _text(item.get("id") or item.get("door"))
        if not door_id:
            errors.append(f"Door {index + 1}: id is required.")
            continue
        if door_id in seen:
            errors.append(f"Duplicate door id '{door_id}'.")
            continue
        seen.add(door_id)
        rule_source = item.get("access", item.get("rule"))
        if rule_source is None and door_id in access_rules:
            rule_source = access_rules[door_id]
        rule = _normalize_rule(rule_source, door_id, schedule_names, errors)
        unlock_seconds = _as_int(item.get("unlock_seconds", 5), f"Door '{door_id}' unlock_seconds", errors, default=5, minimum=1)
        held_open = _as_int(item.get("held_open_seconds", 60), f"Door '{door_id}' held_open_seconds", errors, default=60, minimum=1)
        doors.append({
            "id": door_id,
            "name": _text(item.get("name")) or door_id,
            "zone": _text(item.get("zone")),
            "exterior": bool(item.get("exterior", True)),
            "controller": _text(item.get("controller")) or None,
            "reader": _text(item.get("reader")) or None,
            "unlock_seconds": unlock_seconds if unlock_seconds is not None else 5,
            "held_open_seconds": held_open if held_open is not None else 60,
            "access": rule,
        })
    extra = [key for key in access_rules if key not in seen]
    for key in extra:
        errors.append(f"access_rules references unknown door '{key}'.")
    return doors


# ── badges / holders ─────────────────────────────────────────────────────────


def _normalize_badges(raw: dict, errors: list[str]) -> list[dict]:
    holder_map: dict[str, dict] = {}
    raw_holders = raw.get("holders") or []
    if not isinstance(raw_holders, list):
        errors.append("holders must be a list.")
        raw_holders = []
    for index, item in enumerate(raw_holders):
        if not isinstance(item, dict):
            continue
        holder_id = _text(item.get("id") or item.get("holder_id"))
        if not holder_id:
            errors.append(f"Holder {index + 1}: id is required.")
            continue
        holder_map[holder_id] = item

    raw_badges = raw.get("badges") or []
    if not isinstance(raw_badges, list):
        errors.append("badges must be a list.")
        return []
    badges: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(raw_badges):
        if isinstance(item, str):
            item = {"id": item}
        if not isinstance(item, dict):
            errors.append(f"Badge {index + 1}: must be an object or a badge id string.")
            continue
        badge_id = _text(item.get("id") or item.get("badge"))
        if not badge_id:
            errors.append(f"Badge {index + 1}: id is required.")
            continue
        if badge_id in seen:
            errors.append(f"Duplicate badge id '{badge_id}'.")
            continue
        seen.add(badge_id)
        raw_holder = item.get("holder", item.get("holder_id"))
        holder = holder_map.get(_text(raw_holder))
        holder_name = _text(item.get("holder_name") or item.get("name"))
        if not holder_name and holder:
            holder_name = _text(holder.get("name"))
        if not holder_name and raw_holder is not None:
            holder_name = _text(raw_holder)
        role = _text(item.get("role")) or (_text(holder.get("role")) if holder else "") or "employee"
        raw_groups = item.get("groups", item.get("group"))
        if raw_groups is None and holder:
            raw_groups = holder.get("groups", holder.get("group"))
        groups = _str_list(raw_groups, f"Badge '{badge_id}' groups", errors) if raw_groups is not None else _default_groups(role)
        raw_clearance = item.get("clearance", item.get("level"))
        if raw_clearance is None and holder:
            raw_clearance = holder.get("clearance", holder.get("level"))
        clearance = _as_int(raw_clearance, f"Badge '{badge_id}' clearance", errors, default=0, minimum=0)
        raw_expires = item.get("expires", item.get("expiry", item.get("expires_at")))
        if raw_expires is None and holder:
            raw_expires = holder.get("expires", holder.get("expiry", holder.get("expires_at")))
        expires_text: str | None = None
        if raw_expires not in (None, ""):
            try:
                moment, date_only = parse_expiry(_text(raw_expires), field=f"Badge '{badge_id}' expires")
            except OfficeError as exc:
                errors.append(str(exc))
                moment = None
            if moment is not None:
                expires_text = _text(raw_expires) if date_only else iso(moment)
        status = (_text(item.get("status")) or (_text(holder.get("status")) if holder else "") or "active").lower()
        if status not in BADGE_STATUSES:
            errors.append(f"Badge '{badge_id}': status must be one of {', '.join(BADGE_STATUSES)}.")
            continue
        badges.append({
            "id": badge_id,
            "holder": holder_name or "Unassigned",
            "role": role,
            "groups": groups,
            "clearance": clearance if clearance is not None else 0,
            "expires": expires_text,
            "status": status,
            "escort": _text(item.get("escort")) or None,
        })
    return badges


def _normalize_escalation_timers(raw: dict, site_raw: dict, errors: list[str]) -> dict[str, int]:
    source = raw.get("escalation") if raw.get("escalation") is not None else site_raw.get("escalation")
    source = source if isinstance(source, dict) else {}
    timers: dict[str, int] = {}
    defaults = {"keyholder_ack_seconds": 60, "next_keyholder_seconds": 60, "authority_call_seconds": 120}
    for key, default in defaults.items():
        value = _as_int(source.get(key, default), f"escalation.{key}", errors, default=default, minimum=0)
        timers[key] = value if value is not None else default
    return timers


# ── top-level normalisation ──────────────────────────────────────────────────


def normalize_config(raw: object) -> dict[str, Any]:
    """Validate a raw config mapping and return the canonical stored shape."""
    if not isinstance(raw, dict):
        raise OfficeError("Configuration must be a JSON/YAML object.", "invalid_config")
    errors: list[str] = []
    raw_site = raw.get("site")
    if isinstance(raw_site, str):
        raw_site = {"name": raw_site}
    site_raw = raw_site if isinstance(raw_site, dict) else {}

    name = _text(site_raw.get("name")) or "Unnamed site"
    timezone_name = _text(site_raw.get("timezone") or site_raw.get("tz")) or "UTC"
    try:
        from .schedules import zone as _zone

        _zone(timezone_name)
    except OfficeError as exc:
        errors.append(str(exc))
        timezone_name = "UTC"
    country = _text(site_raw.get("country")).upper()
    dial_plan = _dial_plan(raw, site_raw, country, errors)
    schedules = _normalize_schedules(raw.get("schedules"), timezone_name, errors)
    access_rules = raw.get("access_rules")
    if access_rules is None:
        access_rules = {}
    elif not isinstance(access_rules, dict):
        errors.append("access_rules must be an object of door id -> rule.")
        access_rules = {}
    doors = _normalize_doors(raw.get("doors"), access_rules, set(schedules), errors)
    badges = _normalize_badges(raw, errors)
    keyholders = _normalize_keyholders(
        raw.get("keyholders") if raw.get("keyholders") is not None else raw.get("call_tree"), errors
    )
    muster_points = _normalize_muster_points(raw.get("muster_points"), errors)
    modes = _normalize_modes(raw.get("modes"), doors, errors)
    rules = _normalize_rules(raw.get("rules"), errors)
    escalation = _normalize_escalation_timers(raw, site_raw, errors)
    visitor_clearance = _as_int(raw.get("visitor_clearance", site_raw.get("visitor_clearance", 0)), "visitor_clearance", errors, default=0, minimum=0)
    visitor_hours = _as_int(raw.get("visitor_default_hours", site_raw.get("visitor_default_hours", 8)), "visitor_default_hours", errors, default=8, minimum=1)

    if errors:
        first = errors[0]
        more = f" (+{len(errors) - 1} more)" if len(errors) > 1 else ""
        raise OfficeError(f"Invalid configuration: {first}{more}", "invalid_config", detail=first, errors=len(errors))

    return {
        "site": {
            "name": name,
            "address": _text(site_raw.get("address")),
            "country": country,
            "timezone": timezone_name,
            "dial_plan": dial_plan,
        },
        "doors": doors,
        "schedules": schedules,
        "badges": badges,
        "keyholders": keyholders,
        "muster_points": muster_points,
        "modes": modes,
        "rules": rules,
        "escalation": escalation,
        "visitor_clearance": visitor_clearance if visitor_clearance is not None else 0,
        "visitor_default_hours": visitor_hours if visitor_hours is not None else 8,
    }


# ── parsing & import ─────────────────────────────────────────────────────────


def parse_config_text(text: str, filename: str = "") -> object:
    """Parse JSON or YAML config text according to the filename / first character."""
    lowered = (filename or "").lower()
    stripped = text.lstrip()
    if lowered.endswith(".json"):
        try:
            return json.loads(text)
        except ValueError as exc:
            raise OfficeError(f"Configuration is not valid JSON: {exc}", "invalid_config") from exc
    if lowered.endswith((".yaml", ".yml")):
        return _parse_yaml(text)
    if stripped.startswith(("{", "[", '"')) or stripped[:1].isdigit():
        try:
            return json.loads(text)
        except ValueError:
            pass
    return _parse_yaml(text)


def _parse_yaml(text: str) -> object:
    try:
        import yaml  # type: ignore
    except ImportError as exc:
        raise OfficeError(
            "PyYAML is not installed, so YAML configuration cannot be read. Use JSON instead.",
            "yaml_unavailable",
        ) from exc
    try:
        return yaml.safe_load(text)
    except Exception as exc:  # yaml.YAMLError, or anything the unsafe loader would raise? safe_load only.
        raise OfficeError(f"Configuration is not valid YAML: {exc}", "invalid_config") from exc


def import_config(services: Any, conn: Any, path: str, now: Any) -> dict[str, Any]:
    """Read a config file through Eva's read policy, validate it and persist it."""
    target = _text(path)
    if not target:
        raise OfficeError("path is required.", "invalid_input")
    refusal = services.policy.check_read(target)
    if refusal:
        raise OfficeError(f"Configuration read refused: {refusal}", "read_denied")
    file = Path(target)
    if not file.is_file():
        raise OfficeError(f"Configuration file not found: {target}", "config_missing")
    try:
        text = file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise OfficeError(f"Could not read configuration file: {exc}", "config_read_failed") from exc
    raw = parse_config_text(text, file.name)
    config = normalize_config(raw)
    at = iso(now)

    revision = int(db.get_meta(conn, "config_revision", "0") or "0") + 1

    # Preserve runtime status overrides across a re-import (deleting a badge cascades).
    saved_overrides = conn.execute(
        "SELECT badge_id, status, note, updated_at FROM badge_overrides"
    ).fetchall()
    conn.execute("DELETE FROM badges WHERE source = 'config'")
    for badge in config["badges"]:
        conn.execute(
            "INSERT OR REPLACE INTO badges (id, holder, role, groups, clearance, expires, status, escort, source, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'config', ?)",
            (
                badge["id"], badge["holder"], badge["role"], db.dumps(badge["groups"]), badge["clearance"],
                badge["expires"], badge["status"], badge["escort"], at,
            ),
        )
    for row in saved_overrides:
        if conn.execute("SELECT 1 FROM badges WHERE id = ?", (row["badge_id"],)).fetchone():
            conn.execute(
                "INSERT OR REPLACE INTO badge_overrides (badge_id, status, note, updated_at) VALUES (?, ?, ?, ?)",
                (row["badge_id"], row["status"], row["note"], row["updated_at"]),
            )
    for door in config["doors"]:
        conn.execute(
            "INSERT OR IGNORE INTO door_state (door_id, lock_state, sensor_online, updated_at) VALUES (?, 'locked', 1, ?)",
            (door["id"], at),
        )

    db.set_json_meta(conn, "config", config)
    db.set_meta(conn, "config_revision", str(revision))
    db.set_meta(conn, "config_imported_at", at)
    db.set_meta(conn, "config_source", target)
    mode = db.get_mode(conn)["name"]
    if mode not in config["modes"]:
        db.set_mode_meta(conn, "normal", at, "office_import", "mode unavailable in imported config")
    db.add_event(
        conn, at, "config_imported",
        detail={"site": config["site"]["name"], "doors": len(config["doors"]),
                "badges": len(config["badges"]), "revision": revision, "source": target},
    )
    return {
        "imported": True,
        "site": config["site"]["name"],
        "timezone": config["site"]["timezone"],
        "country": config["site"]["country"] or None,
        "doors": len(config["doors"]),
        "schedules": len(config["schedules"]),
        "badges": len(config["badges"]),
        "keyholders": len(config["keyholders"]),
        "muster_points": len(config["muster_points"]),
        "modes": sorted(config["modes"]),
        "rules": len(config["rules"]),
        "dial_plan": config["site"]["dial_plan"],
        "revision": revision,
        "source": target,
        "imported_at": at,
    }


def find_door(config: dict, door_id: str) -> dict:
    for door in config.get("doors") or []:
        if door["id"] == door_id:
            return door
    raise OfficeError(f"Unknown door '{door_id}'. Known doors: {', '.join(d['id'] for d in config.get('doors') or []) or 'none'}.", "unknown_door")


def door_index(config: dict) -> dict[str, dict]:
    return {door["id"]: door for door in config.get("doors") or []}