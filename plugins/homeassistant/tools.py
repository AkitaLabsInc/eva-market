"""Home Assistant tools: ``ha_list_entities``, ``ha_get_state``, ``ha_list_services``,
``ha_call_service`` in the ``homeassistant`` toolset.

Auth is a Long-Lived Access Token (``HASS_TOKEN``); the instance URL comes from ``HASS_URL``
(default http://homeassistant.local:8123). Every REST call goes through ``services.http.request``,
so Eva's network policy applies (a LAN instance needs ``security.allow_private_urls: true``).

Optional operator configuration (all opt-in; unset preserves plain behaviour):
``HASS_ENTITY_ALLOWLIST`` / ``HASS_ENTITY_DENYLIST`` restrict which entities
``ha_list_entities`` may return, ``ha_get_state`` may read and ``ha_call_service``
may control (see ``_service_call_violation``), and
``HASS_MAX_ENTITIES`` caps list results. ``ha_list_entities`` also supports
targeted queries (``name``, ``entity_ids``, ``max``) and resolves areas and
devices through the WebSocket registries, so ``area`` filters work even when
an entity's name does not mention its room.
"""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Mapping, Optional
from zoneinfo import ZoneInfo

from hermes_sdk import HttpError, Services, ToolError

from .api import HaApiError, api_request, connection, refusal_message, trust_env

try:  # declared in pyproject.toml; the tools keep working without it (no registry area lookup)
    import aiohttp
except ImportError:  # pragma: no cover - exercised only when aiohttp is missing
    aiohttp = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

TOOLSET = "homeassistant"


def ha_available(services: Services) -> bool:
    """The tools are only offered when ``HASS_TOKEN`` is set."""
    return bool((services.secrets.get("HASS_TOKEN") or "").strip())


# ── Operator allow/deny lists and the optional entity cap ─────────────────────


def _get_entity_filter_config(services: Services) -> tuple[list[str], list[str]]:
    """Return (allowlist, denylist) entity-filter patterns from the active profile.

    Operators can permanently exclude known-dead entities (e.g. a zombie
    ``office_thermostat_*`` cluster left behind by a migration) without a code
    change:

    - ``HASS_ENTITY_DENYLIST`` — comma-separated entity_id prefixes or globs
      (e.g. ``office_thermostat_*``) to always exclude from ha_list_entities,
      ha_get_state and ha_call_service.
      Acts as a final veto: it wins even against the allowlist.
    - ``HASS_ENTITY_ALLOWLIST`` — same format; when non-empty it restricts
      results to matching entities (a whitelist).
    """
    allow = services.secrets.get("HASS_ENTITY_ALLOWLIST") or ""
    deny = services.secrets.get("HASS_ENTITY_DENYLIST") or ""
    return _parse_entity_filter_patterns(allow), _parse_entity_filter_patterns(deny)


def _get_max_entities_config(services: Services) -> Optional[int]:
    """Return the operator-configured cap for ha_list_entities, or ``None``.

    ``HASS_MAX_ENTITIES`` is **opt-in**: unset means "no cap, return
    everything" — exactly the upstream behaviour, so existing callers see no
    change unless the operator opts in. Set to a positive integer, it caps
    every ha_list_entities result at that number and marks the response
    ``truncated`` when more matched. A per-call ``max`` parameter always
    overrides this value when supplied.
    """
    raw = (services.secrets.get("HASS_MAX_ENTITIES") or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        logger.debug("Ignoring non-integer HASS_MAX_ENTITIES value %r", raw)
        return None
    return value if value > 0 else None


def _parse_entity_filter_patterns(value: str) -> list[str]:
    """Split a comma-separated env value into trimmed, non-empty patterns."""
    if not value:
        return []
    return [p.strip() for p in value.split(",") if p.strip()]


def _entity_matches(entity_id: str, patterns: list[str]) -> bool:
    """Return True if ``entity_id`` matches any operator pattern.

    Matching is deliberately forgiving so an operator can write
    ``office_thermostat_*`` (the way the device family is usually
    abbreviated) and have it cover ``office_thermostat.0_external_temperature``
    (a real HA entity id whose separator after the device name is a dot):

    - exact match
    - prefix match, treating ``.`` and ``_`` as equivalent at the boundary
      (``office_thermostat.0_x`` matches ``office_thermostat_*``)
    - shell-glob match (``*.valve*``, ``climate.office`` etc.)
    """
    for pat in patterns:
        if not pat:
            continue
        if entity_id == pat or fnmatch.fnmatch(entity_id, pat):
            return True
        # Family-prefix match. A pattern that ends in ``*`` or a separator
        # (``office_thermostat_*``, ``office_thermostat.``) is a family
        # prefix: it should cover ``office_thermostat.0_x`` by treating the
        # separator after the matched base (``.`` or ``_``) as
        # interchangeable, or the id to end exactly at the base. A bare id
        # like ``climate.office`` without a trailing separator is only an
        # exact/glob match, so it does NOT swallow ``climate.office_zombie``.
        if pat[-1] in "*._":
            base = pat.rstrip("*._")
            if base and entity_id.startswith(base) and (
                len(entity_id) == len(base) or entity_id[len(base)] in "._"
            ):
                return True
    return False


def _apply_operator_filters(
    states: list[dict[str, Any]], allow: list[str], deny: list[str],
) -> list[dict[str, Any]]:
    """Apply the operator allow/deny lists (see ``_get_entity_filter_config``).

    The allowlist narrows to a whitelist; the denylist is a final veto, so an
    entity matching both is excluded.
    """
    if not allow and not deny:
        return states
    out = []
    for s in states:
        entity_id = s.get("entity_id", "")
        if allow and not _entity_matches(entity_id, allow):
            continue  # not on the whitelist
        if deny and _entity_matches(entity_id, deny):
            continue  # denylist is a final veto
        out.append(s)
    return out


def _operator_filter_violation(entity_id: str, allow: list[str], deny: list[str]) -> Optional[str]:
    """Return a human-readable reason an entity is excluded by operator config,
    or ``None`` if it may be read.

    Shared by the single-entity read path so a denylisted/whitelist-missed
    entity is refused *before* it is fetched — otherwise an operator who
    denies ``office_thermostat_*`` to keep it out of lists could still read
    the frozen zombie value directly and report it as live. Denylist is a
    final veto, matching ``_apply_operator_filters``.
    """
    if deny and _entity_matches(entity_id, deny):
        return "excluded by HASS_ENTITY_DENYLIST"
    if allow and not _entity_matches(entity_id, allow):
        return "not in HASS_ENTITY_ALLOWLIST"
    return None


# ── Operator lists on control (ha_call_service) ──────────────────────────────
# Home Assistant target keys that select entities indirectly. They cannot be
# checked against entity-id patterns without resolving them on the server, so a
# filtered call that uses them is refused (see _service_call_violation).
_INDIRECT_TARGET_KEYS = ("area_id", "device_id", "floor_id", "label_id")
# Service-specific target/selector keys that resolve entities or devices on the
# server (by glob, domain, raw API path, or device identifier) and therefore
# cannot be checked against entity-id patterns. Keys such as ``device`` stay
# scoped to the specific service because other services (e.g. remote.send_command)
# use them as free text.
_SERVICE_INDIRECT_TARGET_KEYS = {
    ("recorder", "purge_entities"): frozenset({"entity_globs", "domains"}),
    ("hdmi_cec", "select_device"): frozenset({"device"}),
    ("deconz", "configure"): frozenset({"entity", "field"}),
    ("ecobee", "set_sensors_used_in_climate"): frozenset({"device_ids"}),
    ("bang_olufsen", "beolink_expand"): frozenset({"beolink_jids"}),
    ("bang_olufsen", "beolink_unexpand"): frozenset({"beolink_jids"}),
    ("bang_olufsen", "beolink_join"): frozenset({"beolink_jid"}),
    ("homeassistant", "reload_config_entry"): frozenset({"entry_id"}),
}
# Service-specific flag keys that, when truthy, bypass explicit entity targeting
# on the server (e.g. zwave_js.multicast_set_value passes nodes=None when
# broadcast is true, addressing the entire Z-Wave network; bang_olufsen.beolink_expand
# expands to all discovered peers when all_discovered is true). Falsy values stay
# permitted when explicit entities are valid.
_SERVICE_TRUTHY_INDIRECT_KEYS = {
    ("zwave_js", "multicast_set_value"): frozenset({"broadcast"}),
    ("bang_olufsen", "beolink_expand"): frozenset({"all_discovered"}),
}
# Services that always act on server-resolved peers/devices regardless of the
# targeted entity_id, so they cannot be checked against allow/deny lists.
_SERVICE_ALWAYS_REFUSED_WITH_FILTER = frozenset({
    ("bang_olufsen", "beolink_allstandby"),
})
# Services with an optional secondary entity parameter that falls back to a
# server-chosen entity when omitted (e.g. music_assistant.transfer_queue picks
# the first PLAYING queue when source_player is absent).
_SERVICE_REQUIRED_ENTITY_KEYS = {
    ("music_assistant", "transfer_queue"): frozenset({"source_player"}),
}
# Domains whose services act on no entity (they deliver a message), so a call
# with no entity target is allowed even when the operator lists are set.
_NON_ENTITY_DOMAINS = frozenset({"notify", "persistent_notification"})
# Built-in script services; any other ``script.<name>`` service runs the
# ``script.<name>`` entity itself.
_SCRIPT_BUILTIN_SERVICES = frozenset({"turn_on", "turn_off", "toggle", "reload"})
# Secondary entity-bearing keys checked against allow/deny lists, but never allowed
# to satisfy the "names a target entity" requirement on their own (e.g.
# google_assistant_sdk.send_text_command accepts a response media_player alongside
# a free-text command, and must stay refused when filters are set).
_AUXILIARY_ENTITY_KEYS = frozenset({"media_player", "source_player", "transfer_id"})


def _is_entity_key(key: str) -> bool:
    return key in ("entity_id", "entities", "group_members") or key.endswith(
        ("_entity_id", "_entity_ids", "_entities"))


def _collect_service_targets(
    payload: Any,
    entity_ids: set,
    indirect: set,
    auxiliary_entity_ids: set,
    extra_indirect_keys: frozenset = frozenset(),
    extra_truthy_indirect_keys: frozenset = frozenset(),
    target_scope: str = "top",
) -> None:
    """Gather the entities a service payload names, recursing into nested dicts and lists.

    ``entity_ids`` gets primary target values that satisfy the "names an entity"
    rule: top-level entity keys (``entity_id``, ``*_entity_id(s)``, ``entities``,
    ``*_entities`` such as ``snapshot_entities`` / ``add_entities`` /
    ``remove_entities``, ``group_members``) and ``target.entity_id``.
    ``auxiliary_entity_ids`` gets secondary entity references (``media_player``,
    ``source_player``, ``transfer_id``) and any entity keys nested inside lists or
    arbitrary dicts (e.g. ``args``, ``params``, ``paramset``, ``options``) so they
    are still checked against allow/deny lists and ``all`` without satisfying the
    non-empty-target rule alone.
    ``indirect`` gets the names of area/device/floor/label, service-specific
    indirect target/selector keys, and truthy service-specific broadcast flags.
    """
    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, (dict, list)):
                _collect_service_targets(
                    item, entity_ids, indirect, auxiliary_entity_ids,
                    extra_indirect_keys, extra_truthy_indirect_keys,
                    target_scope="nested")
        return
    if not isinstance(payload, dict):
        return
    for key, value in payload.items():
        if not isinstance(key, str) or value in (None, "", [], {}):
            continue
        if key in _INDIRECT_TARGET_KEYS or key in extra_indirect_keys:
            indirect.add(key)
        elif key in extra_truthy_indirect_keys:
            if bool(value):
                indirect.add(key)
        elif _is_entity_key(key):
            # Home Assistant lowercases entity ids before matching, so check them the same way.
            extracted = (
                e.lower() for e in _normalize_id_list(list(value) if isinstance(value, dict) else value))
            is_primary = target_scope == "top" or (target_scope == "target" and key == "entity_id")
            (entity_ids if is_primary else auxiliary_entity_ids).update(extracted)
        elif key in _AUXILIARY_ENTITY_KEYS:
            auxiliary_entity_ids.update(
                e.lower() for e in _normalize_id_list(list(value) if isinstance(value, dict) else value))
        elif isinstance(value, (dict, list)):
            child_scope = "target" if (target_scope == "top" and key == "target" and isinstance(value, dict)) else "nested"
            _collect_service_targets(
                value, entity_ids, indirect, auxiliary_entity_ids,
                extra_indirect_keys, extra_truthy_indirect_keys,
                target_scope=child_scope)


def _service_call_violation(
    domain: str, service: str, payload: Any, allow: list[str], deny: list[str],
) -> Optional[str]:
    """Why the operator allow/deny lists refuse this service call, or ``None``.

    With neither list set nothing is checked (behaviour unchanged). Otherwise:

    1. Every entity the payload names, and the script selected by a custom
       ``script.<name>`` service, must pass the same check as ha_get_state
       (deny is a final veto; with an allowlist, every entity must match it).
    2. Area/device/floor/label, service-specific indirect targets, and truthy
       broadcast flags (such as ``zwave_js.multicast_set_value`` ``broadcast``)
       are refused: they select entities on the server, where the lists cannot
       be checked.
    3. ``entity_id: all`` is refused: it acts on every entity of the domain.
    4. A call that names no primary entity is refused (an entity service with no
       target can act on every entity of its domain), except ``notify.*`` /
       ``persistent_notification.*``, which act on no entity, and
       ``script.<name>``, which is checked as the entity ``script.<name>``.
       Secondary fields (such as ``media_player``) and entity keys nested inside
       lists or non-``target`` dicts are checked by rule 1 but do not satisfy
       rule 4 on their own.
    """
    if not allow and not deny:
        return None
    hint = ("Call ha_call_service with explicit entity_id values that the operator "
            "allow/deny lists permit, or ask the operator to adjust the lists.")
    if (domain, service) in _SERVICE_ALWAYS_REFUSED_WITH_FILTER:
        return (f"{domain}.{service} acts on server-resolved devices beyond its target entity, "
                f"which cannot be checked against HASS_ENTITY_ALLOWLIST/HASS_ENTITY_DENYLIST. {hint}")
    entity_ids: set = set()
    auxiliary_entity_ids: set = set()
    indirect: set = set()
    extra_indirect = _SERVICE_INDIRECT_TARGET_KEYS.get((domain, service), frozenset())
    extra_truthy_indirect = _SERVICE_TRUTHY_INDIRECT_KEYS.get((domain, service), frozenset())
    _collect_service_targets(
        payload, entity_ids, indirect, auxiliary_entity_ids,
        extra_indirect, extra_truthy_indirect)
    if indirect:
        return (f"{domain}.{service} targets by {', '.join(sorted(indirect))}, which cannot be "
                f"checked against HASS_ENTITY_ALLOWLIST/HASS_ENTITY_DENYLIST. {hint}")
    if "all" in entity_ids or "all" in auxiliary_entity_ids:
        return (f"{domain}.{service} with entity_id 'all' would act on every entity, which "
                f"HASS_ENTITY_ALLOWLIST/HASS_ENTITY_DENYLIST do not permit. {hint}")
    entity_ids.discard("none")
    auxiliary_entity_ids.discard("none")
    required_keys = _SERVICE_REQUIRED_ENTITY_KEYS.get((domain, service), frozenset())
    if required_keys:
        missing_required = []
        for req_key in sorted(required_keys):
            raw = payload.get(req_key) if isinstance(payload, dict) else None
            vals = [e.lower() for e in _normalize_id_list(list(raw) if isinstance(raw, dict) else raw)
                    if e.lower() != "none"]
            if not vals:
                missing_required.append(req_key)
        if missing_required:
            return (f"{domain}.{service} without {', '.join(missing_required)} selects an entity on "
                    f"the server, which cannot be checked against HASS_ENTITY_ALLOWLIST/HASS_ENTITY_DENYLIST. {hint}")
    # The service name selects this script even when its payload names other entities.
    if domain == "script" and service not in _SCRIPT_BUILTIN_SERVICES:
        entity_ids.add(f"script.{service}")
    # Services that name a target entity by its object slug rather than a full entity_id.
    # Home Assistant validates object_id/scene_id with cv.slug, which stringifies non-str
    # values such as JSON integers (e.g. 123 -> "123").
    if isinstance(payload, dict):
        if domain == "group" and service in ("set", "remove"):
            object_id = payload.get("object_id")
            if object_id is not None:
                slug = str(object_id).strip().lower()
                if slug:
                    entity_ids.add(f"group.{slug}")
        elif domain == "scene" and service == "create":
            scene_id = payload.get("scene_id")
            if scene_id is not None:
                slug = str(scene_id).strip().lower()
                if slug:
                    entity_ids.add(f"scene.{slug}")
    if not entity_ids and domain not in _NON_ENTITY_DOMAINS:
        return (f"{domain}.{service} names no entity, so it could act on every {domain} "
                f"entity while HASS_ENTITY_ALLOWLIST/HASS_ENTITY_DENYLIST are set. {hint}")
    for eid in sorted(entity_ids | auxiliary_entity_ids):
        if deny:
            hit = next((p for p in deny if _entity_matches(eid, [p])), None)
            if hit:
                return (f"{eid} is excluded by HASS_ENTITY_DENYLIST (pattern {hit!r}); "
                        f"{domain}.{service} refused. {hint}")
        if allow and not _entity_matches(eid, allow):
            return f"{eid} is not in HASS_ENTITY_ALLOWLIST; {domain}.{service} refused. {hint}"
    return None


def _normalize_id_list(value: Any) -> set:
    """Accept a list or a comma/space-delimited string of entity_ids; dedupe."""
    if value is None:
        return set()
    if isinstance(value, str):
        parts = re.split(r"[,\s]+", value.strip())
    elif isinstance(value, (list, tuple)):
        parts = [str(p).strip() for p in value]
    else:
        parts = [str(value).strip()]
    return {p for p in parts if p}


# Valid HA entity_id (e.g. "light.living_room", "sensor.temperature_1").
_ENTITY_ID_RE = re.compile(r"^[a-z_][a-z0-9_]*\.[a-z0-9_]+$")

# Domain/service names are interpolated into /api/services/{domain}/{service}, so only
# [a-z0-9_] is allowed: anything else enables SSRF via path traversal
# (domain="../../api/config") or blocklist bypass (domain="shell_command/../light").
_SERVICE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")

# Domains that allow arbitrary code/command execution on the HA host or SSRF on the
# local network. HA has zero service-level access control; all safety lives here.
_BLOCKED_DOMAINS = frozenset({
    "shell_command",    # arbitrary shell commands as root in HA container
    "command_line",     # sensors/switches that execute shell commands
    "python_script",    # sandboxed but can escalate via hass.services.call()
    "pyscript",         # scripting integration with broader access
    "hassio",           # addon control, host shutdown/reboot, stdin to containers
    "rest_command",     # HTTP requests from HA server (SSRF vector)
})


# ── Entity listing ───────────────────────────────────────────────────────────


def _filter_and_summarize(
    states: list,
    domain: Optional[str] = None,
    area: Optional[str] = None,
    entity_ids: Optional[Any] = None,
    name: Optional[str] = None,
    max_entities: Optional[int] = None,
    entity_area: Optional[dict[str, str]] = None,
    entity_device: Optional[dict[str, str]] = None,
    allow: list[str] = (),
    deny: list[str] = (),
    max_config: Optional[int] = None,
) -> dict[str, Any]:
    """Filter raw HA states, then build the compact payload.

    Every filter is applied to the raw state list BEFORE the payload is
    built, so tokens are never spent on entities that would be dropped:

    1. operator allow/deny lists (HASS_ENTITY_ALLOWLIST / HASS_ENTITY_DENYLIST)
    2. caller filters: domain, area, name (substring), explicit entity_ids
    3. the optional entity cap: the per-call ``max_entities`` parameter
       (always wins when set), else the operator's HASS_MAX_ENTITIES value,
       else no cap (the upstream bare-call behaviour is preserved).

    When a cap is in effect and more entities matched than were returned,
    the result carries ``truncated: true`` and a note telling the model how
    to get the rest.
    """
    entity_area = entity_area or {}
    entity_device = entity_device or {}

    states = _apply_operator_filters(states, list(allow), list(deny))

    id_filter = _normalize_id_list(entity_ids)
    if id_filter:
        # An explicit entity list is the caller's precise intent — it supersedes
        # the broader domain/area/name filters.
        states = [s for s in states if s.get("entity_id", "") in id_filter]
    else:
        if domain:
            states = [s for s in states if s.get("entity_id", "").startswith(f"{domain}.")]
        if area:
            area_lower = area.lower()
            def _in_area(s: dict[str, Any]) -> bool:
                registered = entity_area.get(s.get("entity_id", ""))
                if registered is not None:
                    # Registry-backed: authoritative. An entity belongs to an area even
                    # when its name says nothing about the room.
                    return area_lower in registered.lower()
                # No registry area (registry unreachable, entity not registered, or no
                # area assigned): keep the name/attribute match so nothing main found
                # disappears.
                attrs = s.get("attributes", {})
                return (area_lower in (attrs.get("friendly_name", "") or "").lower()
                        or area_lower in (attrs.get("area", "") or "").lower())

            states = [s for s in states if _in_area(s)]
        if name:
            name_lower = name.lower()
            states = [
                s for s in states
                if name_lower in (s.get("attributes", {}).get("friendly_name", "") or "").lower()
                or name_lower in (s.get("entity_id", "") or "").lower()]

    # Cap resolution: an explicit per-call ``max`` always wins; otherwise the
    # operator's HASS_MAX_ENTITIES value (if set); otherwise no cap at all.
    explicit = (
        max_entities
        if (isinstance(max_entities, int) and not isinstance(max_entities, bool) and max_entities > 0)
        else None)
    cap = explicit if explicit is not None else max_config
    total = len(states)
    truncated = cap is not None and total > cap
    if truncated:
        states = states[:cap]

    entities = []
    for s in states:
        eid = s["entity_id"]
        item = {
            "entity_id": eid, "state": s["state"],
            "friendly_name": s.get("attributes", {}).get("friendly_name", "")}
        if eid in entity_area:
            item["area"] = entity_area[eid]
        if eid in entity_device:
            item["device"] = entity_device[eid]
        entities.append(item)

    result: dict[str, Any] = {"count": len(entities), "entities": entities}
    if truncated:
        result["truncated"] = True
        result["truncated_note"] = (
            f"Showing first {cap} of {total} matching entities. "
            "Refine with domain/area/name filters or an explicit entity_ids "
            "list, or pass a larger max.")
    return result


# ── Area/device resolution via the WebSocket registry ────────────────────────
# /api/states does NOT expose area or device. The registries are WebSocket-only.
# Without this, `area` filtering degrades to a friendly_name substring match,
# which silently misses every entity whose name doesn't repeat its room.
_REGISTRY_CACHE: dict[str, Any] = {"ts": 0.0, "entity_area": {}, "entity_device": {}}
_REGISTRY_TTL = 300.0
_REGISTRY_FAILURE_TTL = 60.0  # a failed pull is not retried on every call for this long
_REGISTRY_TIMEOUT_S = 20.0
_REGISTRY_MAX_MSG = 64 * 1024 * 1024  # entity_registry/list on a big install exceeds 4 MiB


def _registry_token_hash(hass_token: str) -> str:
    """Digest of ``HASS_TOKEN`` used to scope ``_REGISTRY_CACHE`` without keeping the raw token."""
    return hashlib.sha256(hass_token.encode("utf-8")).hexdigest()


def _registry_cache_matches(hass_url: str, token_hash: str) -> bool:
    return _REGISTRY_CACHE.get("url") == hass_url and _REGISTRY_CACHE.get("token_hash") == token_hash


async def _pull_registry(
    hass_url: str, hass_token: str, trust_env: bool = False,
) -> Optional[tuple[dict[str, str], dict[str, str]]]:
    """Auth + the three registry lists over the WebSocket API. None = auth refused (logged)."""
    if aiohttp is None:
        logger.warning("aiohttp is not installed; Home Assistant area filter degraded")
        return None
    ws_url = hass_url.replace("https://", "wss://").replace("http://", "ws://") + "/api/websocket"
    ent_area: dict[str, str] = {}
    ent_dev: dict[str, str] = {}
    async with aiohttp.ClientSession(trust_env=trust_env) as session:
        async with session.ws_connect(ws_url, max_msg_size=_REGISTRY_MAX_MSG) as ws:
            await ws.receive_json()                      # auth_required
            await ws.send_json({"type": "auth", "access_token": hass_token})
            auth_reply = await ws.receive_json()
            if auth_reply.get("type") != "auth_ok":
                logger.warning(
                    "HA registry websocket auth failed (%s); area filter degraded",
                    auth_reply.get("message") or auth_reply.get("type"))
                return None

            async def fetch(mid, mtype):
                await ws.send_json({"id": mid, "type": mtype})
                while True:
                    message = await ws.receive_json()
                    if message.get("id") == mid and message.get("type") == "result":
                        if not message.get("success", True):
                            raise RuntimeError(f"{mtype} refused: {message.get('error')}")
                        return message.get("result") or []

            areas = {a["area_id"]: a["name"] for a in await fetch(1, "config/area_registry/list")}
            devices = {d["id"]: d for d in await fetch(2, "config/device_registry/list")}
            for e in await fetch(3, "config/entity_registry/list"):
                dev = devices.get(e.get("device_id")) or {}
                aid = e.get("area_id") or dev.get("area_id")
                if aid in areas:
                    ent_area[e["entity_id"]] = areas[aid]
                dname = dev.get("name_by_user") or dev.get("name")
                if dname:
                    ent_dev[e["entity_id"]] = dname
    return ent_area, ent_dev


async def _bounded_registry_pull(hass_url: str, hass_token: str, trust_env: bool):
    """One registry pull under a single deadline (connect, auth, three lists)."""
    try:
        return await asyncio.wait_for(
            _pull_registry(hass_url, hass_token, trust_env), timeout=_REGISTRY_TIMEOUT_S)
    except asyncio.TimeoutError:
        logger.warning(
            "HA registry lookup timed out after %ss; area filter degraded", _REGISTRY_TIMEOUT_S)
        return None


def _run_async(coro):
    """Run a coroutine from a sync handler; hops to a thread if a loop is already running."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop and loop.is_running():  # already inside a loop: asyncio.run() needs its own thread
        import concurrent.futures
        import contextvars
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(contextvars.copy_context().run, asyncio.run, coro).result(timeout=30)
    return asyncio.run(coro)


def _registry_area_map(services: Services, *, url: str, token: str) -> tuple[dict[str, str], dict[str, str]]:
    """Return ({entity_id: area_name}, {entity_id: device_name}), cached.

    ``ts`` is 0.0 until the first successful fetch. A successful fetch is cached
    even when it maps nothing (an install with no areas assigned) — otherwise
    every list call would re-download the full registry.
    """
    token_hash = _registry_token_hash(token)
    # Keyed by instance and credential: profiles pointing at different Home Assistants
    # or using different/rotated tokens must not reuse each other's cache or failure backoff.
    if _registry_cache_matches(url, token_hash):
        age = time.time() - _REGISTRY_CACHE.get("failed_at", 0.0)
        if age < _REGISTRY_FAILURE_TTL:
            return {}, {}
        if _REGISTRY_CACHE["ts"] and time.time() - _REGISTRY_CACHE["ts"] < _REGISTRY_TTL:
            return _REGISTRY_CACHE["entity_area"], _REGISTRY_CACHE["entity_device"]

    try:
        pulled = _run_async(_bounded_registry_pull(url, token, trust_env(services)))
    except Exception as exc:  # health: allow BLE001 -- the area filter degrades instead of failing the call
        logger.warning("HA registry lookup failed (%s: %s); area filter degraded", type(exc).__name__, exc)
        pulled = None
    if pulled is None:
        # Remember the failure briefly so a stalled or refusing HA costs one
        # timeout per window, not one per call.
        _REGISTRY_CACHE.update({"url": url, "token_hash": token_hash, "ts": 0.0,
                                "failed_at": time.time(), "entity_area": {}, "entity_device": {}})
        return {}, {}

    ent_area, ent_dev = pulled
    _REGISTRY_CACHE.update({"url": url, "token_hash": token_hash, "ts": time.time(),
                            "failed_at": 0.0, "entity_area": ent_area, "entity_device": ent_dev})
    return ent_area, ent_dev


def _warm_registry_maps(services: Services, *, url: str, token: str) -> tuple[dict[str, str], dict[str, str]]:
    """Area/device maps from a fresh cache for this instance, without a network call."""
    if (_registry_cache_matches(url, _registry_token_hash(token)) and _REGISTRY_CACHE["ts"]
            and time.time() - _REGISTRY_CACHE["ts"] < _REGISTRY_TTL):
        return _REGISTRY_CACHE["entity_area"], _REGISTRY_CACHE["entity_device"]
    return {}, {}


def _list_entities(
    services: Services,
    *,
    domain: Optional[str] = None,
    area: Optional[str] = None,
    entity_ids: Optional[Any] = None,
    name: Optional[str] = None,
    max_entities: Optional[int] = None,
) -> dict[str, Any]:
    """Fetch entity states from HA; filters are applied before the payload is built."""
    url, token = connection(services)
    states = api_request(services, "GET", "/api/states", url=url, token=token, timeout=15)
    # The registry is only needed to resolve rooms; a plain list stays one REST call.
    if area:
        entity_area, entity_device = _registry_area_map(services, url=url, token=token)
    else:
        entity_area, entity_device = _warm_registry_maps(services, url=url, token=token)
    allow, deny = _get_entity_filter_config(services)
    return _filter_and_summarize(
        states, domain=domain, area=area, entity_ids=entity_ids, name=name,
        max_entities=max_entities, entity_area=entity_area, entity_device=entity_device,
        allow=allow, deny=deny, max_config=_get_max_entities_config(services))


# ── Local-time twins for the timestamps Home Assistant answers in UTC ────────
# HA reports every timestamp in UTC, so the agent has to convert it by hand - which is where the
# wrong dates come from (a security device's last trigger read as the wrong evening). The instance's
# own zone is the one its frontend shows, so the local twin is computed with that;
# platforms.homeassistant.extra.timezone in config.yaml overrides it, and an unknown zone falls back
# to the machine's local time.
_TZ_CACHE: dict[str, Any] = {"ts": 0.0, "name": "", "url": "", "failed_at": 0.0}
_TZ_TTL = 3600.0  # the instance's zone changes with its configuration, not with the minute
_TZ_FAILURE_TTL = 60.0  # a failed /api/config is not retried on every state read


def _get_timezone_config(services: Services) -> str:
    """The operator's timezone override (``platforms.homeassistant.extra.timezone``), empty when unset."""
    try:
        extra = services.settings.platform("homeassistant").extra
    except ValueError:
        return ""
    value = extra.get("timezone")
    return value.strip() if isinstance(value, str) else ""


def _instance_timezone(services: Services, *, url: str, token: str) -> str:
    """The instance's configured time_zone (``/api/config``), cached for an hour.

    Empty when it cannot be read (the call failed, or the instance does not answer it): the
    caller then falls back to the machine's local time.
    """
    override = _get_timezone_config(services)
    if override:
        return override
    now = time.time()
    # Keyed by instance, like the registry cache: two profiles pointing at different Home
    # Assistants must not see each other's zone.
    if _TZ_CACHE.get("url") == url:
        if now - _TZ_CACHE.get("ts", 0.0) < _TZ_TTL:
            return _TZ_CACHE["name"]
        # A stalled or refusing instance must cost one timeout per window, not one per read.
        if now - _TZ_CACHE.get("failed_at", 0.0) < _TZ_FAILURE_TTL:
            return ""
    try:
        config = api_request(services, "GET", "/api/config", url=url, token=token, timeout=10)
    except Exception:  # health: allow BLE001 -- the zone is a nicety: a failed call must not fail the read
        logger.debug("homeassistant: could not read the instance time zone", exc_info=True)
        _TZ_CACHE.update(name=_TZ_CACHE.get("name", ""), ts=0.0, failed_at=now, url=url)
        return ""
    name = config.get("time_zone") if isinstance(config, dict) else ""
    if not isinstance(name, str) or not name.strip():
        _TZ_CACHE.update(name="", ts=now, url=url)
        return ""
    _TZ_CACHE.update(name=name.strip(), ts=now, url=url)
    return _TZ_CACHE["name"]


def _local_timestamp(value: Any, tz_name: str = "") -> Optional[str]:
    """One HA timestamp as an ISO string in ``tz_name`` (the machine's local zone when empty).

    None when the value is not a readable timestamp: the raw field then stays as it is.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    zone = None
    if tz_name:
        try:
            zone = ZoneInfo(tz_name)
        except (KeyError, ValueError):
            zone = None
    try:
        return moment.astimezone(zone).isoformat()
    except (OSError, OverflowError, ValueError):
        return None


# ── State reads and service calls ────────────────────────────────────────────


def _get_state(services: Services, entity_id: str) -> dict[str, Any]:
    url, token = connection(services)
    data = api_request(services, "GET", f"/api/states/{entity_id}", url=url, token=token, timeout=10)
    tz_name = _instance_timezone(services, url=url, token=token)
    attributes = dict(data.get("attributes") or {})
    local = _local_timestamp(attributes.get("last_triggered"), tz_name)
    if local:
        attributes["last_triggered_local"] = local
    out = {
        "entity_id": data["entity_id"], "state": data["state"], "attributes": attributes,
        "last_changed": data.get("last_changed"), "last_updated": data.get("last_updated")}
    # The UTC values stay as they are; the local twin is what the agent can present without doing
    # the conversion itself (and getting the date wrong).
    for field in ("last_changed", "last_updated"):
        local = _local_timestamp(out.get(field), tz_name)
        if local:
            out[f"{field}_local"] = local
    return out


def _build_service_payload(entity_id: Optional[str] = None, data: Optional[dict[str, Any]] = None) -> dict:
    """JSON payload for a HA service call; ``entity_id`` overrides data["entity_id"]."""
    payload: dict[str, Any] = dict(data or {})
    if entity_id:
        payload["entity_id"] = entity_id
    return payload


def _parse_service_response(domain: str, service: str, result: Any, entity_id: Optional[str] = None) -> dict[str, Any]:
    """Compact a HA service response. Handles both shapes: a bare list of changed states
    (default), and ``{"changed_states": [...], "service_response": {...}}`` (calls made with
    ``?return_response``, required by response services like weather.get_forecasts)."""
    affected = []
    service_response = None
    if isinstance(result, list):
        affected = [{"entity_id": s.get("entity_id", ""), "state": s.get("state", "")} for s in result if isinstance(s, dict)]
    elif isinstance(result, dict):
        for s in result.get("changed_states") or []:
            if isinstance(s, dict):
                affected.append({"entity_id": s.get("entity_id", ""), "state": s.get("state", "")})
        if result.get("service_response") is not None:
            service_response = result["service_response"]
    out: dict[str, Any] = {"success": True, "service": f"{domain}.{service}", "affected_entities": affected}
    if service_response is not None:
        out["service_response"] = service_response
        return out
    target_missing = (
        entity_id and "." in entity_id and "," not in entity_id
        and not any(state["entity_id"] == entity_id for state in affected)
    )
    if entity_id and (not affected or target_missing):
        out["success"] = False
        if not affected:
            out["error"] = f"{domain}.{service} affected no entities for {entity_id}"
        else:
            out["error"] = f"{domain}.{service} did not change {entity_id}"
    return out


# How long to wait for a device that confirms after the service call returns: a Zigbee or
# Wi-Fi plug flips its state ~150-300 ms after HA answers, too late for the service response to
# include the change. Re-read the state at these intervals (1.5 s in all).
_STATE_CONFIRM_DELAYS = (0.25, 0.5, 0.75)

# Services that name the state they put an entity in, and the states that satisfy them.
_TARGET_STATES = {
    "turn_off": ("off",),
    "lock": ("locked",),
    "unlock": ("unlocked",),
    "open": ("open",),
    "open_cover": ("open",),
    "close_cover": ("closed",),
    "open_valve": ("open",),
    "close_valve": ("closed",),
}


def _requested_state_reached(service: str, state: Any) -> Optional[bool]:
    """Whether *state* is the state *service* asks for; None when the service names no state.

    ``toggle`` always asks for a change, so it is never already satisfied. ``turn_on`` is met by
    any active state: a media player or climate entity reports ``playing``/``heat``, not ``on``.
    """
    if service == "toggle":
        return False
    if service == "turn_on":
        return state not in ("off", "unavailable", "unknown", None)
    targets = _TARGET_STATES.get(service)
    return None if targets is None else state in targets


def _verify_unchanged_entity(
    services: Services, out: dict[str, Any], domain: str, service: str, entity_id: str,
    observed: Any, *, url: str, token: str,
) -> dict[str, Any]:
    """HA accepted the call and reported no changed state for an entity that exists in the right
    domain. Say what actually happened instead of assuming the request was already satisfied."""
    del out["error"]
    out["success"] = True
    reached = _requested_state_reached(service, observed)
    if reached:
        out["note"] = (f"{entity_id} was already in state '{observed}'; the call changed the affected_entities listed."
                       if out["affected_entities"] else
                       f"{entity_id} was already in state '{observed}' — nothing to change.")
        return out
    if reached is None:
        # No target state to compare with (set_cover_position, set_temperature, ...).
        out["note"] = (
            f"{domain}.{service} was accepted; Home Assistant reported no state change for "
            f"{entity_id} (state '{observed}'). Check with ha_get_state if the change matters."
        )
        return out
    current, recheck_failed = observed, False
    for delay in _STATE_CONFIRM_DELAYS:
        if delay:
            time.sleep(delay)
        try:
            current = (api_request(
                services, "GET", f"/api/states/{entity_id}", url=url, token=token, timeout=5)).get("state")
        except Exception:  # health: allow BLE001 -- a failed recheck is reported below, not raised
            recheck_failed = True
            break
        moved = current != observed and current not in ("unavailable", "unknown", None)
        if moved or _requested_state_reached(service, current):
            out["affected_entities"].append({"entity_id": entity_id, "state": current})
            out["note"] = f"{entity_id} is now '{current}' (the device confirmed after the call returned)."
            return out
    out["success"] = False
    waited = "could not be re-checked" if recheck_failed else f"after {sum(_STATE_CONFIRM_DELAYS):g} s"
    still = "still " if current == observed else ""
    out["error"] = (
        f"{domain}.{service} was accepted but {entity_id} is {still}'{current}' ({waited}): the device "
        "may be offline or slow to confirm. Check it with ha_get_state before retrying."
    )
    return out


def _call_service(
    services: Services, domain: str, service: str,
    entity_id: Optional[str] = None, data: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    url, token = connection(services)
    payload = _build_service_payload(entity_id, data)
    # A service can also take a single target in data. Exclude selectors like
    # "all", lists, and entity references belonging to a different domain.
    target = payload.get("entity_id")
    if not entity_id and isinstance(target, str) and _ENTITY_ID_RE.fullmatch(target):
        if domain == "homeassistant" or target.startswith(f"{domain}."):
            entity_id = target
    # Read the baseline so verification can detect a synchronous change that the service
    # response omitted, even if the target is already in the requested state by then.
    baseline = None
    if entity_id:
        try:
            baseline = api_request(services, "GET", f"/api/states/{entity_id}", url=url, token=token, timeout=5)
        except Exception:  # health: allow BLE001 -- verification works without a baseline
            baseline = None
    path = f"/api/services/{domain}/{service}"
    try:
        result = api_request(services, "POST", path, url=url, token=token, timeout=15, payload=payload)
    except HaApiError as e:
        # Response services (e.g. weather.get_forecasts) 400 unless the call asks for the
        # response; plain services 400 when it does — so retry once with the flag only when
        # HA says responses are required.
        if "requires responses" in e.message:
            result = api_request(
                services, "POST", f"{path}?return_response", url=url, token=token, timeout=15, payload=payload)
        else:
            raise
    out = _parse_service_response(domain, service, result, entity_id)
    if out.get("success") is False and entity_id:
        # HA answers with the states changed under this call's context. That can name other entities (a
        # group's members, say) and not the target, so read the target itself when the response omits it.
        try:
            state = api_request(services, "GET", f"/api/states/{entity_id}", url=url, token=token, timeout=10)
        except HaApiError as e:
            if e.status == 404:
                out["error"] = (
                    f"{entity_id} does not exist in Home Assistant. "
                    "Check the exact entity_id with ha_list_entities."
                )
            else:
                out["error"] += f" (could not verify {entity_id}: HTTP {e.status})"
            return out
        except Exception as e:  # health: allow BLE001 -- the call already succeeded; report the failed check
            out["error"] += f" (could not verify {entity_id}: {e})"
            return out
        actual_domain = state["entity_id"].split(".", 1)[0]
        # The homeassistant.* services (turn_on, toggle, update_entity, ...) act on entities of
        # any domain, so a domain mismatch there is not a mistake.
        if actual_domain != domain and domain != "homeassistant":
            out["error"] = (
                f"{domain}.{service} cannot target {entity_id} in the '{actual_domain}' domain. "
                f"Call {actual_domain}.{service} instead."
            )
            return out
        if (
            baseline
            and state.get("state") != baseline.get("state")
            and state.get("state") not in ("unavailable", "unknown", None)
        ):
            out["success"] = True
            del out["error"]
            out["affected_entities"].append({"entity_id": entity_id, "state": state["state"]})
            out["note"] = (
                f"{entity_id} changed from '{baseline['state']}' to '{state['state']}' "
                f"after {domain}.{service}. The service response did not include {entity_id}."
            )
            return out
        if state.get("state") in ("unavailable", "unknown", None):
            # The entity dropped out — report as something needing a recheck, not as success.
            out["success"] = False
            out["error"] = (
                f"{domain}.{service} was accepted but {entity_id} is "
                f"'{state['state']}': the device may be offline or slow to confirm. "
                "Check it with ha_get_state before retrying."
            )
            return out
        return _verify_unchanged_entity(
            services, out, domain, service, entity_id, state.get("state"), url=url, token=token)
    return out


def _list_services(services: Services, domain: Optional[str] = None) -> dict[str, Any]:
    """Available services, optionally filtered by domain, compacted for context."""
    url, token = connection(services)
    services_list = api_request(services, "GET", "/api/services", url=url, token=token, timeout=15)
    if domain:
        services_list = [s for s in services_list if s.get("domain") == domain]
    result = []
    for svc_domain in services_list:
        domain_services = {}
        for svc_name, svc_info in svc_domain.get("services", {}).items():
            svc_entry: dict[str, Any] = {"description": svc_info.get("description", "")}
            fields = svc_info.get("fields", {})
            if fields:
                svc_entry["fields"] = {
                    k: v.get("description", "") for k, v in fields.items() if isinstance(v, dict)}
            domain_services[svc_name] = svc_entry
        result.append({"domain": svc_domain.get("domain", ""), "services": domain_services})
    return {"count": len(result), "domains": result}


# ── tool handlers (args mapping -> dict, ToolError on failure) ───────────────
# ``hermes_sdk.ToolError`` is a value, not an exception: a handler returns one so the model
# receives ``{"error": <message>}``. Every handler therefore returns ``dict | ToolError``.


def _dispatch(run, log_name: str, fail_msg: str) -> dict | ToolError:
    """Run one tool body; expected failures become a ToolError the model can act on."""
    try:
        return run()
    except HttpError as e:
        return ToolError(f"{fail_msg}: {refusal_message(str(e))}")
    except HaApiError as e:
        logger.error("%s error: %s", log_name, e)
        return ToolError(f"{fail_msg}: {e}")
    except ValueError as e:
        return ToolError(f"{fail_msg}: {e}")
    except Exception as e:  # health: allow BLE001 -- tool errors are reported to the model
        logger.error("%s error: %s", log_name, e)
        return ToolError(f"{fail_msg}: {e}")


def handle_list_entities(services: Services, args: Mapping[str, Any]) -> dict | ToolError:
    max_entities = args.get("max")
    if isinstance(max_entities, str):
        try:
            max_entities = int(max_entities)
        except ValueError:
            return ToolError(f"Invalid 'max' value: {max_entities!r} (expected a positive integer)")
    return _dispatch(
        lambda: _list_entities(
            services, domain=args.get("domain"), area=args.get("area"),
            entity_ids=args.get("entity_ids"), name=args.get("name"), max_entities=max_entities),
        "ha_list_entities", "Failed to list entities")


def handle_get_state(services: Services, args: Mapping[str, Any]) -> dict | ToolError:
    entity_id = args.get("entity_id") or ""
    if not entity_id:
        return ToolError("Missing required parameter: entity_id")
    # fullmatch: a terminal LF passes match(), misses an exact denylist entry, and is
    # dropped from the request URL, so the denied entity would be read.
    if not _ENTITY_ID_RE.fullmatch(entity_id):
        return ToolError(f"Invalid entity_id format: {entity_id!r}")
    allow, deny = _get_entity_filter_config(services)
    violation = _operator_filter_violation(entity_id, allow, deny)
    if violation:
        return ToolError(
            f"{entity_id} is excluded by operator config ({violation}). "
            "Use ha_list_entities with a filter to discover an alternative "
            "entity, or ask the operator to adjust the allow/deny lists.")
    return _dispatch(
        lambda: _get_state(services, entity_id),
        "ha_get_state", f"Failed to get state for {entity_id}")


def handle_list_services(services: Services, args: Mapping[str, Any]) -> dict | ToolError:
    return _dispatch(
        lambda: _list_services(services, domain=args.get("domain")),
        "ha_list_services", "Failed to list services")


def handle_call_service(services: Services, args: Mapping[str, Any]) -> dict | ToolError:
    domain = args.get("domain") or ""
    service = args.get("service") or ""
    if not domain or not service:
        return ToolError("Missing required parameters: domain and service")
    # Validate the whole selector BEFORE the blocklist. Unlike match(), fullmatch()
    # rejects a terminal LF, which a URL parser could otherwise remove after this check.
    if not _SERVICE_NAME_RE.fullmatch(domain):
        return ToolError(f"Invalid domain format: {domain!r}")
    if not _SERVICE_NAME_RE.fullmatch(service):
        return ToolError(f"Invalid service format: {service!r}")
    if domain in _BLOCKED_DOMAINS:
        return ToolError(
            f"Service domain '{domain}' is blocked for security. "
            f"Blocked domains: {', '.join(sorted(_BLOCKED_DOMAINS))}")
    entity_id = args.get("entity_id")
    if entity_id and not _ENTITY_ID_RE.fullmatch(entity_id):
        return ToolError(f"Invalid entity_id format: {entity_id!r}")
    data = args.get("data")
    if isinstance(data, str):  # XML tool-calling mode delivers data as a JSON string
        try:
            data = json.loads(data) if data.strip() else None
        except json.JSONDecodeError as e:
            return ToolError(f"Invalid JSON string in 'data' parameter: {e}")
    if data is not None and not isinstance(data, dict):
        return ToolError(
            f"Invalid 'data' parameter: expected a JSON object, got {type(data).__name__}")
    # Operator allow/deny lists also govern control: refuse before any network call.
    # Checked on the payload actually sent (entity_id overrides data["entity_id"]).
    allow, deny = _get_entity_filter_config(services)
    if allow or deny:
        violation = _service_call_violation(domain, service, _build_service_payload(entity_id, data), allow, deny)
    else:
        violation = None
    if violation:
        return ToolError(f"Refused by operator config: {violation}")
    return _dispatch(
        lambda: _call_service(services, domain, service, entity_id, data),
        "ha_call_service", f"Failed to call {domain}.{service}")


__all__ = [
    "TOOLSET",
    "ha_available",
    "handle_call_service",
    "handle_get_state",
    "handle_list_entities",
    "handle_list_services",
]
