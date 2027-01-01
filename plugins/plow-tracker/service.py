"""Service logic for the plow-tracker plugin.

Talks to the Town of Niagara-on-the-Lake Snow Plow Tracker, a public Telus FOCUS
portal at ``notl.focus511.com``:

1. ``POST /ajax/pfp_handler`` returns the portal's ``cie_no`` and ``portal_id``;
2. ``GET /<cie_no>/portal-config-<portal_id>.json`` holds the label maps
   (``text_hash``) and the layer / operation / level-of-service / state hashes;
3. ``GET /<cie_no>/portal-geojson-<portal_id>.json`` is a FeatureCollection of street
   and sidewalk segments whose ``layer_hash`` codes are translated through the config;
4. ``GET /<cie_no>/portal-equipment-<portal_id>.json`` holds plow positions (empty
   when no plows are reporting) and its own ``generation_date_gmt``.

The parsed snapshot is cached in the profile's plugin state for ``cache_ttl_seconds``
(default 120 s). A failed refresh serves the last cached snapshot labelled ``stale``
with the error attached; with no cache it raises ``PlowError``.

Nothing here invents a value: the feed's own state labels are reported verbatim (with
an explicitly derived ``state_category``), and generation times are the portal's own
``generation_date_gmt`` strings.
"""

from __future__ import annotations

import math
import re
import time
import unicodedata
from datetime import datetime, timezone
from typing import Any, Callable

from .transport import FetchError, HttpTransport

HOST = "notl.focus511.com"
PORTAL_URL = f"https://{HOST}/"
DISCOVERY_URL = f"{PORTAL_URL}ajax/pfp_handler"
DEFAULT_CITY = "Town of Niagara-on-the-Lake"
SOURCE = "Town of Niagara-on-the-Lake Snow Plow Tracker (Telus FOCUS)"

DEFAULT_CACHE_TTL = 120
DEFAULT_TIMEOUT = 20
DEFAULT_INTERVAL_MINUTES = 5
DEFAULT_LIMIT = 50
MAX_LIMIT = 500

SNAPSHOT_KEY = "snapshot.notl"
SNAPSHOT_SCHEMA = 1

STATE_CATEGORIES = ("serviced", "no_recent_service", "not_maintained", "unknown")

_GENERATION_AGE_NOTE = (
    "The Town describes the Plow Tracker as a pilot service; its disclaimer says the data "
    "is provided 'as is' and 'as available' and that display of serviced sections is "
    "delayed for security reasons."
)
_WINDOW_NOTE = (
    "The Town's snow-procedures page says the tracker is updated about every 15 minutes "
    "and covers servicing within the past 48 hours; the feed advertises a generation "
    "interval of {minutes} minutes. Data may be empty, delayed or incomplete."
)
_INFORMATIONAL_NOTE = (
    "Informational only: this does not confirm that a road is cleared, safe or currently "
    "being plowed; follow Town notices and emergency instructions."
)


class PlowError(RuntimeError):
    """An expected failure the tools report verbatim to the model or user."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


# ── small helpers ──────────────────────────────────────────────────────────────


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_utc(value: Any) -> float | None:
    """Parse an ISO-8601 timestamp (the portal publishes ``...Z``) to epoch seconds."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def age_seconds(now: float, generated: Any) -> int | None:
    """Seconds between the portal's generation time and *now*, clamped at zero."""
    parsed = parse_iso_utc(generated)
    if parsed is None:
        return None
    return max(0, int(round(now - parsed)))


def match_key(text: Any) -> str:
    """Lower-case, accent-stripped, punctuation-collapsed key used for matching and grouping."""
    if not isinstance(text, str):
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    folded = stripped.casefold().replace("'", "").replace("\u2019", "")
    return " ".join(re.sub(r"[^0-9a-z]+", " ", folded).split())


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
        return number if number > 0 else None
    return None


def _clean_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    return cleaned or None


def _filter_text(value: Any, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise PlowError(f"{name} must be a string.", reason="invalid_arguments")
    cleaned = value.strip()
    return cleaned or None


def _validate_limit(limit: Any) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise PlowError("limit must be an integer between 1 and 500.", reason="invalid_arguments")
    if limit < 1 or limit > MAX_LIMIT:
        raise PlowError(
            f"limit must be between 1 and {MAX_LIMIT}.", reason="invalid_arguments"
        )
    return limit


def state_category(label: str | None) -> str:
    """Classify a state label into a coarse category; the raw label is always kept too."""
    if not label:
        return "unknown"
    low = label.casefold()
    if "not town maintained" in low:
        return "not_maintained"
    if "no recent servicing" in low:
        return "no_recent_service"
    if "serviced within" in low:
        return "serviced"
    return "unknown"


# ── config translation ─────────────────────────────────────────────────────────


def _translate(text_hash: dict[str, Any], text_id: Any) -> str | None:
    entry = text_hash.get(text_id) if isinstance(text_id, str) else None
    if isinstance(entry, str):
        return _clean_text(entry)
    if isinstance(entry, dict):
        for lang in ("en", "fr"):
            label = _clean_text(entry.get(lang))
            if label:
                return label
    return None


def _label_for(hash_map: dict[str, Any], text_hash: dict[str, Any], code: Any) -> str | None:
    """Translated label for a code id, or None when the config does not translate it."""
    entry = hash_map.get(code) if isinstance(code, str) else None
    if isinstance(entry, dict):
        label = _translate(text_hash, entry.get("text_id"))
        if label:
            return label
    return None


def _text_hash(config: dict[str, Any]) -> dict[str, Any]:
    value = config.get("text_hash")
    return value if isinstance(value, dict) else {}


def _hash(config: dict[str, Any], name: str) -> dict[str, Any]:
    value = config.get(name)
    return value if isinstance(value, dict) else {}


def _parse_config(config: dict[str, Any]) -> dict[str, Any]:
    """Build the label maps and equipment-to-operation map from portal-config JSON."""
    text_hash = _text_hash(config)
    layers_hash = _hash(config, "layer_hash")
    operations_hash = _hash(config, "operation_hash")
    levels_hash = _hash(config, "level_of_service_hash")
    states_hash = _hash(config, "state_hash")

    layers: dict[str, str] = {}
    for layer_id in layers_hash:
        if isinstance(layer_id, str):
            layers[layer_id] = _label_for(layers_hash, text_hash, layer_id) or layer_id

    operations: dict[str, dict[str, Any]] = {}
    equipment_ops: dict[str, str] = {}
    for op_id, entry in operations_hash.items():
        if not isinstance(op_id, str):
            continue
        parent = entry.get("parent_layer") if isinstance(entry, dict) else None
        parent_id = parent if isinstance(parent, str) and parent in layers else None
        operations[op_id] = {
            "label": _label_for(operations_hash, text_hash, op_id) or op_id,
            "layer_id": parent_id,
            "layer": layers.get(parent_id, parent_id) if parent_id else None,
        }
        if isinstance(entry, dict) and isinstance(entry.get("equipment_array"), list):
            for eq_id in entry["equipment_array"]:
                clean = _clean_text(eq_id) if isinstance(eq_id, str) else None
                if clean:
                    equipment_ops.setdefault(clean, op_id)

    levels: dict[str, str] = {}
    for level_id in levels_hash:
        if isinstance(level_id, str):
            levels[level_id] = (
                _label_for(levels_hash, text_hash, level_id) or level_id
            )

    states: dict[str, dict[str, str]] = {}
    for state_id in states_hash:
        if isinstance(state_id, str):
            label = _label_for(states_hash, text_hash, state_id) or state_id
            states[state_id] = {"label": label, "category": state_category(label)}

    properties = config.get("properties")
    config_gen = (
        _clean_text(properties.get("generation_date_gmt"))
        if isinstance(properties, dict)
        else None
    )
    interval = _positive_int(properties.get("generation_interval_minute")) if isinstance(properties, dict) else None

    disclaimer_url = _clean_text(config.get("disclaimer_redirect_url"))
    if disclaimer_url and not disclaimer_url.lower().startswith(("https://", "http://")):
        disclaimer_url = None

    return {
        "layers": layers,
        "operations": operations,
        "equipment_ops": equipment_ops,
        "levels": levels,
        "states": states,
        "generation_time": config_gen,
        "generation_interval_minutes": interval or DEFAULT_INTERVAL_MINUTES,
        "disclaimer_url": disclaimer_url,
        "equipment_enabled": bool(config.get("is_equipment_location_active", True)),
    }


# ── portal payload parsing ─────────────────────────────────────────────────────


def _require_object(payload: Any, what: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise PlowError(f"The {what} was not a JSON object.", reason="bad_upstream_response")
    return payload


def _feature_list(payload: dict[str, Any], what: str) -> list[Any]:
    features = payload.get("features")
    if not isinstance(features, list):
        raise PlowError(
            f"The {what} has no features list.", reason="bad_upstream_response"
        )
    return features


def _generation_of(payload: dict[str, Any]) -> str | None:
    properties = payload.get("properties")
    if isinstance(properties, dict):
        return _clean_text(properties.get("generation_date_gmt"))
    return None


def _pick_display_name(variants: dict[str, int]) -> str:
    """Pick the most natural published spelling for a street's merged name variants."""
    mixed_case = [name for name in variants if not name.isupper()]
    pool = mixed_case or list(variants)
    return sorted(pool, key=lambda name: (-variants[name], name))[0]


def _parse_roads(geojson: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    """Aggregate the segment FeatureCollection by street name."""
    features = _feature_list(geojson, "portal map data")
    layers_map: dict[str, str] = config["layers"]
    operations_map: dict[str, dict[str, Any]] = config["operations"]
    levels_map: dict[str, str] = config["levels"]
    states_map: dict[str, dict[str, str]] = config["states"]

    streets_raw: dict[str, dict[str, Any]] = {}
    layer_stats: dict[str, dict[str, Any]] = {}
    op_stats: dict[tuple[str, str], dict[str, Any]] = {}
    accepted = 0
    ignored = 0

    for index, feature in enumerate(features):
        if not isinstance(feature, dict):
            ignored += 1
            continue
        properties = feature.get("properties")
        if not isinstance(properties, dict):
            ignored += 1
            continue
        raw_name = properties.get("street_name")
        if not isinstance(raw_name, str):
            ignored += 1
            continue
        published_name = " ".join(raw_name.split())
        key = match_key(published_name)
        layer_hash = properties.get("layer_hash")
        if not key or not isinstance(layer_hash, dict) or not layer_hash:
            ignored += 1
            continue
        accepted += 1

        feature_id = feature.get("id")
        if isinstance(feature_id, (str, int)) and not isinstance(feature_id, bool):
            segment_id = str(feature_id)
        else:
            segment_id = f"#{index}"

        street = streets_raw.setdefault(
            key, {"variants": {}, "segments": set(), "services": {}}
        )
        street["variants"][published_name] = street["variants"].get(published_name, 0) + 1
        street["segments"].add(segment_id)

        seen_ops: set[tuple[str, str]] = set()
        for layer_id, ops in layer_hash.items():
            if not isinstance(layer_id, str) or not isinstance(ops, dict):
                continue
            layer = layer_stats.setdefault(
                layer_id, {"segments": 0, "streets": set(), "operations": set()}
            )
            layer["segments"] += 1
            layer["streets"].add(key)
            for op_id, codes in ops.items():
                if not isinstance(op_id, str) or (layer_id, op_id) in seen_ops:
                    continue
                seen_ops.add((layer_id, op_id))
                layer["operations"].add(op_id)

                values = codes if isinstance(codes, dict) else {}
                level_id = _clean_text(values.get("level_of_service"))
                state_id = _clean_text(values.get("state"))
                level_label = levels_map.get(level_id, level_id) if level_id else None
                state_info = (
                    states_map.get(state_id)
                    if state_id
                    else None
                )
                state_label = state_info["label"] if state_info else state_id
                category = state_info["category"] if state_info else "unknown"

                street["services"][(layer_id, op_id, level_id, state_id)] = (
                    street["services"].get((layer_id, op_id, level_id, state_id), 0) + 1
                )

                stats = op_stats.setdefault(
                    (layer_id, op_id),
                    {
                        "segments": 0,
                        "streets": set(),
                        "levels": {},
                        "states": {},
                        "categories": {},
                    },
                )
                stats["segments"] += 1
                stats["streets"].add(key)
                level_key = level_label or "unknown"
                state_key = state_label or "unknown"
                stats["levels"][level_key] = stats["levels"].get(level_key, 0) + 1
                stats["states"][state_key] = stats["states"].get(state_key, 0) + 1
                stats["categories"][category] = stats["categories"].get(category, 0) + 1

    streets: list[dict[str, Any]] = []
    for key in sorted(streets_raw):
        raw = streets_raw[key]
        services: list[dict[str, Any]] = []
        for (layer_id, op_id, level_id, state_id), count in raw["services"].items():
            op_info = operations_map.get(op_id, {})
            state_info = states_map.get(state_id) if state_id else None
            services.append(
                {
                    "layer": layers_map.get(layer_id, layer_id),
                    "operation": op_info.get("label", op_id),
                    "level_of_service": (
                        levels_map.get(level_id, level_id) if level_id else None
                    ),
                    "state": state_info["label"] if state_info else state_id,
                    "state_category": (
                        state_info["category"] if state_info else "unknown"
                    ),
                    "segments": count,
                    "layer_id": layer_id,
                    "operation_id": op_id,
                    "level_of_service_id": level_id,
                    "state_id": state_id,
                }
            )
        services.sort(
            key=lambda s: (
                s["layer"].casefold(),
                s["operation"].casefold(),
                (s["level_of_service"] or "").casefold(),
                (s["state"] or "").casefold(),
                s["layer_id"],
                s["operation_id"],
                s["level_of_service_id"] or "",
                s["state_id"] or "",
            )
        )
        streets.append(
            {
                "street": _pick_display_name(raw["variants"]),
                "street_key": key,
                "segment_count": len(raw["segments"]),
                "name_variants": sorted(raw["variants"]),
                "services": services,
            }
        )

    layers: list[dict[str, Any]] = []
    for layer_id in sorted(layer_stats, key=lambda lid: (layers_map.get(lid, lid).casefold(), lid)):
        stats = layer_stats[layer_id]
        layers.append(
            {
                "layer": layers_map.get(layer_id, layer_id),
                "layer_id": layer_id,
                "streets": len(stats["streets"]),
                "segments": stats["segments"],
                "operations": sorted(
                    {operations_map.get(op_id, {}).get("label", op_id) for op_id in stats["operations"]}
                ),
            }
        )

    operations: list[dict[str, Any]] = []
    for layer_id, op_id in sorted(
        op_stats,
        key=lambda item: (
            layers_map.get(item[0], item[0]).casefold(),
            operations_map.get(item[1], {}).get("label", item[1]).casefold(),
            item[0],
            item[1],
        ),
    ):
        stats = op_stats[(layer_id, op_id)]
        categories = {
            category: stats["categories"].get(category, 0) for category in STATE_CATEGORIES
        }
        operations.append(
            {
                "layer": layers_map.get(layer_id, layer_id),
                "layer_id": layer_id,
                "operation": operations_map.get(op_id, {}).get("label", op_id),
                "operation_id": op_id,
                "segments": stats["segments"],
                "streets": len(stats["streets"]),
                "by_level_of_service": dict(sorted(stats["levels"].items())),
                "by_state": dict(sorted(stats["states"].items())),
                "by_state_category": categories,
            }
        )

    service_entries = sum(op["segments"] for op in operations)
    by_category = {
        category: sum(op["by_state_category"][category] for op in operations)
        for category in STATE_CATEGORIES
    }
    by_level: dict[str, int] = {}
    for op in operations:
        for label, count in op["by_level_of_service"].items():
            by_level[label] = by_level.get(label, 0) + count

    return {
        "segments": accepted,
        "street_count": len(streets),
        "layers": layers,
        "operations": operations,
        "service_entries": service_entries,
        "by_state_category": by_category,
        "by_level_of_service": dict(sorted(by_level.items())),
        "streets": streets,
        "ignored_features": ignored,
        "generation_time": _generation_of(geojson),
    }


def _parse_equipment(equipment: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    """Normalize the plow-position FeatureCollection (empty when no plows report)."""
    features = _feature_list(equipment, "portal plow positions")
    operations_map: dict[str, dict[str, Any]] = config["operations"]
    equipment_ops: dict[str, str] = config["equipment_ops"]

    plows: list[dict[str, Any]] = []
    ignored = 0
    for feature in features:
        if not isinstance(feature, dict):
            ignored += 1
            continue
        raw_id = feature.get("id")
        if isinstance(raw_id, str):
            plow_id = raw_id.strip()
        elif isinstance(raw_id, int) and not isinstance(raw_id, bool):
            plow_id = str(raw_id)
        else:
            plow_id = ""
        geometry = feature.get("geometry")
        coords = geometry.get("coordinates") if isinstance(geometry, dict) else None
        if (
            not plow_id
            or not isinstance(geometry, dict)
            or geometry.get("type") != "Point"
            or not isinstance(coords, list)
            or len(coords) < 2
        ):
            ignored += 1
            continue
        lon, lat = coords[0], coords[1]
        if (
            isinstance(lon, bool)
            or isinstance(lat, bool)
            or not isinstance(lon, (int, float))
            or not isinstance(lat, (int, float))
            or not math.isfinite(float(lon))
            or not math.isfinite(float(lat))
            or not (-180.0 <= float(lon) <= 180.0)
            or not (-90.0 <= float(lat) <= 90.0)
        ):
            ignored += 1
            continue

        op_id = equipment_ops.get(plow_id)
        op_info = operations_map.get(op_id, {}) if op_id else {}
        raw_props = feature.get("properties")
        extra = {}
        if isinstance(raw_props, dict):
            for key, value in raw_props.items():
                if isinstance(key, str) and (
                    value is None or isinstance(value, (str, int, float, bool))
                ):
                    extra[key] = value
        plows.append(
            {
                "id": plow_id,
                "latitude": float(lat),
                "longitude": float(lon),
                "operation_id": op_id,
                "operation": op_info.get("label", op_id) if op_id else None,
                "layer_id": op_info.get("layer_id"),
                "layer": op_info.get("layer"),
                "properties": extra,
            }
        )

    plows.sort(key=lambda plow: plow["id"])
    return {
        "plows": plows,
        "ignored_features": ignored,
        "generation_time": _generation_of(equipment),
    }


# ── service ────────────────────────────────────────────────────────────────────


class PlowService:
    """Cached access to the Town of Niagara-on-the-Lake plow portal."""

    def __init__(
        self,
        services: Any,
        *,
        transport: Any = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._services = services
        self._clock = clock
        timeout = self._positive_setting("request_timeout_seconds", DEFAULT_TIMEOUT)
        self._transport = transport or HttpTransport(services, timeout=timeout)

    # ── settings and cache plumbing ──────────────────────────────────────────

    def _setting(self, key: str, default: Any) -> Any:
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return default
        try:
            value = settings.get(key, default)
        except Exception:
            return default
        return default if value is None else value

    def _positive_setting(self, key: str, default: int) -> int:
        value = self._setting(key, default)
        try:
            number = int(value)
        except (TypeError, ValueError):
            return default
        return number if number > 0 else default

    def _cache_ttl(self) -> int:
        value = self._setting("cache_ttl_seconds", DEFAULT_CACHE_TTL)
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return DEFAULT_CACHE_TTL

    def _read_cache(self) -> dict[str, Any] | None:
        state = getattr(self._services, "state", None)
        if state is None:
            return None
        try:
            entry = state.get(SNAPSHOT_KEY)
        except Exception:
            return None
        if not isinstance(entry, dict) or entry.get("schema") != SNAPSHOT_SCHEMA:
            return None
        fetched_at = entry.get("fetched_at")
        snapshot = entry.get("snapshot")
        if isinstance(fetched_at, bool) or not isinstance(fetched_at, (int, float)):
            return None
        if not isinstance(snapshot, dict):
            return None
        portal = snapshot.get("portal")
        roads = snapshot.get("roads")
        if (
            not isinstance(snapshot.get("city"), str)
            or not isinstance(portal, dict)
            or not isinstance(roads, dict)
            or not isinstance(roads.get("streets"), list)
            or not isinstance(snapshot.get("plows"), list)
            or not isinstance(snapshot.get("generation"), dict)
        ):
            return None
        return {"fetched_at": float(fetched_at), "snapshot": snapshot}

    def _write_cache(self, snapshot: dict[str, Any], fetched_at: float) -> None:
        state = getattr(self._services, "state", None)
        if state is None:
            return
        try:
            state.set(
                SNAPSHOT_KEY,
                {"schema": SNAPSHOT_SCHEMA, "fetched_at": fetched_at, "snapshot": snapshot},
            )
        except Exception:
            pass

    def _load_snapshot(self, *, refresh: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
        """Return ``(snapshot, meta)``, using the cache when fresh."""
        ttl = self._cache_ttl()
        now = self._clock()
        cached = self._read_cache() if ttl > 0 else None
        if cached is not None and not refresh:
            age = now - cached["fetched_at"]
            if 0 <= age < ttl:
                meta = {
                    "cached": True,
                    "stale": False,
                    "fetched_at": iso_utc(cached["fetched_at"]),
                    "cache_age_seconds": int(age),
                }
                return cached["snapshot"], meta

        try:
            snapshot = self._fetch_snapshot(now)
        except FetchError as exc:
            if cached is not None:
                return self._stale(cached, now, str(exc))
            reason = "bad_upstream_response" if exc.kind == "parse" else "fetch_failed"
            raise PlowError(str(exc), reason=reason) from exc
        except PlowError as exc:
            if cached is not None:
                return self._stale(cached, now, str(exc))
            raise

        if ttl > 0:
            self._write_cache(snapshot, now)
        meta = {
            "cached": False,
            "stale": False,
            "fetched_at": iso_utc(now),
            "cache_age_seconds": 0,
        }
        return snapshot, meta

    @staticmethod
    def _stale(
        cached: dict[str, Any], now: float, error: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        age = max(0, now - cached["fetched_at"])
        meta = {
            "cached": True,
            "stale": True,
            "fetched_at": iso_utc(cached["fetched_at"]),
            "cache_age_seconds": int(age),
            "error": error,
        }
        return cached["snapshot"], meta

    def _fetch_snapshot(self, now: float) -> dict[str, Any]:
        discovery = _require_object(
            self._transport.post_json(
                "portal discovery", DISCOVERY_URL, allowed_hosts={HOST}
            ),
            "portal discovery response",
        )
        summary = discovery.get("config")
        if not isinstance(summary, dict):
            raise PlowError(
                "The portal discovery response has no config object.",
                reason="bad_upstream_response",
            )
        if summary.get("is_enabled") is False:
            raise PlowError(
                "The Town's plow portal is currently marked disabled (is_enabled is false).",
                reason="portal_unavailable",
            )
        cie_no = _positive_int(summary.get("cie_no"))
        portal_id = _positive_int(summary.get("portal_id"))
        if cie_no is None or portal_id is None:
            raise PlowError(
                "The portal discovery response is missing a valid cie_no or portal_id.",
                reason="bad_upstream_response",
            )
        city = _clean_text(summary.get("city_name")) or DEFAULT_CITY
        base = f"{PORTAL_URL}{cie_no}/"

        config_payload = _require_object(
            self._transport.get_json(
                "portal config",
                f"{base}portal-config-{portal_id}.json",
                allowed_hosts={HOST},
            ),
            "portal config response",
        )
        geojson_payload = _require_object(
            self._transport.get_json(
                "portal map data",
                f"{base}portal-geojson-{portal_id}.json",
                allowed_hosts={HOST},
            ),
            "portal map response",
        )
        equipment_payload = _require_object(
            self._transport.get_json(
                "portal plow positions",
                f"{base}portal-equipment-{portal_id}.json",
                allowed_hosts={HOST},
            ),
            "portal plow-position response",
        )

        config = _parse_config(config_payload)
        roads = _parse_roads(geojson_payload, config)
        equipment = _parse_equipment(equipment_payload, config)
        return {
            "schema": SNAPSHOT_SCHEMA,
            "city": city,
            "portal": {"cie_no": cie_no, "portal_id": portal_id},
            "generation_interval_minutes": config["generation_interval_minutes"],
            "disclaimer_url": config["disclaimer_url"],
            "equipment_enabled": config["equipment_enabled"],
            "generation": {
                "config": config["generation_time"],
                "roads": roads["generation_time"],
                "plows": equipment["generation_time"],
            },
            "roads": {
                "segments": roads["segments"],
                "street_count": roads["street_count"],
                "layers": roads["layers"],
                "operations": roads["operations"],
                "service_entries": roads["service_entries"],
                "by_state_category": roads["by_state_category"],
                "by_level_of_service": roads["by_level_of_service"],
                "streets": roads["streets"],
            },
            "plows": equipment["plows"],
            "ignored": {
                "roads": roads["ignored_features"],
                "plows": equipment["ignored_features"],
            },
            "fetched_from": {
                "config": f"{base}portal-config-{portal_id}.json",
                "geojson": f"{base}portal-geojson-{portal_id}.json",
                "equipment": f"{base}portal-equipment-{portal_id}.json",
            },
        }

    # ── response plumbing ────────────────────────────────────────────────────

    def _notes(
        self,
        snapshot: dict[str, Any],
        meta: dict[str, Any],
        extra: tuple[str, ...] = (),
    ) -> list[str]:
        notes = [
            _GENERATION_AGE_NOTE,
            _WINDOW_NOTE.format(
                minutes=snapshot.get("generation_interval_minutes", DEFAULT_INTERVAL_MINUTES)
            ),
            _INFORMATIONAL_NOTE,
        ]
        if meta.get("stale"):
            notes.append(
                "Served from an earlier cached snapshot because the live refresh failed "
                "(see cache_error and cache_age_seconds)."
            )
        notes.extend(extra)
        return notes

    def _envelope(
        self,
        snapshot: dict[str, Any],
        meta: dict[str, Any],
        *,
        extra_notes: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "source": SOURCE,
            "city": snapshot["city"],
            "portal": dict(snapshot["portal"]),
            "portal_url": PORTAL_URL,
            "fetched_at": meta["fetched_at"],
            "cached": meta["cached"],
            "stale": meta["stale"],
            "cache_age_seconds": meta["cache_age_seconds"],
            "cache_ttl_seconds": self._cache_ttl(),
            "disclaimer_url": snapshot.get("disclaimer_url"),
            "notes": self._notes(snapshot, meta, extra_notes),
        }
        if meta.get("error"):
            out["cache_error"] = meta["error"]
        return out

    # ── public operations ────────────────────────────────────────────────────

    def status(self, *, refresh: bool = False) -> dict[str, Any]:
        """Current plow positions and the portal's generation time."""
        snapshot, meta = self._load_snapshot(refresh=refresh)
        now = self._clock()
        plows = [dict(plow) for plow in snapshot["plows"]]
        extra: list[str] = []
        if not snapshot.get("equipment_enabled", True):
            extra.append(
                "The portal config marks vehicle positions as disabled "
                "(is_equipment_location_active is false); the positions feed can stay empty."
            )
        if not plows:
            extra.append(
                "No plow positions are being reported right now: the tracker may be idle "
                "between storms, or the positions feed may be empty or delayed."
            )
        generated = snapshot["generation"].get("plows")
        out = self._envelope(snapshot, meta, extra_notes=tuple(extra))
        out.update(
            {
                "generation_time": generated,
                "generation_age_seconds": age_seconds(now, generated),
                "generation_interval_minutes": snapshot["generation_interval_minutes"],
                "positions_enabled": snapshot["equipment_enabled"],
                "active": bool(plows),
                "plow_count": len(plows),
                "plows": plows,
                "ignored_features": snapshot["ignored"]["plows"],
            }
        )
        return out

    def roads(
        self,
        *,
        street: str | None = None,
        status: str | None = None,
        layer: str | None = None,
        limit: int = DEFAULT_LIMIT,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """Street-level service records, optionally filtered by name, status or layer."""
        limit = _validate_limit(limit)
        street_q = _filter_text(street, "street")
        status_q = _filter_text(status, "status")
        layer_q = _filter_text(layer, "layer")

        snapshot, meta = self._load_snapshot(refresh=refresh)
        now = self._clock()
        query_key = match_key(street_q) if street_q else None

        matched: list[tuple[int, dict[str, Any]]] = []
        for row in snapshot["roads"]["streets"]:
            score = 0
            if query_key is not None:
                score = _street_score(row["street_key"], query_key)
                if score is None:
                    continue
            if status_q is not None and not any(
                _state_matches(service, status_q) for service in row["services"]
            ):
                continue
            if layer_q is not None and not any(
                _layer_matches(service, layer_q) for service in row["services"]
            ):
                continue
            matched.append((score, row))

        if query_key is not None:
            matched.sort(key=lambda item: (item[0], item[1]["street_key"]))
        else:
            matched.sort(key=lambda item: item[1]["street_key"])

        limited = matched[:limit]
        rows = [
            {
                "street": row["street"],
                "street_key": row["street_key"],
                "segment_count": row["segment_count"],
                "name_variants": list(row["name_variants"]),
                "services": [dict(service) for service in row["services"]],
            }
            for _score, row in limited
        ]
        generated = snapshot["generation"].get("roads")
        out = self._envelope(snapshot, meta)
        out.update(
            {
                "generation_time": generated,
                "generation_age_seconds": age_seconds(now, generated),
                "street_query": street_q,
                "status_query": status_q,
                "layer_query": layer_q,
                "limit": limit,
                "total_streets": snapshot["roads"]["street_count"],
                "matched_streets": len(matched),
                "count": len(rows),
                "truncated": len(matched) > len(rows),
                "ignored_features": snapshot["ignored"]["roads"],
                "streets": rows,
            }
        )
        return out

    def summary(self, *, refresh: bool = False) -> dict[str, Any]:
        """Portal overview: plow count, layer/operation breakdowns and status totals."""
        snapshot, meta = self._load_snapshot(refresh=refresh)
        now = self._clock()
        roads = snapshot["roads"]
        plows = snapshot["plows"]
        roads_generated = snapshot["generation"].get("roads")
        plows_generated = snapshot["generation"].get("plows")
        out = self._envelope(snapshot, meta)
        out.update(
            {
                "generation_time": roads_generated,
                "generation_age_seconds": age_seconds(now, roads_generated),
                "plows_generation_time": plows_generated,
                "plows_generation_age_seconds": age_seconds(now, plows_generated),
                "generation_interval_minutes": snapshot["generation_interval_minutes"],
                "plows": {
                    "active": bool(plows),
                    "count": len(plows),
                    "positions_enabled": snapshot["equipment_enabled"],
                },
                "streets": {
                    "total": roads["street_count"],
                    "segments": roads["segments"],
                    "by_layer": [dict(row) for row in roads["layers"]],
                },
                "services": {
                    "total": roads["service_entries"],
                    "by_state_category": dict(roads["by_state_category"]),
                    "by_level_of_service": dict(roads["by_level_of_service"]),
                    "operations": [
                        {
                            **row,
                            "by_level_of_service": dict(row["by_level_of_service"]),
                            "by_state": dict(row["by_state"]),
                            "by_state_category": dict(row["by_state_category"]),
                        }
                        for row in roads["operations"]
                    ],
                },
                "ignored_features": dict(snapshot["ignored"]),
            }
        )
        return out


# ── street / status matching ───────────────────────────────────────────────────


def _street_score(key: str, query_key: str) -> int | None:
    """Rank a street key against a query: exact, prefix, word-boundary, substring."""
    if not query_key:
        return None
    if key == query_key:
        return 0
    if key.startswith(query_key):
        return 1
    position = key.find(query_key)
    if position < 0:
        return None
    if position == 0 or key[position - 1] == " ":
        return 2
    return 3


def _state_matches(service: dict[str, Any], query: str) -> bool:
    """Match a status query against a service's derived category or state label."""
    category = query.strip().casefold().replace("-", "_").replace(" ", "_")
    if service.get("state_category") == category:
        return True
    wanted = match_key(query)
    if not wanted:
        return False
    label_key = match_key(service.get("state"))
    return bool(label_key and wanted in label_key)


def _layer_matches(service: dict[str, Any], query: str) -> bool:
    wanted = match_key(query)
    if not wanted:
        return False
    return wanted in match_key(service.get("layer"))
