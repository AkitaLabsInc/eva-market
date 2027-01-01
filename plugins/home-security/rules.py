"""Rule normalisation, built-in response rules and trigger matching.

A rule has a trigger (event kind plus optional zone/sensor/life-safety/type filters) and
an ordered list of actions: notify (webhook/ntfy), siren, lights, escalate. The engine
enforces a per-rule cooldown and deduplicates by rule + trigger context.
"""

from __future__ import annotations

import re
from typing import Any

from .constants import (
    BUILTIN_RULE_PREFIX,
    DEFAULT_NOTIFY_COOLDOWN,
    DEFAULT_RULE_COOLDOWN,
    DEVICE_KINDS,
)
from .errors import HomeSecurityError

TRIGGER_KINDS = (
    "alarm", "panic", "sensor_open", "sensor_tripped", "sensor_closed",
    "sensor_clear", "sensor_tamper", "sensor_offline", "battery_low",
    "duress_disarm", "escalating", "entry_delay_started", "armed", "disarm",
    "device_command", "sensor_trip", "arm_failed",
)
_ACTION_TYPES = ("notify", "siren", "lights", "escalate")
_NOTIFY_TARGETS = ("all", "notifiers", "contacts", "owner")

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slug(value: object, fallback: str = "item", *, max_len: int = 48) -> str:
    text = _SLUG_RE.sub("_", str(value or "").strip().casefold()).strip("_")
    text = text[:max_len] or fallback
    if not text[0].isalpha():
        text = f"{fallback}_{text}"
    return text


def _as_int(value: object, field: str, *, minimum: int | None = None, maximum: int | None = None,
            default: int | None = None) -> int:
    if value is None:
        if default is None:
            raise HomeSecurityError(f"{field} is required.", "invalid_config", field=field)
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
        raise HomeSecurityError(f"{field} must be an integer.", "invalid_config", field=field)
    number = int(value)
    if minimum is not None and number < minimum:
        raise HomeSecurityError(f"{field} must be at least {minimum}.", "invalid_config", field=field)
    if maximum is not None and number > maximum:
        raise HomeSecurityError(f"{field} must be at most {maximum}.", "invalid_config", field=field)
    return number


def _as_bool(value: object, field: str, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "yes", "on", "1"):
        return True
    if isinstance(value, str) and value.strip().lower() in ("false", "no", "off", "0"):
        return False
    raise HomeSecurityError(f"{field} must be true or false.", "invalid_config", field=field)


def _url(value: object, field: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not value.strip():
        raise HomeSecurityError(f"{field} must be an http:// or https:// URL.", "invalid_config", field=field)
    text = value.strip()
    if not text.startswith(("http://", "https://")):
        raise HomeSecurityError(f"{field} must start with http:// or https://.", "invalid_config", field=field)
    return text


def normalize_trigger(value: object) -> dict[str, Any]:
    """Normalise a trigger string or mapping into a validated dict."""
    if isinstance(value, str):
        raw: dict[str, Any] = {"kind": value}
    elif isinstance(value, dict):
        raw = dict(value)
    else:
        raise HomeSecurityError("rule.trigger must be a string or an object.", "invalid_config", field="trigger")
    kind = raw.get("kind") or raw.get("event") or raw.get("event_kind")
    if not isinstance(kind, str) or not kind.strip():
        raise HomeSecurityError("rule.trigger.kind is required.", "invalid_config", field="trigger.kind")
    kind = kind.strip().lower()
    if kind not in TRIGGER_KINDS:
        raise HomeSecurityError(
            f"Unknown rule trigger kind {kind!r}. Allowed: {', '.join(sorted(set(TRIGGER_KINDS)))}.",
            "invalid_config", field="trigger.kind",
        )
    trigger: dict[str, Any] = {"kind": kind}
    zone = raw.get("zone") or raw.get("zone_id")
    if zone is not None:
        trigger["zone"] = str(zone).strip()
    sensor = raw.get("sensor") or raw.get("sensor_id")
    if sensor is not None:
        trigger["sensor"] = str(sensor).strip()
    if "life_safety" in raw and raw["life_safety"] is not None:
        trigger["life_safety"] = _as_bool(raw["life_safety"], "trigger.life_safety")
    if raw.get("alarm_type") is not None:
        trigger["alarm_type"] = str(raw["alarm_type"]).strip().lower()
    return trigger


def _no_unknown(data: dict[str, Any], allowed: set[str], context: str) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise HomeSecurityError(
            f"Unknown field(s) in {context}: {', '.join(unknown)}.",
            "invalid_config", field=context,
        )


def normalize_action(value: object) -> dict[str, Any]:
    """Normalise a string shorthand or mapping into a validated action."""
    if isinstance(value, str):
        raw: dict[str, Any] = {"type": value}
    elif isinstance(value, dict):
        raw = dict(value)
    else:
        raise HomeSecurityError("rule action must be a string or an object.", "invalid_config", field="actions")
    kind = raw.get("type") or raw.get("action")
    if not isinstance(kind, str) or kind.strip().lower() not in _ACTION_TYPES:
        raise HomeSecurityError(
            f"Unknown rule action type {kind!r}. Allowed: notify, siren, lights, escalate.",
            "invalid_config", field="actions.type",
        )
    kind = kind.strip().lower()
    if kind == "notify":
        _no_unknown(raw, {"type", "action", "target", "notifier", "url", "title", "message", "priority"}, "notify action")
        action: dict[str, Any] = {"type": "notify"}
        target = raw.get("target")
        if target is not None:
            target = str(target).strip()
            if target not in _NOTIFY_TARGETS and not target.startswith("notifier:"):
                # A bare configured notifier id is also accepted.
                action["notifier"] = target
                action["target"] = "notifier"
            elif target.startswith("notifier:"):
                action["notifier"] = target.split(":", 1)[1].strip()
                action["target"] = "notifier"
            else:
                action["target"] = target
        if raw.get("notifier") is not None:
            action["notifier"] = str(raw["notifier"]).strip()
        if raw.get("url") is not None:
            action["url"] = _url(raw["url"], "notify.url")
        for key in ("title", "message", "priority"):
            if raw.get(key) is not None:
                action[key] = str(raw[key]).strip()
        action.setdefault("target", "all")
        return action
    if kind == "siren":
        _no_unknown(raw, {"type", "action", "device", "devices", "pattern", "duration_seconds"}, "siren action")
        action = {"type": "siren", "pattern": str(raw.get("pattern") or "pulse").lower()}
        if action["pattern"] not in ("on", "off", "pulse"):
            raise HomeSecurityError("siren pattern must be on, off or pulse.", "invalid_config", field="pattern")
        if raw.get("device") is not None:
            action["device"] = str(raw["device"]).strip()
        if raw.get("devices") is not None:
            if not isinstance(raw["devices"], list):
                raise HomeSecurityError("siren.devices must be a list.", "invalid_config", field="devices")
            action["devices"] = [str(item).strip() for item in raw["devices"] if str(item).strip()]
        if raw.get("duration_seconds") is not None:
            action["duration_seconds"] = _as_int(raw["duration_seconds"], "duration_seconds", minimum=1, maximum=600)
        return action
    if kind == "lights":
        _no_unknown(raw, {"type", "action", "device", "devices", "state", "brightness"}, "lights action")
        action = {"type": "lights", "state": str(raw.get("state") or "on").lower()}
        if action["state"] not in ("on", "off"):
            raise HomeSecurityError("lights state must be on or off.", "invalid_config", field="state")
        devices: list[str] = []
        if raw.get("device") is not None:
            devices.append(str(raw["device"]).strip())
        if raw.get("devices") is not None:
            if not isinstance(raw["devices"], list):
                raise HomeSecurityError("lights.devices must be a list.", "invalid_config", field="devices")
            devices.extend(str(item).strip() for item in raw["devices"] if str(item).strip())
        if devices:
            action["devices"] = devices
        if raw.get("brightness") is not None:
            action["brightness"] = _as_int(raw["brightness"], "brightness", minimum=0, maximum=100)
        return action
    _no_unknown(raw, {"type", "action"}, "escalate action")
    return {"type": "escalate"}


def normalize_rule(raw: object, index: int = 0, *, builtin: bool = False) -> dict[str, Any]:
    """Validate one rule object and return its stored form."""
    if not isinstance(raw, dict):
        raise HomeSecurityError("Each rule must be an object.", "invalid_config", field="rules")
    rule_id = raw.get("id") or raw.get("rule_id")
    if rule_id is None:
        rule_id = f"{BUILTIN_RULE_PREFIX}{index + 1}" if builtin else f"rule_{index + 1}"
    rule_id = slug(rule_id, "rule")
    if not builtin and rule_id.startswith(BUILTIN_RULE_PREFIX) and raw.get("id") is None:
        rule_id = f"rule_{index + 1}"
    name = str(raw.get("name") or rule_id)
    trigger = normalize_trigger(raw.get("trigger") if isinstance(raw.get("trigger"), (dict, str)) else raw)
    actions_raw = raw.get("actions")
    if not isinstance(actions_raw, list) or not actions_raw:
        raise HomeSecurityError(f"Rule {rule_id!r} needs at least one action.", "invalid_config", field="actions")
    actions = [normalize_action(action) for action in actions_raw]
    cooldown = _as_int(
        raw.get("cooldown_seconds", raw.get("cooldown")), "cooldown_seconds",
        minimum=0, maximum=86400, default=DEFAULT_RULE_COOLDOWN,
    )
    priority = _as_int(raw.get("priority"), "priority", minimum=0, maximum=1000, default=100)
    enabled = _as_bool(raw.get("enabled"), "enabled", default=True)
    return {
        "id": rule_id,
        "name": name,
        "trigger": trigger,
        "actions": actions,
        "cooldown_seconds": cooldown,
        "priority": priority,
        "enabled": enabled,
        "builtin": bool(builtin),
    }


def default_rules() -> list[dict[str, Any]]:
    """Sensible built-in response rules. Site config can override any id."""
    specs: list[dict[str, Any]] = [
        {
            "id": "builtin_life_safety", "name": "Life-safety alarm: siren, lights, urgent notify",
            "trigger": {"kind": "alarm", "life_safety": True},
            "actions": [
                {"type": "siren", "pattern": "pulse"},
                {"type": "lights", "state": "on", "brightness": 100},
                {"type": "notify", "target": "all", "title": "Life-safety alarm", "priority": "critical"},
            ],
            "cooldown_seconds": 15, "priority": 10,
        },
        {
            "id": "builtin_intrusion", "name": "Intrusion alarm: siren, lights, notify",
            "trigger": {"kind": "alarm", "life_safety": False},
            "actions": [
                {"type": "siren", "pattern": "pulse"},
                {"type": "lights", "state": "on", "brightness": 100},
                {"type": "notify", "target": "all", "title": "Intrusion alarm", "priority": "high"},
            ],
            "cooldown_seconds": 30, "priority": 20,
        },
        {
            "id": "builtin_duress", "name": "Silent duress alert (no siren)",
            "trigger": {"kind": "duress_disarm"},
            "actions": [
                {"type": "notify", "target": "all", "title": "Silent duress alarm", "priority": "urgent",
                 "message": "A duress code was entered at {site_name}. The system was disarmed silently. Check on the occupants and call emergency services."},
            ],
            "cooldown_seconds": 30, "priority": 15,
        },
        {
            "id": "builtin_escalating", "name": "Escalation notice",
            "trigger": {"kind": "escalating"},
            "actions": [
                {"type": "notify", "target": "all", "title": "Alarm escalated — action required", "priority": "urgent"},
            ],
            "cooldown_seconds": 30, "priority": 30,
        },
        {
            "id": "builtin_tamper", "name": "Sensor tamper notice",
            "trigger": {"kind": "sensor_tamper"},
            "actions": [{"type": "notify", "target": "all", "title": "Sensor tamper", "priority": "high"}],
            "cooldown_seconds": 300, "priority": 60,
        },
        {
            "id": "builtin_offline", "name": "Sensor offline notice",
            "trigger": {"kind": "sensor_offline"},
            "actions": [{"type": "notify", "target": "all", "title": "Sensor offline", "priority": "default"}],
            "cooldown_seconds": 600, "priority": 70,
        },
        {
            "id": "builtin_battery", "name": "Low sensor battery notice",
            "trigger": {"kind": "battery_low"},
            "actions": [{"type": "notify", "target": "all", "title": "Low sensor battery", "priority": "low"}],
            "cooldown_seconds": 3600, "priority": 80,
        },
    ]
    return [normalize_rule(spec, index, builtin=True) for index, spec in enumerate(specs)]


def merge_rules(custom: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge built-ins with config rules; a custom rule replaces a built-in of the same id."""
    defaults = default_rules()
    seen: set[str] = set()
    for rule in custom:
        if rule["id"] in seen:
            raise HomeSecurityError(f"Duplicate rule id {rule['id']!r}.", "invalid_config", field="rules")
        seen.add(rule["id"])
    custom_by_id = {rule["id"]: rule for rule in custom}
    merged: list[dict[str, Any]] = []
    emitted: set[str] = set()
    for rule in defaults:
        replacement = custom_by_id.get(rule["id"])
        if replacement is not None:
            item = dict(replacement)
            item["builtin"] = True  # still occupies a built-in slot; disable instead of delete
            merged.append(item)
            emitted.add(rule["id"])
        else:
            merged.append(rule)
    for rule in custom:
        if rule["id"] not in emitted:
            merged.append(rule)
    return merged


def rule_matches(rule: dict[str, Any], event: dict[str, Any]) -> bool:
    """Whether a stored event satisfies a rule's trigger filters."""
    trigger = rule.get("trigger") or {}
    kind = str(trigger.get("kind") or "")
    event_kind = str(event.get("kind") or "")
    if kind == "sensor_trip":
        if event_kind not in ("sensor_open", "sensor_tripped"):
            return False
    elif kind == "sensor_clear":
        if event_kind not in ("sensor_closed", "sensor_clear"):
            return False
    elif event_kind != kind:
        return False
    if trigger.get("zone") and event.get("zone_id") != trigger["zone"]:
        return False
    if trigger.get("sensor") and event.get("sensor_id") != trigger["sensor"]:
        return False
    data = event.get("data") or {}
    if "life_safety" in trigger:
        if bool(data.get("life_safety")) is not bool(trigger["life_safety"]):
            return False
    if trigger.get("alarm_type") and str(data.get("alarm_type") or "").lower() != trigger["alarm_type"]:
        return False
    return True


# Device kinds referenced by siren/lights actions are validated when the action executes,
# not here: a site may legitimately add devices later. Keep import for callers that validate
# site device kinds alongside rule actions.
__all__ = [
    "TRIGGER_KINDS", "DEVICE_KINDS", "default_rules", "merge_rules", "normalize_action",
    "normalize_rule", "normalize_trigger", "rule_matches", "slug",
]