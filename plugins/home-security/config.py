"""Site configuration import: JSON/YAML in, validated and hashed configuration out.

Input files are read only after ``services.policy.check_read`` allows the absolute path.
Plaintext user codes exist only while this module hashes them; the returned structure and
everything written to SQLite contain PBKDF2 material, never the original code.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from . import dialplan, rules, security, timeutil
from .constants import (
    ALLOWED_TOKEN_ENVS,
    ARM_MODES,
    DEFAULT_ENTRY_DELAY,
    DEFAULT_ESCALATION_DELAY,
    DEFAULT_EXIT_DELAY,
    DEFAULT_LIFE_SAFETY_ESCALATION_DELAY,
    DEFAULT_SCHEDULE_WINDOW_SECONDS,
    DEFAULT_SIREN_PULSE_SECONDS,
    DEFAULT_SUPERVISION_SECONDS,
    DEVICE_KINDS,
    LIFE_SAFETY_TYPES,
    SENSOR_TYPES,
    ZONE_KINDS,
)
from .errors import HomeSecurityError
from .rules import slug

MAX_CONFIG_BYTES = 2_000_000

_ZONE_ALIASES = {
    "entry": "entry_exit", "exit": "entry_exit", "entry/exit": "entry_exit",
    "entry-exit": "entry_exit", "entryexit": "entry_exit", "door": "entry_exit",
    "boundary": "perimeter", "outside": "perimeter", "outdoor": "outdoor",
    "inside": "interior", "motion": "interior", "interior_motion": "interior",
    "24h": "life_safety", "24-hour": "life_safety", "24_hour": "life_safety",
    "life-safety": "life_safety", "lifesafety": "life_safety", "life": "life_safety",
    "general": "custom", "other": "custom",
}
_SENSOR_ALIASES = {
    "door": "door", "door_sensor": "door", "contact": "contact", "door_window": "contact",
    "window": "window", "motion": "motion", "motion_detector": "motion", "pir": "motion",
    "glass": "glass", "glass_break": "glass", "smoke": "smoke", "smoke_detector": "smoke",
    "co": "co", "carbon_monoxide": "co", "co_detector": "co", "water": "water",
    "flood": "water", "leak": "water", "moisture": "water", "water_leak": "water",
    "panic": "panic", "panic_button": "panic", "freeze": "freeze", "freeze_detector": "freeze",
    "heat": "heat", "heat_detector": "heat", "vibration": "vibration", "shock": "vibration",
    "other": "other",
}
_DAY_NAMES = {
    "mon": 0, "monday": 0, "tue": 1, "tues": 1, "tuesday": 1, "wed": 2,
    "wednesday": 2, "thu": 3, "thur": 3, "thurs": 3, "thursday": 3, "fri": 4,
    "friday": 4, "sat": 5, "saturday": 5, "sun": 6, "sunday": 6,
}
_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


# ── scalar helpers ───────────────────────────────────────────────────────────


def _int(value: object, field: str, *, minimum: int = 0, maximum: int = 86400,
         default: int | None = None) -> int:
    if value is None:
        if default is None:
            raise HomeSecurityError(f"{field} is required.", "invalid_config", field=field)
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
        raise HomeSecurityError(f"{field} must be an integer.", "invalid_config", field=field)
    number = int(value)
    if number < minimum or number > maximum:
        raise HomeSecurityError(f"{field} must be between {minimum} and {maximum}.", "invalid_config", field=field)
    return number


def _bool(value: object, field: str, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "yes", "on", "1"):
        return True
    if isinstance(value, str) and value.strip().lower() in ("false", "no", "off", "0"):
        return False
    raise HomeSecurityError(f"{field} must be true or false.", "invalid_config", field=field)


def _url(value: object, field: str, *, required: bool = False) -> str | None:
    if value is None or value == "":
        if required:
            raise HomeSecurityError(f"{field} is required and must be an http:// or https:// URL.", "invalid_config", field=field)
        return None
    if not isinstance(value, str) or not value.strip():
        raise HomeSecurityError(f"{field} must be an http:// or https:// URL.", "invalid_config", field=field)
    text = value.strip()
    if not (text.startswith("http://") or text.startswith("https://")):
        raise HomeSecurityError(f"{field} must start with http:// or https://.", "invalid_config", field=field)
    return text


def _token_env(value: object, field: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or value.strip() not in ALLOWED_TOKEN_ENVS:
        raise HomeSecurityError(
            f"{field} must be one of: {', '.join(ALLOWED_TOKEN_ENVS)}.",
            "invalid_config", field=field,
        )
    return value.strip()


def _modes(value: object, field: str, *, default: list[str]) -> list[str]:
    if value is None:
        values = list(default)
    elif isinstance(value, str):
        values = [part.strip() for part in value.replace(",", " ").split() if part.strip()]
    elif isinstance(value, list):
        values = [str(part).strip().lower() for part in value if str(part).strip()]
    else:
        raise HomeSecurityError(f"{field} must be a list of modes.", "invalid_config", field=field)
    unknown = [mode for mode in values if mode not in ARM_MODES]
    if unknown:
        raise HomeSecurityError(
            f"{field} has unknown mode(s): {', '.join(sorted(set(unknown)))}. Allowed: {', '.join(ARM_MODES)}.",
            "invalid_config", field=field,
        )
    # Preserve canonical order and drop duplicates.
    seen = set(values)
    return [mode for mode in ARM_MODES if mode in seen]


# ── file reading / parsing ───────────────────────────────────────────────────


def load_config_file(services: Any, path: str, now: int) -> dict[str, Any]:
    """Read and normalise a site config file, enforcing Eva's read policy."""
    if not isinstance(path, str) or not path.strip():
        raise HomeSecurityError("A site config path is required.", "invalid_input")
    target = Path(path).expanduser()
    if not target.is_absolute():
        target = Path.cwd() / target
    target = target.resolve()
    refusal = services.policy.check_read(str(target))
    if refusal:
        raise HomeSecurityError(str(refusal), "read_denied", path=str(target))
    if not target.exists():
        raise HomeSecurityError(f"Site config not found: {target}", "file_not_found", path=str(target))
    if not target.is_file():
        raise HomeSecurityError(f"Site config is not a file: {target}", "file_not_found", path=str(target))
    try:
        size = target.stat().st_size
    except OSError as exc:
        raise HomeSecurityError(f"Cannot read site config: {exc}", "file_not_found", path=str(target)) from exc
    if size > MAX_CONFIG_BYTES:
        raise HomeSecurityError(
            f"Site config is {size} bytes; the limit is {MAX_CONFIG_BYTES} bytes.",
            "config_too_large", bytes=size,
        )
    try:
        text = target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise HomeSecurityError("Site config is not valid UTF-8 text.", "invalid_config", field="encoding") from exc
    except OSError as exc:
        raise HomeSecurityError(f"Cannot read site config: {exc}", "file_not_found", path=str(target)) from exc
    raw = _parse_text(text, target.suffix.lower())
    return normalize_config(raw, source_path=str(target), now=now)


def _parse_text(text: str, suffix: str) -> Any:
    if not text.strip():
        raise HomeSecurityError("Site config is empty.", "invalid_config")
    if suffix == ".json":
        return _json_load(text)
    if suffix in (".yaml", ".yml"):
        return _yaml_load(text)
    # Unknown extension: JSON first, then YAML.
    try:
        return json.loads(text)
    except ValueError:
        return _yaml_load(text)


def _json_load(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError as exc:
        raise HomeSecurityError(f"Site config is not valid JSON: {exc}", "invalid_config", field="json") from exc


def _yaml_load(text: str) -> Any:
    try:
        from ruamel.yaml import YAML
        from ruamel.yaml.error import YAMLError
    except ImportError:
        try:
            import yaml as pyyaml
        except ImportError as exc:
            raise HomeSecurityError(
                "YAML config needs PyYAML or ruamel.yaml on this Python; use JSON instead.",
                "invalid_config", field="yaml",
            ) from exc
        try:
            return pyyaml.safe_load(text)
        except Exception as exc:  # noqa: BLE001 - yaml raises several parser classes
            raise HomeSecurityError(f"Site config is not valid YAML: {exc}", "invalid_config", field="yaml") from exc
    try:
        loader = YAML(typ="safe", pure=True)
        return loader.load(text)
    except YAMLError as exc:
        raise HomeSecurityError(f"Site config is not valid YAML: {exc}", "invalid_config", field="yaml") from exc
    except Exception as exc:  # noqa: BLE001 - ruamel can surface constructor errors too
        raise HomeSecurityError(f"Site config is not valid YAML: {exc}", "invalid_config", field="yaml") from exc


# ── normalisation ────────────────────────────────────────────────────────────


def normalize_config(raw: Any, *, source_path: str = "", now: int | None = None) -> dict[str, Any]:
    """Validate raw parsed JSON/YAML and build the stored configuration structure."""
    if not isinstance(raw, dict):
        raise HomeSecurityError("Site config must be a JSON/YAML object.", "invalid_config", field="root")
    now = timeutil.utcnow() if now is None else int(now)

    site_raw = raw.get("site")
    if site_raw is None:
        site_raw = {key: raw[key] for key in ("name", "address", "country", "timezone") if key in raw}
    if not isinstance(site_raw, dict):
        raise HomeSecurityError("site must be an object.", "invalid_config", field="site")
    name = site_raw.get("name", raw.get("name"))
    if not isinstance(name, str) or not name.strip():
        raise HomeSecurityError("site.name is required.", "invalid_config", field="site.name")
    name = name.strip()[:120]
    address = site_raw.get("address")
    if address is not None and not isinstance(address, str):
        raise HomeSecurityError("site.address must be text.", "invalid_config", field="site.address")
    address = address.strip()[:300] if isinstance(address, str) and address.strip() else None
    country_code, plan = dialplan.resolve_country(site_raw.get("country", raw.get("country")))
    timezone_name = str(site_raw.get("timezone", raw.get("timezone", "UTC")) or "UTC").strip()
    timeutil.tzinfo(timezone_name)  # validate eagerly

    defaults_raw = raw.get("defaults") if isinstance(raw.get("defaults"), dict) else {}
    def _default(key: str, default: object) -> object:
        if key in site_raw:
            return site_raw[key]
        if key in raw:
            return raw[key]
        if key in defaults_raw:
            return defaults_raw[key]
        return default

    defaults = {
        "exit_delay": _int(_default("exit_delay", DEFAULT_EXIT_DELAY), "defaults.exit_delay", maximum=3600),
        "entry_delay": _int(_default("entry_delay", DEFAULT_ENTRY_DELAY), "defaults.entry_delay", maximum=3600),
        "escalation_delay": _int(_default("escalation_delay", DEFAULT_ESCALATION_DELAY), "defaults.escalation_delay", maximum=86400),
        "life_safety_escalation_delay": _int(
            _default("life_safety_escalation_delay", DEFAULT_LIFE_SAFETY_ESCALATION_DELAY),
            "defaults.life_safety_escalation_delay", maximum=86400,
        ),
        "supervision_seconds": _int(
            _default("supervision_seconds", DEFAULT_SUPERVISION_SECONDS),
            "defaults.supervision_seconds", maximum=86400,
        ),
        "siren_pulse_seconds": _int(
            _default("siren_pulse_seconds", DEFAULT_SIREN_PULSE_SECONDS),
            "defaults.siren_pulse_seconds", minimum=1, maximum=600,
        ),
        "schedule_window_seconds": _int(
            _default("schedule_window_seconds", DEFAULT_SCHEDULE_WINDOW_SECONDS),
            "defaults.schedule_window_seconds", maximum=86400,
        ),
        "notify_on_escalation": _bool(_default("notify_on_escalation", True), "defaults.notify_on_escalation", default=True),
    }

    escalation_raw = raw.get("escalation") if isinstance(raw.get("escalation"), dict) else {}
    if "delay_seconds" in escalation_raw:
        defaults["escalation_delay"] = _int(escalation_raw["delay_seconds"], "escalation.delay_seconds", maximum=86400)
    if "life_safety_delay_seconds" in escalation_raw:
        defaults["life_safety_escalation_delay"] = _int(
            escalation_raw["life_safety_delay_seconds"], "escalation.life_safety_delay_seconds", maximum=86400
        )

    notifiers = _normalize_notifiers(raw.get("notifiers"))
    authority_gateway = _normalize_authority_gateway(
        raw.get("authority_gateway", raw.get("voice_gateway")), defaults["escalation_delay"]
    )

    zones = _normalize_zones(raw.get("zones"), defaults)
    zone_map = {zone["id"]: zone for zone in zones}
    sensors = _normalize_sensors(raw.get("sensors"), zone_map, defaults, now)
    devices = _normalize_devices(raw.get("devices"), zone_map)
    contacts = _normalize_contacts(raw.get("contacts"))
    contact_ids = {contact["id"] for contact in contacts}
    call_tree_raw = raw.get("call_tree")
    if call_tree_raw is None:
        call_tree_raw = escalation_raw.get("call_tree")
    call_tree = _normalize_call_tree(call_tree_raw, contacts, contact_ids)
    users = _normalize_users(raw.get("users", raw.get("keyholders")))
    schedules = _normalize_schedules(raw.get("schedules"), timezone_name, defaults)
    custom_rules = _normalize_rules(raw.get("rules"))
    merged_rules = rules.merge_rules(custom_rules)

    return {
        "site": {
            "name": name,
            "address": address,
            "country": country_code,
            "country_name": plan["name"],
            "timezone": timezone_name,
            "dial_number": str(plan["primary"]),
            "dial_plan": plan,
        },
        "defaults": defaults,
        "notifiers": notifiers,
        "authority_gateway": authority_gateway,
        "escalation": {
            "delay_seconds": defaults["escalation_delay"],
            "life_safety_delay_seconds": defaults["life_safety_escalation_delay"],
            "notify_on_escalation": defaults["notify_on_escalation"],
        },
        "zones": zones,
        "sensors": sensors,
        "devices": devices,
        "contacts": contacts,
        "call_tree": call_tree,
        "users": users,
        "schedules": schedules,
        "rules": merged_rules,
        "source_path": source_path,
    }


def _normalize_notifiers(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise HomeSecurityError("notifiers must be a list.", "invalid_config", field="notifiers")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if isinstance(item, str):
            item = {"url": item}
        if not isinstance(item, dict):
            raise HomeSecurityError(f"notifiers[{index}] must be an object.", "invalid_config", field="notifiers")
        url = _url(item.get("url"), f"notifiers[{index}].url", required=True)
        kind = str(item.get("kind") or ("ntfy" if "ntfy" in (url or "").casefold() else "json")).strip().lower()
        if kind == "webhook":
            kind = "json"
        if kind not in ("ntfy", "json"):
            raise HomeSecurityError(f"notifiers[{index}].kind must be ntfy or json.", "invalid_config", field="notifiers.kind")
        notifier_id = slug(item.get("id") or f"notifier_{index + 1}", f"notifier_{index + 1}")
        if notifier_id in seen:
            raise HomeSecurityError(f"Duplicate notifier id {notifier_id!r}.", "invalid_config", field="notifiers.id")
        seen.add(notifier_id)
        result.append({
            "id": notifier_id,
            "kind": kind,
            "url": url,
            "token_env": _token_env(item.get("token_env"), f"notifiers[{index}].token_env"),
            "enabled": _bool(item.get("enabled"), f"notifiers[{index}].enabled", default=True),
            "priority": str(item.get("priority") or "default").strip().lower(),
            "title": str(item.get("title") or "").strip() or None,
        })
    return result


def _normalize_authority_gateway(raw: Any, escalation_delay: int) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise HomeSecurityError("authority_gateway must be an object.", "invalid_config", field="authority_gateway")
    url = raw.get("webhook_url", raw.get("url"))
    if url is None or url == "":
        return None
    return {
        "webhook_url": _url(url, "authority_gateway.webhook_url", required=True),
        "token_env": _token_env(raw.get("token_env"), "authority_gateway.token_env"),
        "timeout_seconds": _int(raw.get("timeout_seconds"), "authority_gateway.timeout_seconds", minimum=1, maximum=60, default=15),
    }


def _normalize_zones(raw: Any, defaults: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise HomeSecurityError("zones must be a non-empty list.", "invalid_config", field="zones")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise HomeSecurityError(f"zones[{index}] must be an object.", "invalid_config", field="zones")
        name = str(item.get("name") or item.get("id") or "").strip()
        if not name:
            raise HomeSecurityError(f"zones[{index}] needs a name or id.", "invalid_config", field="zones")
        zone_id = slug(item.get("id") or name, f"zone_{index + 1}")
        if zone_id in seen:
            raise HomeSecurityError(f"Duplicate zone id {zone_id!r}.", "invalid_config", field="zones.id")
        seen.add(zone_id)
        kind_raw = str(item.get("kind") or "perimeter").strip().lower()
        kind = _ZONE_ALIASES.get(kind_raw, kind_raw)
        if kind not in ZONE_KINDS:
            raise HomeSecurityError(
                f"zones[{index}].kind {kind_raw!r} is not supported. Allowed: {', '.join(ZONE_KINDS)}.",
                "invalid_config", field="zones.kind",
            )
        life_safety = kind == "life_safety" or _bool(item.get("life_safety"), f"zones[{index}].life_safety", default=False)
        if "entry_delay" in item and item["entry_delay"] is not None:
            entry_delay = _int(item["entry_delay"], f"zones[{index}].entry_delay", maximum=3600)
            entry_delay_set = True
        else:
            entry_delay = defaults["entry_delay"] if kind == "entry_exit" else 0
            entry_delay_set = False
        if "exit_delay" in item and item["exit_delay"] is not None:
            exit_delay = _int(item["exit_delay"], f"zones[{index}].exit_delay", maximum=3600)
            exit_delay_set = True
        else:
            exit_delay = defaults["exit_delay"]
            exit_delay_set = False
        default_modes = ["away", "vacation"] if kind == "interior" else list(ARM_MODES)
        modes = _modes(item.get("modes"), f"zones[{index}].modes", default=default_modes)
        if not modes and not life_safety:
            raise HomeSecurityError(f"zones[{index}].modes cannot be empty.", "invalid_config", field="zones.modes")
        result.append({
            "id": zone_id,
            "name": name,
            "kind": kind,
            "entry_delay": entry_delay,
            "entry_delay_set": entry_delay_set,
            "exit_delay": exit_delay,
            "exit_delay_set": exit_delay_set,
            "life_safety": life_safety,
            "modes": modes,
        })
    return result


def _normalize_sensors(raw: Any, zone_map: dict[str, dict[str, Any]], defaults: dict[str, Any], now: int) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise HomeSecurityError("sensors must be a non-empty list.", "invalid_config", field="sensors")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    only_zone = next(iter(zone_map)) if len(zone_map) == 1 else None
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise HomeSecurityError(f"sensors[{index}] must be an object.", "invalid_config", field="sensors")
        name = str(item.get("name") or item.get("id") or "").strip()
        if not name:
            raise HomeSecurityError(f"sensors[{index}] needs a name or id.", "invalid_config", field="sensors")
        sensor_id = slug(item.get("id") or name, f"sensor_{index + 1}")
        if sensor_id in seen:
            raise HomeSecurityError(f"Duplicate sensor id {sensor_id!r}.", "invalid_config", field="sensors.id")
        seen.add(sensor_id)
        zone_id = item.get("zone", item.get("zone_id"))
        if zone_id is None and only_zone:
            zone_id = only_zone
        zone_id = str(zone_id).strip() if zone_id is not None else None
        if zone_id not in zone_map:
            raise HomeSecurityError(
                f"sensors[{index}] ({sensor_id}) references unknown zone {zone_id!r}.",
                "invalid_config", field="sensors.zone",
            )
        zone = zone_map[zone_id]
        type_raw = str(item.get("type") or "contact").strip().lower()
        sensor_type = _SENSOR_ALIASES.get(type_raw, type_raw)
        if sensor_type not in SENSOR_TYPES:
            raise HomeSecurityError(
                f"sensors[{index}].type {type_raw!r} is not supported. Allowed: {', '.join(SENSOR_TYPES)}.",
                "invalid_config", field="sensors.type",
            )
        life_safety = _bool(item.get("life_safety"), f"sensors[{index}].life_safety", default=False)
        life_safety = bool(life_safety or sensor_type in LIFE_SAFETY_TYPES or zone["life_safety"])
        if "entry_delay" in item and item["entry_delay"] is not None:
            entry_delay = _int(item["entry_delay"], f"sensors[{index}].entry_delay", maximum=3600)
        else:
            entry_delay = zone["entry_delay"]
        if "exit_delay" in item and item["exit_delay"] is not None:
            exit_delay = _int(item["exit_delay"], f"sensors[{index}].exit_delay", maximum=3600)
            exit_delay_set = True
        else:
            exit_delay = zone["exit_delay"]
            exit_delay_set = False
        modes = _modes(item.get("modes"), f"sensors[{index}].modes", default=zone["modes"])
        if not modes and not life_safety:
            raise HomeSecurityError(f"sensors[{index}].modes cannot be empty.", "invalid_config", field="sensors.modes")
        initial_state = item.get("state")
        if initial_state is None:
            initial_state = "closed" if sensor_type in ("contact", "door", "window") else "clear"
        initial_state = str(initial_state).strip().lower()
        if initial_state not in ("open", "closed", "tripped", "clear"):
            raise HomeSecurityError(
                f"sensors[{index}].state must be open, closed, tripped or clear.",
                "invalid_config", field="sensors.state",
            )
        battery = item.get("battery")
        if battery is not None:
            battery = _int(battery, f"sensors[{index}].battery", maximum=100)
        result.append({
            "id": sensor_id,
            "name": name,
            "zone_id": zone_id,
            "type": sensor_type,
            "entry_delay": entry_delay,
            "exit_delay": exit_delay,
            "exit_delay_set": exit_delay_set,
            "life_safety": life_safety,
            "pets": _bool(item.get("pets"), f"sensors[{index}].pets", default=False),
            "enabled": _bool(item.get("enabled"), f"sensors[{index}].enabled", default=True),
            "modes": modes,
            "state": initial_state,
            "active": initial_state in ("open", "tripped"),
            "online": _bool(item.get("online"), f"sensors[{index}].online", default=True),
            "tamper": _bool(item.get("tamper"), f"sensors[{index}].tamper", default=False),
            "battery": battery,
        })
    return result


def _normalize_devices(raw: Any, zone_map: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise HomeSecurityError("devices must be a list.", "invalid_config", field="devices")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise HomeSecurityError(f"devices[{index}] must be an object.", "invalid_config", field="devices")
        name = str(item.get("name") or item.get("id") or "").strip()
        if not name:
            raise HomeSecurityError(f"devices[{index}] needs a name or id.", "invalid_config", field="devices")
        device_id = slug(item.get("id") or name, f"device_{index + 1}")
        if device_id in seen:
            raise HomeSecurityError(f"Duplicate device id {device_id!r}.", "invalid_config", field="devices.id")
        seen.add(device_id)
        kind = str(item.get("kind") or "other").strip().lower()
        if kind not in DEVICE_KINDS:
            raise HomeSecurityError(
                f"devices[{index}].kind {kind!r} is not supported. Allowed: {', '.join(DEVICE_KINDS)}.",
                "invalid_config", field="devices.kind",
            )
        driver = str(item.get("driver") or "simulated").strip().lower()
        if driver not in ("simulated", "webhook"):
            raise HomeSecurityError(f"devices[{index}].driver must be simulated or webhook.", "invalid_config", field="devices.driver")
        raw_url = item.get("webhook_url", item.get("url", item.get("endpoint")))
        if driver == "webhook":
            webhook_url = _url(raw_url, f"devices[{index}].webhook_url", required=True)
        else:
            if raw_url not in (None, ""):
                raise HomeSecurityError(
                    f"devices[{index}] sets a webhook URL but driver is simulated; set driver to webhook.",
                    "invalid_config", field="devices.driver",
                )
            webhook_url = None
        token_env = _token_env(item.get("token_env"), f"devices[{index}].token_env") if driver == "webhook" else None
        zone_id = item.get("zone", item.get("zone_id"))
        if zone_id is not None:
            zone_id = str(zone_id).strip()
            if zone_id not in zone_map:
                raise HomeSecurityError(f"devices[{index}] references unknown zone {zone_id!r}.", "invalid_config", field="devices.zone")
        initial = item.get("state")
        if initial is None:
            initial = {"siren": "off", "light": "off", "lock": "locked", "camera": "idle", "switch": "off"}.get(kind, "unknown")
        result.append({
            "id": device_id,
            "name": name,
            "kind": kind,
            "zone_id": zone_id,
            "driver": driver,
            "webhook_url": webhook_url,
            "token_env": token_env,
            "initial_state": str(initial).strip().lower(),
        })
    return result


def _normalize_contacts(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise HomeSecurityError("contacts must be a non-empty list.", "invalid_config", field="contacts")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise HomeSecurityError(f"contacts[{index}] must be an object.", "invalid_config", field="contacts")
        name = str(item.get("name") or item.get("id") or "").strip()
        if not name:
            raise HomeSecurityError(f"contacts[{index}] needs a name or id.", "invalid_config", field="contacts")
        contact_id = slug(item.get("id") or name, f"contact_{index + 1}")
        if contact_id in seen:
            raise HomeSecurityError(f"Duplicate contact id {contact_id!r}.", "invalid_config", field="contacts.id")
        seen.add(contact_id)
        phone = item.get("phone")
        if not isinstance(phone, str) or not phone.strip():
            raise HomeSecurityError(f"contacts[{index}].phone is required.", "invalid_config", field="contacts.phone")
        channels = item.get("channels")
        if channels is None:
            channels = ["voice"]
        if not isinstance(channels, list) or not channels or not all(isinstance(c, str) and c.strip() for c in channels):
            raise HomeSecurityError(f"contacts[{index}].channels must be a non-empty list of names.", "invalid_config", field="contacts.channels")
        result.append({
            "id": contact_id,
            "name": name,
            "phone": phone.strip()[:40],
            "role": str(item.get("role") or "contact").strip().lower()[:40],
            "priority": _int(item.get("priority"), f"contacts[{index}].priority", minimum=1, maximum=999, default=index + 1),
            "keyholder": _bool(item.get("keyholder"), f"contacts[{index}].keyholder", default=False),
            "channels": [str(c).strip().lower() for c in channels][:8],
            "notify_url": _url(item.get("notify_url"), f"contacts[{index}].notify_url"),
            "email": str(item.get("email")).strip()[:200] if item.get("email") else None,
        })
    return result


def _normalize_call_tree(raw: Any, contacts: list[dict[str, Any]], contact_ids: set[str]) -> list[dict[str, Any]]:
    if raw is None:
        ordered = sorted(contacts, key=lambda c: (c["priority"], c["id"]))
        raw = [{"contact": c["id"], "delay_seconds": 0 if index == 0 else 60} for index, c in enumerate(ordered)]
    if not isinstance(raw, list):
        raise HomeSecurityError("call_tree must be a list.", "invalid_config", field="call_tree")
    if not raw:
        raise HomeSecurityError("call_tree cannot be empty when contacts exist.", "invalid_config", field="call_tree")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if isinstance(item, str):
            contact_id = item.strip()
            delay = 0
        elif isinstance(item, dict):
            contact_id = str(item.get("contact", item.get("contact_id", item.get("id", "")))).strip()
            delay = _int(item.get("delay_seconds"), f"call_tree[{index}].delay_seconds", maximum=86400, default=0)
        else:
            raise HomeSecurityError(f"call_tree[{index}] must be a contact id or object.", "invalid_config", field="call_tree")
        if contact_id not in contact_ids:
            raise HomeSecurityError(f"call_tree[{index}] references unknown contact {contact_id!r}.", "invalid_config", field="call_tree")
        if contact_id in seen:
            raise HomeSecurityError(f"call_tree lists contact {contact_id!r} twice.", "invalid_config", field="call_tree")
        seen.add(contact_id)
        result.append({"position": index + 1, "contact_id": contact_id, "delay_seconds": delay})
    return result


def _normalize_users(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise HomeSecurityError("users/keyholders must be a list.", "invalid_config", field="users")
    result: list[dict[str, Any]] = []
    seen_users: set[str] = set()
    seen_codes: set[str] = set()
    for index, item in enumerate(raw):
        if isinstance(item, str):
            item = {"id": item, "name": item}
        if not isinstance(item, dict):
            raise HomeSecurityError(f"users[{index}] must be an object.", "invalid_config", field="users")
        name = str(item.get("name") or item.get("id") or "").strip()
        if not name:
            raise HomeSecurityError(f"users[{index}] needs a name or id.", "invalid_config", field="users")
        user_id = slug(item.get("id", item.get("user_id") or name), f"user_{index + 1}")
        if user_id in seen_users:
            raise HomeSecurityError(f"Duplicate user id {user_id!r}.", "invalid_config", field="users.id")
        seen_users.add(user_id)
        role = str(item.get("role") or "member").strip().lower()
        if role not in ("owner", "member", "guest"):
            raise HomeSecurityError(f"users[{index}].role must be owner, member or guest.", "invalid_config", field="users.role")
        code_specs: list[dict[str, Any]] = []
        codes = item.get("codes")
        if codes is not None:
            if not isinstance(codes, list):
                raise HomeSecurityError(f"users[{index}].codes must be a list.", "invalid_config", field="users.codes")
            for code_index, code_item in enumerate(codes):
                if isinstance(code_item, dict):
                    raw_code = code_item.get("code")
                    code_specs.append({
                        "code": raw_code,
                        "label": str(code_item.get("label") or ("duress" if code_item.get("duress") else "primary")),
                        "duress": _bool(code_item.get("duress"), f"users[{index}].codes[{code_index}].duress", default=False),
                    })
                else:
                    code_specs.append({"code": code_item, "label": "primary", "duress": False})
        if item.get("code") is not None or item.get("pin") is not None:
            code_specs.append({"code": item.get("code", item.get("pin")), "label": "primary", "duress": False})
        if item.get("duress_code") is not None:
            code_specs.append({"code": item.get("duress_code"), "label": "duress", "duress": True})
        if not code_specs:
            raise HomeSecurityError(f"users[{index}] ({user_id}) needs a code, duress_code or codes list.", "invalid_config", field="users.codes")
        credentials: list[dict[str, Any]] = []
        for spec in code_specs:
            plain = security.validate_code(spec["code"])  # validates before hashing; never stored
            if plain in seen_codes:
                raise HomeSecurityError(
                    f"Two user credentials share the same code (user {user_id!r}). Codes must be unique.",
                    "invalid_config", field="users.codes",
                )
            seen_codes.add(plain)
            material = security.hash_code(plain)  # noqa: F841 - plain is dropped when this loop ends
            credentials.append({
                "label": str(spec["label"])[:40],
                "duress": bool(spec["duress"]),
                "hash": material["hash"],
                "salt": material["salt"],
                "iterations": material["iterations"],
                "active": True,
            })
            del plain
        result.append({
            "user_id": user_id,
            "name": name,
            "role": role,
            "active": _bool(item.get("active"), f"users[{index}].active", default=True),
            "credentials": credentials,
        })
    return result


def _normalize_days(value: object, field: str) -> list[int]:
    if value is None:
        return list(range(7))
    if isinstance(value, int) and not isinstance(value, bool):
        if 0 <= value <= 6:
            return [value]
        raise HomeSecurityError(f"{field} day must be 0-6 (Monday-Sunday).", "invalid_config", field=field)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("daily", "all", "everyday", "every_day"):
            return list(range(7))
        if text in ("weekdays", "weekday"):
            return [0, 1, 2, 3, 4]
        if text in ("weekends", "weekend"):
            return [5, 6]
        parts = [text]
    elif isinstance(value, list):
        parts = [str(part).strip().lower() for part in value]
    else:
        raise HomeSecurityError(f"{field} must be a day name, a list of days, or weekdays/weekends/daily.", "invalid_config", field=field)
    days: set[int] = set()
    for part in parts:
        if part in _DAY_NAMES:
            days.add(_DAY_NAMES[part])
        elif part.isdigit() and 0 <= int(part) <= 6:
            days.add(int(part))
        elif part:
            raise HomeSecurityError(f"{field} has unknown day {part!r}.", "invalid_config", field=field)
    if not days:
        raise HomeSecurityError(f"{field} has no days.", "invalid_config", field=field)
    return sorted(days)


def _normalize_time(value: object, field: str) -> str:
    if not isinstance(value, str) or not _TIME_RE.match(value.strip()):
        raise HomeSecurityError(f"{field} must be a 24-hour HH:MM time.", "invalid_config", field=field)
    match = _TIME_RE.match(value.strip())
    return f"{int(match.group(1)):02d}:{match.group(2)}"


def _normalize_schedules(raw: Any, site_timezone: str, defaults: dict[str, Any]) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise HomeSecurityError("schedules must be a list.", "invalid_config", field="schedules")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise HomeSecurityError(f"schedules[{index}] must be an object.", "invalid_config", field="schedules")
        schedule_id = slug(item.get("id") or item.get("name") or f"schedule_{index + 1}", f"schedule_{index + 1}")
        if schedule_id in seen:
            raise HomeSecurityError(f"Duplicate schedule id {schedule_id!r}.", "invalid_config", field="schedules.id")
        seen.add(schedule_id)
        action = str(item.get("action") or "arm").strip().lower()
        if action not in ("arm", "disarm"):
            raise HomeSecurityError(f"schedules[{index}].action must be arm or disarm.", "invalid_config", field="schedules.action")
        mode = item.get("mode")
        if action == "arm":
            mode = str(mode or "").strip().lower()
            if mode not in ARM_MODES:
                raise HomeSecurityError(f"schedules[{index}].mode is required for arm and must be one of {', '.join(ARM_MODES)}.", "invalid_config", field="schedules.mode")
        else:
            mode = None
        days = _normalize_days(item.get("days"), f"schedules[{index}].days")
        at = _normalize_time(item.get("at", item.get("time")), f"schedules[{index}].at")
        tz = str(item.get("timezone") or site_timezone).strip()
        timeutil.tzinfo(tz)
        window = _int(item.get("window_seconds"), f"schedules[{index}].window_seconds", maximum=86400, default=defaults["schedule_window_seconds"])
        result.append({
            "id": schedule_id,
            "name": str(item.get("name") or schedule_id),
            "action": action,
            "mode": mode,
            "days": days,
            "at": at,
            "timezone": tz,
            "window_seconds": window,
            "enabled": _bool(item.get("enabled"), f"schedules[{index}].enabled", default=True),
        })
    return result


def _normalize_rules(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise HomeSecurityError("rules must be a list.", "invalid_config", field="rules")
    custom: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        rule = rules.normalize_rule(item, index=index, builtin=False)
        custom.append(rule)
    # merge_rules performs duplicate id checks and built-in overrides.
    rules.merge_rules(custom)
    return custom


def public_config_summary(config: dict[str, Any]) -> dict[str, Any]:
    """Small non-sensitive configuration summary for status output."""
    return {
        "name": config["site"]["name"],
        "address": config["site"].get("address"),
        "country": config["site"]["country"],
        "country_name": config["site"]["country_name"],
        "timezone": config["site"]["timezone"],
        "dial_number": config["site"]["dial_number"],
        "zones": len(config.get("zones", [])),
        "sensors": len(config.get("sensors", [])),
        "devices": len(config.get("devices", [])),
        "contacts": len(config.get("contacts", [])),
        "users": len(config.get("users", [])),
        "schedules": len(config.get("schedules", [])),
        "rules": len(config.get("rules", [])),
        "notifiers": [n["id"] for n in config.get("notifiers", []) if n.get("enabled", True)],
        "authority_gateway_configured": bool(config.get("authority_gateway")),
    }