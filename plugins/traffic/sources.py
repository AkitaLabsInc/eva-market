"""Feed constants, payload normalisation, text matching and helpers.

Ontario 511 public feeds used by this plugin:

- Keyless paged list layers (DataTables JSON)::

      POST https://511on.ca/List/GetData/<Layer>
      {"draw": 1, "start": 0, "length": 100}

  returns ``{"draw", "recordsTotal", "recordsFiltered", "data": [...]}`` with at most
  100 rows per response (the server caps the page size; keep paging by ``start``).
  Layers used here:

  * ``traffic``             active incidents and incident closures
  * ``Roadwork``            current roadwork notices (incl. future roadwork / closures)
  * ``ConstructionProjects`` longer-term construction projects
  * ``RoadConditions``      road and visibility conditions by patrol area / highway

- Keyless site alerts:

  * ``GET https://511on.ca/Alert/GetUpdatedAlerts?lang=en``  — ticker alerts plus
    ``emergencyAlertHash``
  * ``GET https://511on.ca/Alert/GetEmergencyAlert?lang=en`` — emergency popup content

- Developer API (used only when ``ONTARIO_511_API_KEY`` is set)::

      GET https://511on.ca/api/v2/get/event
      GET https://511on.ca/api/v2/get/constructionprojects
      GET https://511on.ca/api/v3/get/roadconditions
      GET https://511on.ca/api/v2/get/alerts
      ?key=<key>&format=json&lang=en

Public feed timestamps are published in Ontario local time (``America/Toronto``) with
two-digit years (``"27-1-1 2:47 PM"``); the developer API uses Unix epoch seconds. Both
are normalised to ISO 8601 UTC strings (``2027-01-01T19:47:00Z``).

Nothing in this module performs I/O.
"""

from __future__ import annotations

import html
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping

try:  # tzdata is present on NetBSD/FreeBSD/Linux/macOS; fall back to fixed EST on Windows.
    from zoneinfo import ZoneInfo

    _ONTARIO_TZ: Any = ZoneInfo("America/Toronto")
except Exception:  # pragma: no cover - platforms without a tz database
    _ONTARIO_TZ = timezone(timedelta(hours=-5))

ONTARIO_511_HOST = "511on.ca"
ONTARIO_511_BASE = "https://511on.ca"

LIST_URL_TEMPLATE = "https://511on.ca/List/GetData/{layer}"
LAYER_TRAFFIC = "traffic"
LAYER_ROADWORK = "Roadwork"
LAYER_PROJECTS = "ConstructionProjects"
LAYER_ROAD_CONDITIONS = "RoadConditions"

EVENT_API_URL = "https://511on.ca/api/v2/get/event"
PROJECTS_API_URL = "https://511on.ca/api/v2/get/constructionprojects"
ROAD_CONDITIONS_API_URL = "https://511on.ca/api/v3/get/roadconditions"
ALERTS_API_URL = "https://511on.ca/api/v2/get/alerts"

ALERTS_PUBLIC_URL = "https://511on.ca/Alert/GetUpdatedAlerts"
EMERGENCY_ALERT_URL = "https://511on.ca/Alert/GetEmergencyAlert"

# The List feed serves at most 100 rows per request whatever ``length`` asks for.
PAGE_SIZE = 100
MAX_PAGES = 50

ATTRIBUTION = "Ontario 511 (https://511on.ca) — Open Government Licence - Ontario"
ONTARIO_511_LICENSE = "Open Government Licence - Ontario"

REGIONS = ("Central", "Eastern", "Northeastern", "Northwestern", "Southwestern")

_REGION_LOOKUP = {
    "central": "Central",
    "eastern": "Eastern",
    "northeastern": "Northeastern",
    "northwestern": "Northwestern",
    "southwestern": "Southwestern",
    # The developer API sample spells two regions without the -ern suffix.
    "northwest": "Northwestern",
    "northeast": "Northeastern",
    "southwest": "Southwestern",
}

# MTO patrol-area prefixes used in RoadConditions ``area`` values.
_AREA_REGION = {
    "nwr": "Northwestern",
    "ner": "Northeastern",
    "er": "Eastern",
    "cr": "Central",
    "wr": "Southwestern",
}

# Public list ``type`` / ``layerName`` values mapped to one event category.
_PUBLIC_EVENT_KIND = {
    "incidents": "incident",
    "incident": "incident",
    "accidentsandincidents": "incident",
    "subincidentclosures": "closure",
    "constructionclosures": "closure",
    "closures": "closure",
    "closure": "closure",
}

# Developer API ``EventType`` values mapped to one event category.
_API_EVENT_KIND = {
    "accidentsandincidents": "incident",
    "incidents": "incident",
    "closures": "closure",
    "roadwork": "roadwork",
}


# ── small value coercions ──────────────────────────────────────────────────────


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _as_int(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("boolean is not an integer")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"not an integer: {value!r}") from exc


def _int_or(value: Any, default: int | None = None) -> int | None:
    try:
        return _as_int(value)
    except ValueError:
        return default


def _float_or_none(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _coord(value: Any, low: float, high: float) -> float | None:
    number = _float_or_none(value)
    if number is None or number < low or number > high:
        return None
    return number


def _plain_text(value: Any) -> str | None:
    """Collapse whitespace and strip simple HTML tags (alert/emergency content may be HTML)."""
    text = _clean(value)
    if not text:
        return None
    if re.search(r"</?[a-zA-Z!][^>]*>", text):
        text = " ".join(html.unescape(re.sub(r"</?[a-zA-Z!][^>]*>", " ", text)).split())
    return text or None


# ── timestamps ─────────────────────────────────────────────────────────────────


def epoch_to_iso(value: Any) -> str | None:
    """Unix epoch seconds (int/float/numeric string) to ``YYYY-MM-DDTHH:MM:SSZ``."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    try:
        moment = datetime.fromtimestamp(number, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_local_datetime(value: Any) -> str | None:
    """Ontario-local ``YY-M-D H:MM AM/PM`` timestamp from the public list feed to UTC ISO.

    The public feed prints times like ``27-1-1 2:47 PM`` in Ontario local time with no
    zone. They are interpreted as ``America/Toronto`` (DST-aware). Unparseable values
    return ``None``.
    """
    text = _clean(value)
    if not text:
        return None
    for fmt in ("%y-%m-%d %I:%M %p", "%y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            moment = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if fmt.endswith("Z"):
            moment = moment.replace(tzinfo=timezone.utc)
        else:
            moment = moment.replace(tzinfo=_ONTARIO_TZ).astimezone(timezone.utc)
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
    return None


# ── regions ────────────────────────────────────────────────────────────────────


def region_lookup(value: Any) -> str | None:
    """Canonical region for a region name/key, or ``None`` when unknown/blank."""
    text = _clean(value)
    if not text:
        return None
    return _REGION_LOOKUP.get(normalize_text(text))


def normalize_region(value: Any) -> str | None:
    """Canonical Ontario 511 region name, or the cleaned value when unrecognised."""
    text = _clean(value)
    if not text:
        return None
    key = normalize_text(text)
    return _REGION_LOOKUP.get(key, text)


def region_from_area(area: Any) -> str | None:
    """Derive the Ontario 511 region from a road-condition patrol area code.

    ``area`` values look like ``NWR - Kenora - 41`` or ``CR – Manchester – 62``; the
    leading code maps to the five published regions.
    """
    text = _clean(area)
    if not text:
        return None
    head = text.replace("–", "-").split("-", 1)[0].strip().lower()
    return _AREA_REGION.get(head)


# ── list payload validation ────────────────────────────────────────────────────


def parse_list_page(payload: Any) -> tuple[int | None, list[Any]]:
    """Validate one ``List/GetData/<Layer>`` page and return ``(records_total, data)``."""
    if not isinstance(payload, Mapping):
        raise ValueError("list response was not an object")
    data = payload.get("data")
    if not isinstance(data, list):
        raise ValueError("list response has no data array")
    total_raw = payload.get("recordsTotal")
    records_total: int | None = None
    if isinstance(total_raw, bool):
        records_total = None
    elif isinstance(total_raw, int) and total_raw >= 0:
        records_total = total_raw
    elif isinstance(total_raw, str) and total_raw.strip().isdigit():
        records_total = int(total_raw.strip())
    return records_total, data


def parse_api_list(payload: Any) -> list[Any]:
    if not isinstance(payload, list):
        raise ValueError("developer API response was not a list")
    return payload


# ── restrictions ───────────────────────────────────────────────────────────────

_PUBLIC_RESTRICTION_FIELDS = (
    ("width", "widthRestriction"),
    ("height", "heightRestriction"),
    ("height_under", "heightUnderRestriction"),
    ("length", "lengthRestriction"),
    ("weight", "weightRestriction"),
)


def _public_restrictions(row: Mapping[str, Any]) -> dict[str, Any] | None:
    out: dict[str, Any] = {}
    for name, field in _PUBLIC_RESTRICTION_FIELDS:
        value = _clean(row.get(field))
        if value is not None:
            out[name] = value
    return out or None


def _api_restrictions(row: Mapping[str, Any]) -> dict[str, Any] | None:
    raw = row.get("Restrictions")
    if not isinstance(raw, Mapping):
        return None
    out: dict[str, Any] = {}
    for name in ("width", "height", "length", "weight", "speed"):
        value = raw.get(name.capitalize())
        if value is None:
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            out[name] = value
        else:
            cleaned = _clean(value)
            if cleaned is not None:
                out[name] = cleaned
    return out or None


def _event_kind(public_type: Any, layer: Any, default: str = "incident") -> str:
    for value in (layer, public_type):
        key = normalize_text(value).replace(" ", "")
        if key in _PUBLIC_EVENT_KIND:
            return _PUBLIC_EVENT_KIND[key]
    text = normalize_text(public_type)
    if "closure" in text:
        return "closure"
    return default


# ── public list record normalisers ─────────────────────────────────────────────


def normalize_public_event(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalise one record from the public ``List/GetData/traffic`` layer."""
    if not isinstance(row, Mapping):
        raise ValueError("event record is not an object")
    event_id = _as_int(row.get("id"))
    if event_id <= 0:
        raise ValueError("event record has a non-positive id")
    return {
        "id": event_id,
        "kind": _event_kind(row.get("type"), row.get("layerName")),
        "type": _clean(row.get("type")),
        "layer": _clean(row.get("layerName")),
        "roadway": _clean(row.get("roadwayName")),
        "direction": _clean(row.get("direction")),
        "description": _clean(row.get("description")),
        "region": normalize_region(row.get("region")),
        "source": _clean(row.get("source")),
        "source_id": _clean(row.get("sourceId")),
        "start": parse_local_datetime(row.get("startDate")),
        "end": parse_local_datetime(row.get("endDate")),
        "last_updated": parse_local_datetime(row.get("lastUpdated")),
        "is_full_closure": bool(row.get("isFullClosure")),
        "severity": _clean(row.get("severity")),
        "event_subtype": _clean(row.get("eventSubType")),
        "lanes": _clean(row.get("laneDescription")),
        "location_description": _clean(row.get("locationDescription")),
        "detour_description": _clean(row.get("detourDescription")),
        "recurrence": _clean(row.get("recurrenceDescription")),
        "comment": _clean(row.get("comment")),
        "restrictions": _public_restrictions(row),
    }


def normalize_api_event(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalise one event from the keyed ``/api/v2/get/event`` response."""
    if not isinstance(row, Mapping):
        raise ValueError("event record is not an object")
    event_id = _as_int(row.get("ID"))
    if event_id <= 0:
        raise ValueError("event record has a non-positive id")
    raw_type = _clean(row.get("EventType"))
    kind = _API_EVENT_KIND.get(normalize_text(raw_type).replace(" ", ""))
    if kind is None:
        # Unknown EventType values are preserved (lower-cased) rather than mislabelled.
        kind = normalize_text(raw_type) or None
    return {
        "id": event_id,
        "kind": kind,
        "type": raw_type,
        "layer": None,
        "roadway": _clean(row.get("RoadwayName")),
        "direction": _clean(row.get("DirectionOfTravel")),
        "description": _clean(row.get("Description")),
        "region": None,
        "source": _clean(row.get("Organization")),
        "source_id": _clean(row.get("SourceId")),
        "start": epoch_to_iso(row.get("StartDate")),
        "end": epoch_to_iso(row.get("PlannedEndDate")),
        "last_updated": epoch_to_iso(row.get("LastUpdated")),
        "is_full_closure": bool(row.get("IsFullClosure")),
        "severity": _clean(row.get("Severity")),
        "event_subtype": _clean(row.get("EventSubType")),
        "lanes": _clean(row.get("LanesAffected")),
        "location_description": None,
        "detour_description": None,
        "recurrence": _clean(row.get("Recurrence")),
        "comment": _clean(row.get("Comment")),
        "restrictions": _api_restrictions(row),
        "reported": epoch_to_iso(row.get("Reported")),
        "latitude": _coord(row.get("Latitude"), -90.0, 90.0),
        "longitude": _coord(row.get("Longitude"), -180.0, 180.0),
    }


def normalize_public_construction(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalise one record from the ``Roadwork`` or ``ConstructionProjects`` layers."""
    if not isinstance(row, Mapping):
        raise ValueError("construction record is not an object")
    item_id = _as_int(row.get("id"))
    if item_id <= 0:
        raise ValueError("construction record has a non-positive id")
    layer = _clean(row.get("layerName"))
    raw_type = _clean(row.get("type"))
    if layer == LAYER_PROJECTS or (
        raw_type is not None and normalize_text(raw_type) == "construction"
    ):
        kind = "project"
    else:
        kind = "roadwork"
    return {
        "id": item_id,
        "kind": kind,
        "type": raw_type,
        "layer": layer,
        "roadway": _clean(row.get("roadwayName")),
        "direction": _clean(row.get("direction")),
        "description": _clean(row.get("description")),
        "region": normalize_region(row.get("region")),
        "source": _clean(row.get("source")),
        "source_id": _clean(row.get("sourceId")),
        "start": parse_local_datetime(row.get("startDate")),
        "end": parse_local_datetime(row.get("endDate")),
        "last_updated": parse_local_datetime(row.get("lastUpdated")),
        "is_full_closure": bool(row.get("isFullClosure")),
        "severity": _clean(row.get("severity")),
        "lanes": _clean(row.get("laneDescription")),
        "location_description": _clean(row.get("locationDescription")),
        "detour_description": _clean(row.get("detourDescription")),
        "recurrence": _clean(row.get("recurrenceDescription")),
        "comment": _clean(row.get("comment")),
        "restrictions": _public_restrictions(row),
        "contract_id": _clean(row.get("contractId")),
        "city": _clean(row.get("city")),
    }


def normalize_api_project(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalise one construction project from ``/api/v2/get/constructionprojects``."""
    if not isinstance(row, Mapping):
        raise ValueError("construction record is not an object")
    item_id = _as_int(row.get("ID"))
    if item_id <= 0:
        raise ValueError("construction record has a non-positive id")
    return {
        "id": item_id,
        "kind": "project",
        "type": _clean(row.get("EventType")),
        "layer": None,
        "roadway": _clean(row.get("RoadwayName")),
        "direction": _clean(row.get("DirectionOfTravel")),
        "description": _clean(row.get("Description")),
        "region": None,
        "source": _clean(row.get("Organization")),
        "source_id": _clean(row.get("SourceId")),
        "start": epoch_to_iso(row.get("StartDate")),
        "end": epoch_to_iso(row.get("PlannedEndDate")),
        "last_updated": epoch_to_iso(row.get("LastUpdated")),
        "is_full_closure": bool(row.get("IsFullClosure")),
        "severity": None,
        "lanes": _clean(row.get("LanesAffected")),
        "location_description": None,
        "detour_description": None,
        "recurrence": _clean(row.get("Recurrence")),
        "comment": _clean(row.get("Comment")),
        "restrictions": _api_restrictions(row),
        "contract_id": None,
        "city": None,
        "reported": epoch_to_iso(row.get("Reported")),
        "latitude": _coord(row.get("Latitude"), -90.0, 90.0),
        "longitude": _coord(row.get("Longitude"), -180.0, 180.0),
    }


# ── road conditions ────────────────────────────────────────────────────────────


def _conditions_list(value: Any) -> list[str]:
    if isinstance(value, str):
        cleaned = _clean(value)
        return [cleaned] if cleaned else []
    if isinstance(value, list):
        out = []
        for item in value:
            cleaned = _clean(item)
            if cleaned:
                out.append(cleaned)
        return out
    return []


def normalize_public_condition(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalise one row from the ``RoadConditions`` layer."""
    if not isinstance(row, Mapping):
        raise ValueError("road condition record is not an object")
    cond_id = _as_int(row.get("id"))
    if cond_id <= 0:
        raise ValueError("road condition record has a non-positive id")
    area = _clean(row.get("area"))
    return {
        "id": cond_id,
        "roadway": _clean(row.get("roadway")),
        "description": _clean(row.get("description")),
        "condition": _clean(row.get("primaryCondition")),
        "secondary_conditions": _conditions_list(row.get("secondaryConditions")),
        "visibility": _clean(row.get("visibility")),
        "drifting": _clean(row.get("drifting")),
        "region": region_from_area(area),
        "area": area,
        "stale": bool(row.get("stale")),
        "last_updated": parse_local_datetime(row.get("lastUpdated")),
    }


def normalize_api_condition(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalise one road condition from ``/api/v3/get/roadconditions``."""
    if not isinstance(row, Mapping):
        raise ValueError("road condition record is not an object")
    roadway = _clean(row.get("RoadwayName"))
    if not roadway:
        raise ValueError("road condition record has no roadway name")
    conditions = _conditions_list(row.get("Condition"))
    return {
        "id": None,
        "roadway": roadway,
        "description": _clean(row.get("LocationDescription")),
        "condition": conditions[0] if conditions else None,
        "secondary_conditions": conditions[1:],
        "visibility": _clean(row.get("Visibility")),
        "drifting": _clean(row.get("Drifting")),
        "region": normalize_region(row.get("Region")),
        "area": None,
        "stale": False,
        "last_updated": epoch_to_iso(row.get("LastUpdated")),
    }


# ── alerts ─────────────────────────────────────────────────────────────────────


def _alert_regions(value: Any) -> list[str]:
    out = _conditions_list(value)
    return [normalize_region(item) or item for item in out]


def _alert_message(row: Mapping[str, Any]) -> str | None:
    messages = row.get("messages")
    if isinstance(messages, Mapping):
        for key in ("messageLang1", "messageLang2", "messageLang3"):
            entry = messages.get(key)
            if isinstance(entry, Mapping):
                message = _plain_text(entry.get("message"))
                if message:
                    return message
            elif isinstance(entry, str):
                message = _plain_text(entry)
                if message:
                    return message
    for key in ("message", "Message"):
        message = _plain_text(row.get(key))
        if message:
            return message
    return None


def parse_public_alerts_payload(payload: Any) -> tuple[list[Any], int]:
    """Validate ``/Alert/GetUpdatedAlerts`` and return ``(alerts, emergencyAlertHash)``."""
    if not isinstance(payload, Mapping):
        raise ValueError("alerts response was not an object")
    alerts = payload.get("alerts")
    if alerts is None:
        alerts = []
    if not isinstance(alerts, list):
        raise ValueError("alerts response has no alerts array")
    hash_raw = payload.get("emergencyAlertHash")
    if isinstance(hash_raw, bool):
        hash_value = 0
    else:
        hash_value = _int_or(hash_raw, 0) or 0
    return alerts, int(hash_value)


def normalize_public_alert(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalise one alert from ``/Alert/GetUpdatedAlerts``.

    The site's ticker items look like ``{"id", "messages": {"messageLang1":
    {"message": "..."}}, "highImportance": bool, "regions": [...],
    "filterRegions": bool}``; ``message``/``Message`` fallbacks are accepted too.
    """
    if not isinstance(row, Mapping):
        raise ValueError("alert record is not an object")
    return {
        "id": _int_or(row.get("id")),
        "message": _alert_message(row),
        "notes": _plain_text(row.get("notes") or row.get("Notes")),
        "regions": _alert_regions(row.get("regions") or row.get("Regions")),
        "high_importance": bool(
            row.get("highImportance") if "highImportance" in row else row.get("HighImportance")
        ),
        "send_notification": bool(
            row.get("sendNotification")
            if "sendNotification" in row
            else row.get("SendNotification")
        ),
        "start": epoch_to_iso(row.get("startTime") or row.get("StartTime")),
        "end": epoch_to_iso(row.get("endTime") or row.get("EndTime")),
        "last_updated": epoch_to_iso(row.get("lastUpdated") or row.get("LastUpdated")),
        "filter_regions": bool(row.get("filterRegions")),
    }


def normalize_api_alert(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalise one alert from ``/api/v2/get/alerts``."""
    if not isinstance(row, Mapping):
        raise ValueError("alert record is not an object")
    alert_id = _as_int(row.get("Id"))
    if alert_id <= 0:
        raise ValueError("alert record has a non-positive id")
    return {
        "id": alert_id,
        "message": _plain_text(row.get("Message")),
        "notes": _plain_text(row.get("Notes")),
        "regions": _alert_regions(row.get("Regions")),
        "high_importance": bool(row.get("HighImportance")),
        "send_notification": bool(row.get("SendNotification")),
        "start": epoch_to_iso(row.get("StartTime")),
        "end": epoch_to_iso(row.get("EndTime")),
        "last_updated": epoch_to_iso(row.get("LastUpdated")),
        "filter_regions": None,
    }


def normalize_emergency_payload(payload: Any) -> dict[str, Any]:
    """Normalise ``/Alert/GetEmergencyAlert`` (``{"content": "..."}`` or ``{}``)."""
    if payload is None:
        return {"active": False, "content": None}
    if not isinstance(payload, Mapping):
        raise ValueError("emergency alert response was not an object")
    content = _plain_text(payload.get("content") or payload.get("Content"))
    return {"active": bool(content), "content": content}


# ── text matching ──────────────────────────────────────────────────────────────


def normalize_text(value: Any) -> str:
    """Lower-case, accent-fold, drop apostrophes and reduce punctuation to single spaces."""
    if value is None:
        return ""
    text = unicodedata.normalize("NFKD", str(value))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower().replace("&", " and ").replace("'", "").replace("’", "")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def tokenize(value: Any) -> list[str]:
    """Normalised tokens with highway-name aliases expanded (``Hwy 401`` → ``highway 401``)."""
    text = normalize_text(value)
    text = re.sub(r"(?<=[a-z])(?=\d)", " ", text)
    return ["highway" if token == "hwy" else token for token in text.split()]


def _token_covers(token: str, candidate: str) -> bool:
    if token == candidate:
        return True
    # A numeric fragment must match exactly ("4" never matches "401"); a word fragment of
    # three or more letters may abbreviate a longer word.
    return not token.isdigit() and len(token) >= 3 and candidate.startswith(token)


def _tokens_match(wanted: list[str], have: list[str]) -> bool:
    if not wanted:
        return True
    if not have:
        return False
    available = list(have)
    for token in wanted:
        for index, candidate in enumerate(available):
            if _token_covers(token, candidate):
                del available[index]
                break
        else:
            # Closed compound spelling: one alphabetic token of 5+ letters may match the
            # compacted target ("lakeshore" against "Lake Shore Boulevard").
            if len(wanted) == 1 and len(wanted[0]) >= 5 and wanted[0].isalpha():
                if wanted[0] in "".join(have):
                    return True
            return False
    return True


def filter_matches(filter_value: Any, target_value: Any) -> bool:
    """True when every token of *filter_value* appears in *target_value*.

    Used for ``query`` / ``condition`` style filters. An empty filter matches everything;
    an empty target matches nothing.
    """
    wanted = tokenize(filter_value)
    if not wanted:
        return True
    return _tokens_match(wanted, tokenize(target_value))


def _strip_highway_token(tokens: list[str]) -> list[str]:
    if len(tokens) > 1 and "highway" in tokens:
        trimmed = [token for token in tokens if token != "highway"]
        if trimmed:
            return trimmed
    return tokens


def filter_highway(filter_value: Any, target_value: Any) -> bool:
    """Highway filter that ignores the optional ``Highway``/``Hwy`` prefix on either side.

    ``"Highway 401"``, ``"Hwy 401"`` and ``"401"`` all match each other; ``"17"`` does
    not match ``"17A"``.
    """
    wanted = _strip_highway_token(tokenize(filter_value))
    if not wanted:
        return True
    return _tokens_match(wanted, _strip_highway_token(tokenize(target_value)))


def _match_penalty(q: str, q_compact: str, q_tokens: frozenset[str], text: str) -> int | None:
    """Penalty subtracted from a variant's base score, or ``None`` when nothing matches."""
    if not text or not q:
        return None
    if q == text:
        return 0
    t_compact = text.replace(" ", "")
    if len(q_compact) >= 5 and q_compact == t_compact:
        return 4
    if len(q) >= 4 and len(text) >= 4 and text.startswith(q):
        return 8
    if len(q) >= 4 and len(text) >= 4 and q.startswith(text):
        return 24
    t_tokens = text.split()
    t_set = frozenset(t_tokens)
    if q_tokens <= t_set:
        return 14 + 2 * (len(t_set) - len(q_tokens))
    if t_set <= q_tokens:
        return 26
    if len(q_compact) >= 5 and (q_compact in t_compact or t_compact in q_compact):
        return 30
    if len(q) >= 4 and (q in text or text in q):
        return 34
    shared = q_tokens & t_set
    if shared:
        return 42 + int(round(14 * (1 - len(shared) / max(len(q_tokens), len(t_set)))))
    return None


def _best_variant_score(query: str, variants: Iterable[tuple[str, int]]) -> int:
    q = " ".join(tokenize(query))
    if not q:
        return 0
    q_compact = q.replace(" ", "")
    q_tokens = frozenset(q.split())
    best = 0
    for text, base in variants:
        normalized = " ".join(tokenize(text))
        if not normalized:
            continue
        penalty = _match_penalty(q, q_compact, q_tokens, normalized)
        if penalty is None:
            continue
        best = max(best, base - penalty)
    return max(0, best)


def score_event_query(query: Any, event: Mapping[str, Any]) -> int:
    """How well *query* matches an incident/closure record (0 = no match, max 100)."""
    variants: list[tuple[str, int]] = [
        (event.get("description") or "", 100),
        (event.get("roadway") or "", 90),
        (event.get("location_description") or "", 82),
        (event.get("type") or "", 72),
        (event.get("source") or "", 60),
        (event.get("region") or "", 54),
        (event.get("event_subtype") or "", 48),
        (event.get("comment") or "", 42),
    ]
    return _best_variant_score(str(query or ""), variants)


def score_construction_query(query: Any, item: Mapping[str, Any]) -> int:
    """How well *query* matches a roadwork/project record (0 = no match, max 100)."""
    variants: list[tuple[str, int]] = [
        (item.get("description") or "", 100),
        (item.get("roadway") or "", 90),
        (item.get("location_description") or "", 84),
        (item.get("type") or "", 76),
        (item.get("lanes") or "", 66),
        (item.get("contract_id") or "", 60),
        (item.get("city") or "", 56),
        (item.get("source") or "", 50),
        (item.get("region") or "", 46),
    ]
    return _best_variant_score(str(query or ""), variants)


def score_condition_query(query: Any, row: Mapping[str, Any]) -> int:
    """How well *query* matches a road-condition record (0 = no match, max 100)."""
    secondary = " ".join(row.get("secondary_conditions") or ())
    variants: list[tuple[str, int]] = [
        (row.get("description") or "", 100),
        (row.get("roadway") or "", 92),
        (row.get("area") or "", 86),
        (row.get("condition") or "", 84),
        (secondary, 76),
        (row.get("visibility") or "", 60),
        (row.get("drifting") or "", 54),
        (row.get("region") or "", 48),
    ]
    return _best_variant_score(str(query or ""), variants)


def score_alert_query(query: Any, alert: Mapping[str, Any]) -> int:
    """How well *query* matches an alert record (0 = no match, max 100)."""
    regions = " ".join(alert.get("regions") or ())
    variants: list[tuple[str, int]] = [
        (alert.get("message") or "", 100),
        (alert.get("notes") or "", 90),
        (regions, 70),
    ]
    return _best_variant_score(str(query or ""), variants)
