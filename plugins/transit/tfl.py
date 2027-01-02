"""Transport for London (TfL) Unified API client and normalisers.

Endpoints used (verified live 2027-01-02; keyless, with optional ``app_key`` query
parameter from the ``tfl_app_key`` setting):

- ``GET /Line/Mode/{modes}/Status?detail=true`` — line statuses for rail/tube/bus modes.
- ``GET /StopPoint/Search/{query}?modes=...&includeHubs=false`` — resolve a station or
  stop name to a NaPTAN/StopPoint id (``includeHubs=false`` avoids hub ids whose
  ``/Arrivals`` endpoint is empty).
- ``GET /StopPoint/{id}/Arrivals`` — live arrival predictions for one NaPTAN/StopPoint id.

TfL's ``/Line/{id}/Disruptions`` endpoint returned HTTP 404 in live testing; disruption
texts are read from the ``lineStatuses[].disruption`` objects embedded in the detailed
line-status response instead.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from typing import Any, Mapping
from urllib.parse import quote, urlencode

from . import gtfsrt
from .transport import FetchError, HttpTransport

BASE_URL = "https://api.tfl.gov.uk"
HOST = "api.tfl.gov.uk"
PROVIDER = "TfL"
ATTRIBUTION = (
    "Transport for London (TfL) Unified API (https://api.tfl.gov.uk) — data as published "
    "by TfL"
)

ALERT_MODES = ("tube", "dlr", "overground", "elizabeth-line", "tram", "bus")
DEFAULT_ALERT_MODES = ("tube", "dlr", "overground", "elizabeth-line", "tram")
SEARCH_MODES = ("tube", "dlr", "overground", "elizabeth-line", "tram", "bus")
RAIL_MODES = frozenset({"tube", "dlr", "overground", "elizabeth-line", "tram"})
MODE_ROUTE_TYPES = {
    "tube": 1,  # subway
    "dlr": 0,  # tram / light rail
    "tram": 0,
    "overground": 2,  # rail
    "elizabeth-line": 2,
    "bus": 3,
}


# ── small helpers ──────────────────────────────────────────────────────────────


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number


def _float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _parse_iso(value: Any) -> tuple[int | None, str | None]:
    text = _clean(value)
    if not text:
        return None, None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None, text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    parsed = parsed.astimezone(timezone.utc)
    return int(parsed.timestamp()), parsed.strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_text(value: Any) -> str | None:
    return _parse_iso(value)[1]


def parse_iso(value: Any) -> tuple[int | None, str | None]:
    """Parse an ISO-8601 timestamp to ``(epoch_seconds, ...Z string)``."""
    return _parse_iso(value)


def _build_url(path: str, params: Mapping[str, Any] | None, app_key: str) -> str:
    query: dict[str, Any] = {
        key: value
        for key, value in (params or {}).items()
        if value is not None and value != ""
    }
    if app_key:
        query["app_key"] = app_key
    url = f"{BASE_URL}{path}"
    return f"{url}?{urlencode(query)}" if query else url


def _get(
    transport: HttpTransport,
    app_key: str,
    path: str,
    params: Mapping[str, Any] | None = None,
) -> Any:
    return transport.get_json(
        PROVIDER,
        _build_url(path, params, app_key),
        headers={"Accept": "application/json"},
        allowed_hosts={HOST},
    )


# ── line status / alerts ───────────────────────────────────────────────────────


def validate_modes(value: Any = None) -> tuple[str, ...]:
    """Validate a comma-separated (or already-split) TfL mode list; blank = rail modes."""
    if value is None or not str(value).strip():
        return DEFAULT_ALERT_MODES
    if isinstance(value, (list, tuple, set, frozenset)):
        tokens = [str(part).strip().lower() for part in value if str(part).strip()]
    else:
        tokens = [part.strip().lower() for part in str(value).split(",") if part.strip()]
    if not tokens:
        return DEFAULT_ALERT_MODES
    unknown = [token for token in tokens if token not in ALERT_MODES]
    if unknown:
        raise ValueError(
            f"mode must be comma-separated values from: {', '.join(ALERT_MODES)}"
        )
    seen: list[str] = []
    for token in tokens:
        if token not in seen:
            seen.append(token)
    return tuple(seen)


def _validity_periods(raw: Any) -> list[dict[str, Any]]:
    periods: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return periods
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        start_epoch, start_iso = _parse_iso(item.get("fromDate"))
        end_epoch, end_iso = _parse_iso(item.get("toDate"))
        periods.append(
            {
                "start": start_iso,
                "end": end_iso,
                "start_epoch": start_epoch,
                "end_epoch": end_epoch,
            }
        )
    return periods


def _severity_level(severity: int | None) -> str:
    if severity is None:
        return "UNKNOWN_SEVERITY"
    if severity >= 10 or severity in (0, 8):
        return "INFO"
    if severity in (7, 9):
        return "WARNING"
    return "SEVERE"


def _effect(description: str | None, severity: int | None) -> str:
    text = (description or "").lower()
    if "closure" in text or "closed" in text or "suspended" in text or "no service" in text:
        return "NO_SERVICE"
    if "delays" in text:
        return "SIGNIFICANT_DELAYS"
    if "reduced" in text:
        return "REDUCED_SERVICE"
    if "special service" in text:
        return "MODIFIED_SERVICE"
    if "good service" in text:
        return "NO_EFFECT"
    if severity is not None and severity >= 10:
        return "NO_EFFECT"
    return "OTHER_EFFECT"


def _cause(category: Any) -> str | None:
    text = (_clean(category) or "").lower()
    if not text:
        return None
    if "planned" in text:
        return "MAINTENANCE"
    if "real" in text:
        return "OTHER_CAUSE"
    return "OTHER_CAUSE"


def _status_reason(status: Mapping[str, Any], disruption: Mapping[str, Any]) -> str | None:
    reason = _clean(status.get("reason"))
    if reason:
        return reason
    for key in ("description", "additionalInfo"):
        value = _clean(disruption.get(key))
        if value:
            return value
    return None


def _line_alert(
    line_id: str,
    line_name: str,
    mode: str | None,
    status: Mapping[str, Any],
    index: int,
    now: float,
) -> dict[str, Any]:
    severity = _int(status.get("statusSeverity"))
    description = _clean(status.get("statusSeverityDescription")) or "Unknown status"
    disruption = (
        status.get("disruption") if isinstance(status.get("disruption"), Mapping) else {}
    )
    category = _clean(disruption.get("categoryDescription")) or _clean(
        disruption.get("category")
    )
    reason = _status_reason(status, disruption)
    periods = _validity_periods(status.get("validityPeriods"))
    active = gtfsrt.alert_is_active(periods, now)
    status_text = f"{line_name} ({mode}): {description}" if mode else f"{line_name}: {description}"
    return {
        "entity_id": f"tfl:{line_id}:{index}",
        "header_text": status_text,
        "description_text": reason,
        "tts_header_text": None,
        "tts_description_text": None,
        "cause": _cause(category),
        "effect": _effect(description, severity),
        "severity_level": _severity_level(severity),
        "url": None,
        "active_periods": periods,
        "informed_entities": [
            {
                "agency_id": "TFL",
                "route_id": line_id,
                "route_type": MODE_ROUTE_TYPES.get((mode or "").lower()),
                "direction_id": None,
                "stop_id": None,
                "trip_id": None,
            }
        ],
        "active": active,
        "line_id": line_id,
        "line_name": line_name,
        "mode": mode,
        "status_severity": severity,
        "status": description,
        "disruption_category": category,
    }


def fetch_line_status(
    transport: HttpTransport,
    app_key: str,
    modes: Any = None,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Fetch TfL line statuses and normalise disruptions into alert records."""
    mode_list = validate_modes(modes)
    mode_path = ",".join(mode_list)
    path = f"/Line/Mode/{quote(mode_path, safe=',')}/Status"
    params = {"detail": "true"}
    endpoint = _build_url(path, params, "")
    payload = _get(transport, app_key, path, params)
    if not isinstance(payload, list):
        raise FetchError(
            "TfL: line status response was not a list", provider=PROVIDER, kind="parse"
        )
    moment = float(now) if now is not None else time.time()
    lines: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []
    for line in payload:
        if not isinstance(line, Mapping):
            continue
        line_id = _clean(line.get("id"))
        if not line_id:
            continue
        line_name = _clean(line.get("name")) or line_id
        mode = _clean(line.get("modeName"))
        statuses = line.get("lineStatuses")
        status_list = (
            [s for s in statuses if isinstance(s, Mapping)]
            if isinstance(statuses, list)
            else []
        )
        if not status_list:
            lines.append(
                {
                    "line_id": line_id,
                    "name": line_name,
                    "mode": mode,
                    "status_severity": None,
                    "status": None,
                    "statuses": [],
                    "reason": None,
                    "active": None,
                }
            )
            continue
        summaries: list[dict[str, Any]] = []
        for index, status in enumerate(status_list):
            severity = _int(status.get("statusSeverity"))
            description = (
                _clean(status.get("statusSeverityDescription")) or "Unknown status"
            )
            disruption = (
                status.get("disruption")
                if isinstance(status.get("disruption"), Mapping)
                else {}
            )
            reason = _status_reason(status, disruption)
            if severity != 10 or reason:
                alerts.append(
                    _line_alert(line_id, line_name, mode, status, index, moment)
                )
            periods = _validity_periods(status.get("validityPeriods"))
            category = _clean(disruption.get("categoryDescription")) or _clean(
                disruption.get("category")
            )
            summaries.append(
                {
                    "status_severity": severity,
                    "status": description,
                    "reason": reason,
                    "active": gtfsrt.alert_is_active(periods, moment),
                    "disruption_category": category,
                }
            )
        # Choose the first non-good status as the line's headline, else the first status.
        primary = next(
            (item for item in summaries if item.get("status_severity") != 10),
            summaries[0],
        )
        lines.append(
            {
                "line_id": line_id,
                "name": line_name,
                "mode": mode,
                "status_severity": primary.get("status_severity"),
                "status": primary.get("status"),
                "statuses": [item["status"] for item in summaries],
                "reason": primary.get("reason"),
                "active": bool(primary.get("active")),
            }
        )
    alerts.sort(key=lambda item: (str(item.get("line_name") or "").lower(), item["entity_id"]))
    return {
        "endpoint": endpoint,
        "modes": list(mode_list),
        "lines": lines,
        "alerts": alerts,
    }


# ── stops and arrivals ─────────────────────────────────────────────────────────


def looks_like_stop_id(value: Any) -> bool:
    """True for NaPTAN/StopPoint ids such as 940GZZLUKSX, 490000129D or HUBKGX."""
    text = str(value or "").strip()
    if not text:
        return False
    if re.fullmatch(r"HUB[A-Z0-9]{2,}", text, re.IGNORECASE):
        return True
    return bool(re.fullmatch(r"\d[A-Z0-9]{4,11}", text, re.IGNORECASE))


def search_stop(
    transport: HttpTransport, app_key: str, query: str
) -> dict[str, Any]:
    text = " ".join(str(query or "").split())
    if not text:
        raise ValueError("stop must not be blank")
    path = f"/StopPoint/Search/{quote(text, safe='')}"
    params = {
        "modes": ",".join(SEARCH_MODES),
        "includeHubs": "false",
        "maxResults": "5",
    }
    payload = _get(transport, app_key, path, params)
    if not isinstance(payload, Mapping):
        raise FetchError(
            "TfL: stop search response was not an object", provider=PROVIDER, kind="parse"
        )
    matches = [
        match
        for match in (payload.get("matches") or [])
        if isinstance(match, Mapping) and _clean(match.get("id"))
    ]
    if not matches:
        raise FetchError(
            f"TfL: no stop matched {text!r}", provider=PROVIDER, kind="not_found"
        )
    chosen = next(
        (
            match
            for match in matches
            if RAIL_MODES
            & {str(mode).lower() for mode in (match.get("modes") or [])}
        ),
        matches[0],
    )
    return {
        "stop_id": str(_clean(chosen.get("id"))),
        "name": _clean(chosen.get("name")),
        "lat": _float(chosen.get("lat")),
        "lon": _float(chosen.get("lon")),
        "modes": [str(mode) for mode in (chosen.get("modes") or [])],
        "resolved_from": "search",
        "query": text,
    }


def resolve_stop(
    transport: HttpTransport, app_key: str, stop: str
) -> dict[str, Any]:
    text = " ".join(str(stop or "").split())
    if not text:
        raise ValueError("stop must not be blank")
    if looks_like_stop_id(text):
        return {
            "stop_id": text,
            "name": None,
            "lat": None,
            "lon": None,
            "modes": [],
            "resolved_from": "stop_id",
            "query": text,
        }
    return search_stop(transport, app_key, text)


def fetch_arrivals(
    transport: HttpTransport, app_key: str, stop_id: str
) -> dict[str, Any]:
    text = " ".join(str(stop_id or "").split())
    if not text:
        raise ValueError("stop must not be blank")
    path = f"/StopPoint/{quote(text, safe='')}/Arrivals"
    payload = _get(transport, app_key, path)
    if not isinstance(payload, list):
        raise FetchError(
            "TfL: arrivals response was not a list", provider=PROVIDER, kind="parse"
        )
    return {
        "endpoint": _build_url(path, None, ""),
        "predictions": [item for item in payload if isinstance(item, Mapping)],
    }


def normalize_arrival(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Normalise one TfL Prediction to the plugin's departure record shape."""
    line_id = _clean(raw.get("lineId"))
    line_name = _clean(raw.get("lineName")) or line_id
    mode = _clean(raw.get("modeName"))
    expected = _clean(raw.get("expectedArrival"))
    expected_utc = _iso_text(expected)
    time_to_station = _int(raw.get("timeToStation"))
    station_name = _clean(raw.get("stationName"))
    platform_name = _clean(raw.get("platformName"))
    towards = _clean(raw.get("towards")) or _clean(raw.get("destinationName"))
    return {
        "trip_id": _clean(raw.get("id")),
        "trip_headsign": towards,
        "trip_short_name": None,
        "direction_id": None,
        "route_id": line_id,
        "route_short_name": line_name,
        "route_long_name": line_name,
        "route_type": MODE_ROUTE_TYPES.get((mode or "").lower()),
        "route_color": None,
        "agency_id": "TFL",
        "agency_name": "Transport for London",
        "stop_sequence": None,
        "stop_headsign": platform_name,
        "scheduled": None,
        "scheduled_utc": None,
        "scheduled_local": None,
        "estimated": expected or expected_utc,
        "estimated_utc": expected_utc,
        "estimated_local": None,
        "estimated_delay_seconds": None,
        "delay_seconds": None,
        "uncertainty_seconds": None,
        "arrival_scheduled_utc": None,
        "arrival_estimated_utc": expected_utc,
        "schedule_relationship": None,
        "pickup_type": None,
        "drop_off_type": None,
        "service_date": None,
        "date": expected_utc[:10] if expected_utc else None,
        "alert_count": 0,
        "alerts": [],
        "vehicle_id": _clean(raw.get("vehicleId")),
        "mode_name": mode,
        "time_to_station_seconds": time_to_station,
        "platform_name": platform_name,
        "current_location": _clean(raw.get("currentLocation")),
        "direction": _clean(raw.get("direction")),
        "destination_name": _clean(raw.get("destinationName")),
        "station_name": station_name,
        "naptan_id": _clean(raw.get("naptanId")),
    }


__all__ = [
    "ALERT_MODES",
    "ATTRIBUTION",
    "BASE_URL",
    "DEFAULT_ALERT_MODES",
    "HOST",
    "MODE_ROUTE_TYPES",
    "PROVIDER",
    "SEARCH_MODES",
    "fetch_arrivals",
    "fetch_line_status",
    "looks_like_stop_id",
    "normalize_arrival",
    "parse_iso",
    "resolve_stop",
    "search_stop",
    "validate_modes",
]
