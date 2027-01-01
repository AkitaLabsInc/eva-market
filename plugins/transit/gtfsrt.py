"""GTFS-Realtime normalisation: JSON shapes, TTC textproto dicts and binary protobuf.

Three wire encodings reach the plugin:

- **JSON** in two dialects: the camelCase protobuf-JSON shape Transitland serves from
  ``download_latest_rt/*.json`` and the snake_case shape GO/Metrolinx's OpenDataAPI
  returns. Repeated fields may be a single object or an array, and keys may be singular
  or plural, so every lookup accepts both.
- **textproto** parsed by :mod:`textproto` (TTC), whose keys are folded to snake_case.
- **binary protobuf** (STM, TransLink) decoded by the minimal GTFS-RT reader below; it
  understands only the documented FeedMessage field numbers and maps enum integers to
  their GTFS-RT names.

Everything is normalised into the same JSON-friendly dicts (vehicles, trip updates,
alerts) so the tools never care which agency or encoding produced the data.
"""

from __future__ import annotations

import struct
import time
from datetime import datetime, timezone
from typing import Any, Mapping

# ── GTFS-RT enum tables ────────────────────────────────────────────────────────

INCREMENTALITY = {0: "FULL_DATASET", 1: "DIFFERENTIAL"}
STOP_STATUS = {0: "INCOMING_AT", 1: "STOPPED_AT", 2: "IN_TRANSIT_TO"}
OCCUPANCY = {
    0: "EMPTY",
    1: "MANY_SEATS_AVAILABLE",
    2: "FEW_SEATS_AVAILABLE",
    3: "STANDING_ROOM_ONLY",
    4: "CRUSHED_STANDING_ROOM_ONLY",
    5: "FULL",
    6: "NOT_ACCEPTING_PASSENGERS",
    7: "NO_DATA_AVAILABLE",
    8: "NOT_BOARDABLE",
}
CONGESTION = {
    0: "UNKNOWN_CONGESTION_LEVEL",
    1: "RUNNING_SMOOTHLY",
    2: "STOP_AND_GO",
    3: "CONGESTION",
    4: "SEVERE_CONGESTION",
}
TRIP_SCHEDULE_RELATIONSHIP = {
    0: "SCHEDULED",
    1: "ADDED",
    2: "UNSCHEDULED",
    3: "CANCELED",
    5: "REPLACEMENT",
    6: "DUPLICATED",
    7: "DELETED",
    8: "NEW",
}
STOP_TIME_SCHEDULE_RELATIONSHIP = {
    0: "SCHEDULED",
    1: "SKIPPED",
    2: "NO_DATA",
    3: "UNSCHEDULED",
}
CAUSE = {
    1: "UNKNOWN_CAUSE",
    2: "OTHER_CAUSE",
    3: "TECHNICAL_PROBLEM",
    4: "STRIKE",
    5: "DEMONSTRATION",
    6: "ACCIDENT",
    7: "HOLIDAY",
    8: "WEATHER",
    9: "MAINTENANCE",
    10: "CONSTRUCTION",
    11: "POLICE_ACTIVITY",
    12: "MEDICAL_EMERGENCY",
    13: "SPECIAL_EVENT",
}
EFFECT = {
    1: "NO_SERVICE",
    2: "REDUCED_SERVICE",
    3: "SIGNIFICANT_DELAYS",
    4: "DETOUR",
    5: "ADDITIONAL_SERVICE",
    6: "MODIFIED_SERVICE",
    7: "OTHER_EFFECT",
    8: "UNKNOWN_EFFECT",
    9: "STOP_MOVED",
    10: "NO_EFFECT",
    11: "ACCESSIBILITY_ISSUE",
}
SEVERITY = {1: "UNKNOWN_SEVERITY", 2: "INFO", 3: "WARNING", 4: "SEVERE"}


# ── value helpers ──────────────────────────────────────────────────────────────


def iso_utc(ts: float | int | None) -> str | None:
    """Format epoch seconds as ``YYYY-MM-DDTHH:MM:SSZ`` (None for missing/zero)."""
    if ts is None or isinstance(ts, bool):
        return None
    try:
        number = float(ts)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    try:
        return datetime.fromtimestamp(number, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def _get(block: Any, *names: str, default: Any = None) -> Any:
    if not isinstance(block, Mapping):
        return default
    for name in names:
        if name in block and block[name] is not None:
            return block[name]
    return default


def _list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    text = str(value).strip()
    return text or None


def _int(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        try:
            return int(float(text))
        except (TypeError, ValueError):
            return None


def _float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _enum(value: Any, table: Mapping[int, str]) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return table.get(value, str(value))
    text = str(value).strip()
    if not text:
        return None
    if text.lstrip("-").isdigit():
        return table.get(int(text), text)
    return text


def _translation(block: Any) -> str | None:
    """Pick the English (else untagged, else first) text from a TranslatedString."""
    if block is None:
        return None
    if isinstance(block, str):
        return block.strip() or None
    if isinstance(block, list):
        items = block
    elif isinstance(block, Mapping):
        inner = _get(block, "translation", "translations")
        if inner is None and "text" in block:
            items = [block]
        else:
            items = _list(inner)
    else:
        return _text(block)
    texts: list[tuple[str | None, str]] = []
    for item in items:
        if isinstance(item, str):
            if item.strip():
                texts.append((None, item.strip()))
        elif isinstance(item, Mapping):
            text = _text(_get(item, "text"))
            if text:
                texts.append((_text(_get(item, "language", "lang")), text))
    if not texts:
        return None
    for lang, text in texts:
        if lang and lang.lower().startswith("en"):
            return text
    for lang, text in texts:
        if not lang:
            return text
    return texts[0][1]


# ── alert / vehicle / trip normalisers ─────────────────────────────────────────


def alert_is_active(periods: list[dict[str, Any]], now: float | None = None) -> bool:
    """A GTFS-RT alert is active when any period covers *now* (no periods = active)."""
    if not periods:
        return True
    moment = time.time() if now is None else float(now)
    for period in periods:
        start = period.get("start_epoch")
        end = period.get("end_epoch")
        if (start is None or start <= moment) and (end is None or end >= moment):
            return True
    return False


def normalize_alert(entity_id: Any, block: Any, now: float | None = None) -> dict[str, Any]:
    periods: list[dict[str, Any]] = []
    for raw in _list(
        _get(
            block,
            "active_period",
            "active_periods",
            "impact_period",
            "activePeriod",
            "impactPeriod",
        )
    ):
        if not isinstance(raw, Mapping):
            continue
        start = _int(_get(raw, "start"))
        end = _int(_get(raw, "end"))
        start = start if (start is not None and start > 0) else None
        end = end if (end is not None and end > 0) else None
        periods.append(
            {
                "start": iso_utc(start),
                "end": iso_utc(end),
                "start_epoch": start,
                "end_epoch": end,
            }
        )

    informed: list[dict[str, Any]] = []
    for raw in _list(_get(block, "informed_entity", "informed_entities", "informedEntity")):
        if not isinstance(raw, Mapping):
            continue
        trip = _get(raw, "trip") or {}
        informed.append(
            {
                "agency_id": _text(_get(raw, "agency_id", "agencyId")),
                "route_id": _text(_get(raw, "route_id", "routeId")),
                "route_type": _int(_get(raw, "route_type", "routeType")),
                "direction_id": _int(_get(raw, "direction_id", "directionId")),
                "stop_id": _text(_get(raw, "stop_id", "stopId")),
                "trip_id": _text(_get(trip, "trip_id", "tripId")),
            }
        )

    alert = {
        "entity_id": _text(entity_id),
        "header_text": _translation(_get(block, "header_text", "headerText")),
        "description_text": _translation(_get(block, "description_text", "descriptionText")),
        "tts_header_text": _translation(_get(block, "tts_header_text", "ttsHeaderText")),
        "tts_description_text": _translation(
            _get(block, "tts_description_text", "ttsDescriptionText")
        ),
        "cause": _enum(_get(block, "cause"), CAUSE),
        "effect": _enum(_get(block, "effect"), EFFECT),
        "severity_level": _enum(_get(block, "severity_level", "severityLevel"), SEVERITY),
        "url": _translation(_get(block, "url")),
        "active_periods": periods,
        "informed_entities": informed,
    }
    alert["active"] = alert_is_active(periods, now)
    feed_onestop = _text(_get(block, "rt_feed_onestop_id"))
    if feed_onestop:
        alert["rt_feed_onestop_id"] = feed_onestop
    return alert


def normalize_vehicle(entity_id: Any, block: Any, now: float | None = None) -> dict[str, Any]:
    trip = _get(block, "trip") or {}
    position = _get(block, "position") or {}
    vehicle = _get(block, "vehicle") or {}
    timestamp = _int(_get(block, "timestamp", "timestamp_epoch"))
    if timestamp is not None and timestamp <= 0:
        timestamp = None
    age = None
    if timestamp is not None and now is not None:
        age = max(0, int(float(now) - timestamp))
    return {
        "entity_id": _text(entity_id),
        "vehicle_id": _text(_get(vehicle, "id")),
        "label": _text(_get(vehicle, "label")),
        "route_id": _text(_get(trip, "route_id", "routeId")),
        "trip_id": _text(_get(trip, "trip_id", "tripId")),
        "direction_id": _int(_get(trip, "direction_id", "directionId")),
        "start_date": _text(_get(trip, "start_date", "startDate")),
        "start_time": _text(_get(trip, "start_time", "startTime")),
        "schedule_relationship": _enum(
            _get(trip, "schedule_relationship", "scheduleRelationship"),
            TRIP_SCHEDULE_RELATIONSHIP,
        ),
        "latitude": _float(_get(position, "latitude")),
        "longitude": _float(_get(position, "longitude")),
        "bearing": _float(_get(position, "bearing")),
        "speed": _float(_get(position, "speed")),
        "odometer": _float(_get(position, "odometer")),
        "current_stop_sequence": _int(
            _get(block, "current_stop_sequence", "currentStopSequence")
        ),
        "current_status": _enum(
            _get(block, "current_status", "currentStatus"), STOP_STATUS
        ),
        "stop_id": _text(_get(block, "stop_id", "stopId")),
        "occupancy_status": _enum(
            _get(block, "occupancy_status", "occupancyStatus"), OCCUPANCY
        ),
        "congestion_level": _enum(
            _get(block, "congestion_level", "congestionLevel"), CONGESTION
        ),
        "timestamp": iso_utc(timestamp),
        "timestamp_epoch": timestamp,
        "age_seconds": age,
    }


def _event_fields(event: Any, prefix: str) -> dict[str, Any]:
    if not isinstance(event, Mapping):
        return {
            f"{prefix}_time": None,
            f"{prefix}_delay": None,
            f"{prefix}_uncertainty": None,
        }
    when = _int(_get(event, "time"))
    if when is not None and when <= 0:
        when = None
    return {
        f"{prefix}_time": iso_utc(when),
        f"{prefix}_delay": _int(_get(event, "delay")),
        f"{prefix}_uncertainty": _int(_get(event, "uncertainty")),
    }


def normalize_trip_update(entity_id: Any, block: Any, now: float | None = None) -> dict[str, Any]:
    trip = _get(block, "trip") or {}
    vehicle = _get(block, "vehicle") or {}
    timestamp = _int(_get(block, "timestamp"))
    if timestamp is not None and timestamp <= 0:
        timestamp = None
    updates: list[dict[str, Any]] = []
    for raw in _list(_get(block, "stop_time_update", "stop_time_updates")):
        if not isinstance(raw, Mapping):
            continue
        item: dict[str, Any] = {
            "stop_sequence": _int(_get(raw, "stop_sequence", "stopSequence")),
            "stop_id": _text(_get(raw, "stop_id", "stopId")),
        }
        item.update(_event_fields(_get(raw, "arrival"), "arrival"))
        item.update(_event_fields(_get(raw, "departure"), "departure"))
        item["schedule_relationship"] = _enum(
            _get(raw, "schedule_relationship", "scheduleRelationship"),
            STOP_TIME_SCHEDULE_RELATIONSHIP,
        )
        updates.append(item)
    return {
        "entity_id": _text(entity_id),
        "trip_id": _text(_get(trip, "trip_id", "tripId")),
        "route_id": _text(_get(trip, "route_id", "routeId")),
        "direction_id": _int(_get(trip, "direction_id", "directionId")),
        "start_date": _text(_get(trip, "start_date", "startDate")),
        "start_time": _text(_get(trip, "start_time", "startTime")),
        "schedule_relationship": _enum(
            _get(trip, "schedule_relationship", "scheduleRelationship"),
            TRIP_SCHEDULE_RELATIONSHIP,
        ),
        "vehicle_id": _text(_get(vehicle, "id")),
        "vehicle_label": _text(_get(vehicle, "label")),
        "timestamp": iso_utc(timestamp),
        "timestamp_epoch": timestamp,
        "delay": _int(_get(block, "delay")),
        "stop_time_updates": updates,
    }


def normalize_header(block: Any) -> dict[str, Any]:
    header = block if isinstance(block, Mapping) else {}
    timestamp = _int(_get(header, "timestamp"))
    if timestamp is not None and timestamp <= 0:
        timestamp = None
    return {
        "gtfs_realtime_version": _text(
            _get(header, "gtfs_realtime_version", "gtfsRealtimeVersion")
        ),
        "incrementality": _enum(_get(header, "incrementality"), INCREMENTALITY),
        "timestamp": iso_utc(timestamp),
        "timestamp_epoch": timestamp,
        "feed_version": _text(_get(header, "feed_version", "feedVersion")),
    }


def normalize_feed(payload: Any, now: float | None = None) -> dict[str, Any]:
    """Normalise any GTFS-RT feed shape into ``{header, vehicles, trip_updates, alerts}``."""
    if not isinstance(payload, Mapping):
        raise ValueError("feed payload is not an object")
    header = normalize_header(_get(payload, "header"))
    vehicles: list[dict[str, Any]] = []
    trip_updates: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []
    for entity in _list(_get(payload, "entity", "entities")):
        if not isinstance(entity, Mapping):
            continue
        entity_id = _get(entity, "id")
        vehicle = _get(entity, "vehicle")
        if isinstance(vehicle, Mapping):
            vehicles.append(normalize_vehicle(entity_id, vehicle, now))
        trip_update = _get(entity, "trip_update", "tripUpdate")
        if isinstance(trip_update, Mapping):
            trip_updates.append(normalize_trip_update(entity_id, trip_update, now))
        alert = _get(entity, "alert")
        if isinstance(alert, Mapping):
            alerts.append(normalize_alert(entity_id, alert, now))
    return {
        "header": header,
        "vehicles": vehicles,
        "trip_updates": trip_updates,
        "alerts": alerts,
    }


# ── minimal GTFS-RT protobuf decoder ───────────────────────────────────────────


class ProtobufError(ValueError):
    """The bytes were not a decodable GTFS-Realtime FeedMessage."""


def _read_varint(data: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if pos >= len(data):
            raise ProtobufError("truncated varint")
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
        if shift > 70:
            raise ProtobufError("varint too long")


def _fields(data: bytes):
    """Yield ``(field_number, wire_type, value)`` for every field in *data*."""
    pos = 0
    size = len(data)
    while pos < size:
        key, pos = _read_varint(data, pos)
        number = key >> 3
        wire = key & 0x07
        if number == 0:
            raise ProtobufError("invalid field number 0")
        if wire == 0:
            value, pos = _read_varint(data, pos)
        elif wire == 1:
            if pos + 8 > size:
                raise ProtobufError("truncated 64-bit field")
            value = data[pos : pos + 8]
            pos += 8
        elif wire == 2:
            length, pos = _read_varint(data, pos)
            if pos + length > size:
                raise ProtobufError("truncated length-delimited field")
            value = data[pos : pos + length]
            pos += length
        elif wire == 5:
            if pos + 4 > size:
                raise ProtobufError("truncated 32-bit field")
            value = data[pos : pos + 4]
            pos += 4
        else:
            raise ProtobufError(f"unsupported wire type {wire}")
        yield number, wire, value


def _utf8(value: bytes) -> str:
    return value.decode("utf-8", "replace")


def _signed32(value: int) -> int:
    """int32 fields are sign-extended negatives on the wire (two's complement)."""
    value &= 0xFFFFFFFFFFFFFFFF
    if value & 0x8000000000000000:
        value -= 1 << 64
    return value


def _float32(value: bytes) -> float:
    return float(struct.unpack("<f", value)[0])


def _decode_header(data: bytes) -> dict[str, Any]:
    header: dict[str, Any] = {}
    for number, wire, value in _fields(data):
        if number == 1 and wire == 2:
            header["gtfs_realtime_version"] = _utf8(value)
        elif number == 2 and wire == 0:
            header["incrementality"] = INCREMENTALITY.get(value, str(value))
        elif number == 3 and wire == 0:
            header["timestamp"] = value
        elif number == 4 and wire == 2:
            header["feed_version"] = _utf8(value)
    return header


def _decode_translated_string(data: bytes) -> dict[str, Any]:
    translations: list[dict[str, Any]] = []
    for number, wire, value in _fields(data):
        if number == 1 and wire == 2:
            text: dict[str, Any] = {}
            for inner_num, inner_wire, inner_val in _fields(value):
                if inner_num == 1 and inner_wire == 2:
                    text["text"] = _utf8(inner_val)
                elif inner_num == 2 and inner_wire == 2:
                    text["language"] = _utf8(inner_val)
            translations.append(text)
    return {"translation": translations}


def _decode_time_range(data: bytes) -> dict[str, Any]:
    period: dict[str, Any] = {}
    for number, wire, value in _fields(data):
        if number == 1 and wire == 0:
            period["start"] = value
        elif number == 2 and wire == 0:
            period["end"] = value
    return period


def _decode_trip_descriptor(data: bytes) -> dict[str, Any]:
    trip: dict[str, Any] = {}
    for number, wire, value in _fields(data):
        if number == 1 and wire == 2:
            trip["trip_id"] = _utf8(value)
        elif number == 2 and wire == 2:
            trip["start_time"] = _utf8(value)
        elif number == 3 and wire == 2:
            trip["start_date"] = _utf8(value)
        elif number == 4 and wire == 0:
            trip["schedule_relationship"] = TRIP_SCHEDULE_RELATIONSHIP.get(value, str(value))
        elif number == 5 and wire == 2:
            trip["route_id"] = _utf8(value)
        elif number == 6 and wire == 0:
            trip["direction_id"] = value
    return trip


def _decode_selector(data: bytes) -> dict[str, Any]:
    selector: dict[str, Any] = {}
    for number, wire, value in _fields(data):
        if number == 1 and wire == 2:
            selector["agency_id"] = _utf8(value)
        elif number == 2 and wire == 2:
            selector["route_id"] = _utf8(value)
        elif number == 3 and wire == 0:
            selector["route_type"] = _signed32(value)
        elif number == 4 and wire == 2:
            selector["trip"] = _decode_trip_descriptor(value)
        elif number == 5 and wire == 2:
            selector["stop_id"] = _utf8(value)
        elif number == 6 and wire == 0:
            selector["direction_id"] = value
    return selector


def _decode_alert(data: bytes) -> dict[str, Any]:
    alert: dict[str, Any] = {}
    periods: list[dict[str, Any]] = []
    impact: list[dict[str, Any]] = []
    entities: list[dict[str, Any]] = []
    for number, wire, value in _fields(data):
        if number == 1 and wire == 2:
            periods.append(_decode_time_range(value))
        elif number == 2 and wire == 2:
            alert.setdefault("communication_period", []).append(_decode_time_range(value))
        elif number == 3 and wire == 2:
            impact.append(_decode_time_range(value))
        elif number == 5 and wire == 2:
            entities.append(_decode_selector(value))
        elif number == 6 and wire == 0:
            alert["cause"] = CAUSE.get(value, str(value))
        elif number == 7 and wire == 0:
            alert["effect"] = EFFECT.get(value, str(value))
        elif number == 8 and wire == 2:
            alert["url"] = _decode_translated_string(value)
        elif number == 10 and wire == 2:
            alert["header_text"] = _decode_translated_string(value)
        elif number == 11 and wire == 2:
            alert["description_text"] = _decode_translated_string(value)
        elif number == 12 and wire == 2:
            alert["tts_header_text"] = _decode_translated_string(value)
        elif number == 13 and wire == 2:
            alert["tts_description_text"] = _decode_translated_string(value)
        elif number == 14 and wire == 0:
            alert["severity_level"] = SEVERITY.get(value, str(value))
    if periods:
        alert["active_period"] = periods
    if impact:
        alert["impact_period"] = impact
    if entities:
        alert["informed_entity"] = entities
    return alert


def _decode_stop_time_event(data: bytes) -> dict[str, Any]:
    event: dict[str, Any] = {}
    for number, wire, value in _fields(data):
        if number == 1 and wire == 0:
            event["delay"] = _signed32(value)
        elif number == 2 and wire == 0:
            event["time"] = value
        elif number == 3 and wire == 0:
            event["uncertainty"] = _signed32(value)
    return event


def _decode_stop_time_update(data: bytes) -> dict[str, Any]:
    """Decode StopTimeUpdate: sequence=1, arrival=2, departure=3, stop_id=4, rel=5."""
    update: dict[str, Any] = {}
    for number, wire, value in _fields(data):
        if number == 1 and wire == 0:
            update["stop_sequence"] = value
        elif number == 2 and wire == 2:
            update["arrival"] = _decode_stop_time_event(value)
        elif number == 3 and wire == 2:
            update["departure"] = _decode_stop_time_event(value)
        elif number == 4 and wire == 2:
            update["stop_id"] = _utf8(value)
        elif number == 5 and wire == 0:
            update["schedule_relationship"] = STOP_TIME_SCHEDULE_RELATIONSHIP.get(
                value, str(value)
            )
    return update


def _decode_vehicle_descriptor(data: bytes) -> dict[str, Any]:
    vehicle: dict[str, Any] = {}
    for number, wire, value in _fields(data):
        if number == 1 and wire == 2:
            vehicle["id"] = _utf8(value)
        elif number == 2 and wire == 2:
            vehicle["label"] = _utf8(value)
        elif number == 3 and wire == 2:
            vehicle["license_plate"] = _utf8(value)
    return vehicle


def _decode_position(data: bytes) -> dict[str, Any]:
    position: dict[str, Any] = {}
    for number, wire, value in _fields(data):
        if number == 1 and wire == 5:
            position["latitude"] = _float32(value)
        elif number == 2 and wire == 5:
            position["longitude"] = _float32(value)
        elif number == 3 and wire == 5:
            position["bearing"] = _float32(value)
        elif number == 4 and wire == 1:
            position["odometer"] = float(struct.unpack("<d", value)[0])
        elif number == 5 and wire == 5:
            position["speed"] = _float32(value)
    return position


def _decode_vehicle_position(data: bytes) -> dict[str, Any]:
    vehicle: dict[str, Any] = {}
    for number, wire, value in _fields(data):
        if number == 1 and wire == 2:
            vehicle["trip"] = _decode_trip_descriptor(value)
        elif number == 2 and wire == 2:
            vehicle["position"] = _decode_position(value)
        elif number == 3 and wire == 0:
            vehicle["current_stop_sequence"] = value
        elif number == 4 and wire == 0:
            vehicle["current_status"] = STOP_STATUS.get(value, str(value))
        elif number == 5 and wire == 0:
            vehicle["timestamp"] = value
        elif number == 6 and wire == 0:
            vehicle["congestion_level"] = CONGESTION.get(value, str(value))
        elif number == 7 and wire == 2:
            vehicle["stop_id"] = _utf8(value)
        elif number == 8 and wire == 2:
            vehicle["vehicle"] = _decode_vehicle_descriptor(value)
        elif number == 9 and wire == 0:
            vehicle["occupancy_status"] = OCCUPANCY.get(value, str(value))
    return vehicle


def _decode_trip_update(data: bytes) -> dict[str, Any]:
    update: dict[str, Any] = {}
    stop_updates: list[dict[str, Any]] = []
    for number, wire, value in _fields(data):
        if number == 1 and wire == 2:
            update["trip"] = _decode_trip_descriptor(value)
        elif number == 2 and wire == 2:
            stop_updates.append(_decode_stop_time_update(value))
        elif number == 3 and wire == 2:
            update["vehicle"] = _decode_vehicle_descriptor(value)
        elif number == 4 and wire == 0:
            update["timestamp"] = value
        elif number == 5 and wire == 0:
            update["delay"] = _signed32(value)
    if stop_updates:
        update["stop_time_update"] = stop_updates
    return update


def _decode_entity(data: bytes) -> dict[str, Any]:
    entity: dict[str, Any] = {}
    for number, wire, value in _fields(data):
        if number == 1 and wire == 2:
            entity["id"] = _utf8(value)
        elif number == 2 and wire == 0:
            entity["is_deleted"] = bool(value)
        elif number == 3 and wire == 2:
            entity["trip_update"] = _decode_trip_update(value)
        elif number == 4 and wire == 2:
            entity["vehicle"] = _decode_vehicle_position(value)
        elif number == 5 and wire == 2:
            entity["alert"] = _decode_alert(value)
    return entity


def decode_feed_message(data: bytes) -> dict[str, Any]:
    """Decode a binary GTFS-RT ``FeedMessage`` into the normaliser's dict shape."""
    if not data:
        raise ProtobufError("empty protobuf payload")
    header: dict[str, Any] = {}
    entities: list[dict[str, Any]] = []
    saw_header = False
    for number, wire, value in _fields(data):
        if number == 1 and wire == 2:
            header = _decode_header(value)
            saw_header = True
        elif number == 2 and wire == 2:
            entities.append(_decode_entity(value))
    if not saw_header:
        raise ProtobufError("not a GTFS-Realtime FeedMessage (no header field)")
    return {"header": header, "entity": entities}


__all__ = [
    "CAUSE",
    "CONGESTION",
    "EFFECT",
    "INCREMENTALITY",
    "OCCUPANCY",
    "ProtobufError",
    "SEVERITY",
    "STOP_STATUS",
    "TRIP_SCHEDULE_RELATIONSHIP",
    "alert_is_active",
    "decode_feed_message",
    "iso_utc",
    "normalize_alert",
    "normalize_feed",
    "normalize_header",
    "normalize_trip_update",
    "normalize_vehicle",
]
