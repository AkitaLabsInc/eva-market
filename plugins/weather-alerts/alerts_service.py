"""Service logic for the weather-alerts plugin.

Fetches official keyless weather-alert feeds and normalizes them into one shape:

- United States: National Weather Service ``api.weather.gov`` active alerts
  (GeoJSON ``FeatureCollection``; area, point and single-alert endpoints).
- Canada: Environment and Climate Change Canada ``api.weather.gc.ca``
  ``weather-alerts`` collection (OGC API Features GeoJSON; province, bbox and item
  endpoints).

NWS publishes its own CAP ``severity``. ECCC publishes no CAP severity, so the normalized
severity is derived from ``alert_type`` (warning=severe, watch=moderate,
advisory/statement=minor, anything else=unknown) and marked ``severity_basis: "derived"``.
Nothing is cached or stored: every call fetches live data.
"""

from __future__ import annotations

import math
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import quote, urlencode, urlsplit, unquote

from .transport import FetchError, HttpTransport

NWS_BASE = "https://api.weather.gov"
NWS_HOST = "api.weather.gov"
ECCC_BASE = "https://api.weather.gc.ca/collections/weather-alerts"
ECCC_HOST = "api.weather.gc.ca"

# ECCC's published collection extent (min_lon, min_lat, max_lon, max_lat): points outside
# it cannot be covered by a Canadian alert, so the bbox query is skipped.
ECCC_EXTENT = (-145.27, 37.3, -48.11, 87.61)

ECCC_BBOX_DEGREES = 0.25
ECCC_PAGE_SIZE = 500
ECCC_MAX_PAGES = 4

DEFAULT_LIMIT = 20
MAX_LIMIT = 100
SUMMARY_DESCRIPTION_CHARS = 400

US_AREA_CODES = frozenset(
    """
    AL AK AS AR AZ CA CO CT DE DC FL GA GU HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO
    MT NE NV NH NJ NM NY NC ND OH OK OR PA PR RI SC SD TN TX UT VT VI VA WA WV WI WY
    MP PW FM MH
    """.split()
)
NWS_MARINE_AREA_CODES = frozenset("AM AN GM LC LE LH LM LO LS PH PK PM PS PZ SL".split())
CA_AREA_CODES = frozenset("AB BC MB NB NL NS NT NU ON PE QC SK YT".split())

SEVERITY_VALUES = ("extreme", "severe", "moderate", "minor", "unknown")
SEVERITY_RANK = {"extreme": 4, "severe": 3, "moderate": 2, "minor": 1, "unknown": 0}
ECCC_TYPE_SEVERITY = {
    "warning": "severe",
    "watch": "moderate",
    "advisory": "minor",
    "statement": "minor",
}

ECCC_SEVERITY_NOTE = (
    "ECCC publishes no CAP severity; severity is derived from alert_type "
    "(warning=severe, watch=moderate, advisory/statement=minor, other=unknown) and "
    "severity_basis is 'derived'."
)

_ECCC_ID_PATTERN = re.compile(r"^[0-9]+_fea[0-9]+-[0-9]+$")


class AlertNotFound(LookupError):
    """The requested alert id does not exist in the upstream feed."""


class ServiceError(RuntimeError):
    """A weather-alert request failed and no usable data could be returned."""


# ── input validation ───────────────────────────────────────────────────────────


def resolve_area(area: str) -> tuple[str, str]:
    """Validate an area code and return ``(code, source)`` where source is nws or eccc."""
    raw = str(area or "").strip().upper()
    if not raw:
        raise ValueError(
            "area is required: a two-letter US state/territory/marine code (e.g. NY, CA, PZ) "
            "or Canadian province/territory code (e.g. ON, BC, QC)."
        )
    if raw in US_AREA_CODES or raw in NWS_MARINE_AREA_CODES:
        return raw, "nws"
    if raw in CA_AREA_CODES:
        return raw, "eccc"
    raise ValueError(
        f"Unknown area code {raw!r}. Use a two-letter US state/territory/marine code "
        "(e.g. NY, CA, PZ) or Canadian province/territory code (e.g. ON, BC, QC)."
    )


def parse_severity_filter(severity: str | None) -> frozenset[str] | None:
    """Parse a severity filter (one value or comma-separated list); None means no filter."""
    raw = str(severity or "").strip().lower()
    if not raw:
        return None
    parts = [part.strip() for part in raw.replace(";", ",").split(",") if part.strip()]
    if not parts:
        return None
    bad = [part for part in parts if part not in SEVERITY_VALUES]
    if bad:
        raise ValueError(
            f"Unknown severity {bad[0]!r}. Use one or more of: extreme, severe, moderate, "
            "minor, unknown."
        )
    return frozenset(parts)


def validate_limit(limit: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError("limit must be an integer between 1 and 100.")
    if limit < 1 or limit > MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_LIMIT}.")
    return limit


def validate_coordinates(lat: float, lon: float) -> tuple[float, float]:
    values = []
    for name, value, low, high in (("lat", lat, -90.0, 90.0), ("lon", lon, -180.0, 180.0)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{name} must be a number between {low:g} and {high:g}.")
        number = float(value)
        if not math.isfinite(number) or number < low or number > high:
            raise ValueError(f"{name} must be between {low:g} and {high:g}.")
        values.append(number)
    return values[0], values[1]


def parse_alert_reference(value: str) -> tuple[str, str]:
    """Turn an alert id, detail URL or prefixed reference into ``(source, identifier)``."""
    raw = str(value or "").strip()
    if not raw:
        raise ValueError(
            "id is required: pass an alert id returned by alerts_active or alerts_for_point."
        )
    lowered = raw.lower()
    if lowered.startswith("nws:"):
        ident = raw[4:].strip()
        if not ident:
            raise ValueError("The 'nws:' prefix needs an alert identifier after it.")
        return "nws", ident
    if lowered.startswith("eccc:"):
        ident = raw[5:].strip()
        if not ident:
            raise ValueError("The 'eccc:' prefix needs an alert identifier after it.")
        return "eccc", ident
    if lowered.startswith("http://") or lowered.startswith("https://"):
        try:
            parts = urlsplit(raw)
        except ValueError as exc:
            raise ValueError("Invalid alert URL.") from exc
        host = (parts.hostname or "").lower()
        path = parts.path
        if host == NWS_HOST and path.startswith("/alerts/"):
            ident = unquote(path[len("/alerts/") :]).strip("/")
            if ident:
                return "nws", ident
            raise ValueError("That NWS alert URL has no alert identifier.")
        if host == ECCC_HOST and "/collections/weather-alerts/items/" in path:
            ident = unquote(path.split("/collections/weather-alerts/items/", 1)[1]).strip("/")
            if ident:
                return "eccc", ident
            raise ValueError("That ECCC item URL has no alert identifier.")
        raise ValueError(
            "Unsupported alert URL. Use an NWS api.weather.gov alert URL, an ECCC "
            "api.weather.gc.ca weather-alerts item URL, or an id returned by the tools."
        )
    if lowered.startswith("urn:"):
        return "nws", raw
    if _ECCC_ID_PATTERN.match(raw):
        return "eccc", raw
    if ":" in raw:
        return "nws", raw
    raise ValueError(
        f"Unrecognized alert id {raw!r}. Use an id returned by alerts_active or "
        "alerts_for_point (NWS ids look like 'urn:oid:...', ECCC ids like "
        "'2217..._fea1-1217'), or prefix with 'nws:' or 'eccc:'."
    )


# ── small helpers ──────────────────────────────────────────────────────────────


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def _lower(value: Any) -> str | None:
    text = _text(value)
    return text.lower() if text else None


def _format_coord(value: float) -> str:
    text = f"{float(value):.6f}".rstrip("0").rstrip(".")
    return "0" if text in {"-0", ""} else text


def _epoch(value: Any) -> float | None:
    text = _text(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _utc_iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _nws_code(event_code: Any) -> str | None:
    if not isinstance(event_code, dict):
        return None
    for key in ("NationalWeatherService", "SAME"):
        values = event_code.get(key)
        if isinstance(values, list):
            for item in values:
                text = _text(item)
                if text:
                    return text
    return None


def _is_ended(status: str | None) -> bool:
    return status in {"ended", "terminé"}


def _summary(record: dict[str, Any]) -> dict[str, Any]:
    """Project a full record to a list summary: no instruction/risk_colour, clipped text."""
    summary = {
        key: value
        for key, value in record.items()
        if key not in {"instruction", "risk_colour"}
    }
    description = record.get("description")
    if isinstance(description, str) and len(description) > SUMMARY_DESCRIPTION_CHARS:
        summary["description"] = (
            description[:SUMMARY_DESCRIPTION_CHARS].rstrip() + "..."
        )
        summary["description_truncated"] = True
    else:
        summary["description_truncated"] = False
    return summary


def _sort_key(record: dict[str, Any]) -> tuple[int, float, str]:
    rank = SEVERITY_RANK.get(record.get("severity") or "", 0)
    stamp = _epoch(record.get("sent"))
    if stamp is None:
        stamp = _epoch(record.get("effective"))
    return (-rank, -(stamp if stamp is not None else float("-inf")), record.get("id") or "")


# ── GeoJSON helpers ────────────────────────────────────────────────────────────


def _collection_features(payload: Any, provider: str) -> list[dict[str, Any]]:
    if (
        not isinstance(payload, dict)
        or payload.get("type") != "FeatureCollection"
        or not isinstance(payload.get("features"), list)
    ):
        raise FetchError(
            f"{provider}: response was not a GeoJSON FeatureCollection",
            provider=provider,
            kind="parse",
        )
    features = payload["features"]
    if any(not isinstance(feature, dict) for feature in features):
        raise FetchError(
            f"{provider}: GeoJSON features were not objects", provider=provider, kind="parse"
        )
    return features


def _single_feature(payload: Any, provider: str) -> dict[str, Any]:
    if (
        not isinstance(payload, dict)
        or payload.get("type") != "Feature"
        or not isinstance(payload.get("properties"), dict)
    ):
        raise FetchError(
            f"{provider}: response was not a GeoJSON Feature", provider=provider, kind="parse"
        )
    return payload


def _point_in_ring(ring: Any, x: float, y: float) -> bool:
    if not isinstance(ring, list) or len(ring) < 3:
        return False
    inside = False
    try:
        j = len(ring) - 1
        for i in range(len(ring)):
            xi, yi = float(ring[i][0]), float(ring[i][1])
            xj, yj = float(ring[j][0]), float(ring[j][1])
            if ((yi > y) != (yj > y)) and (
                x < (xj - xi) * (y - yi) / (yj - yi) + xi
            ):
                inside = not inside
            j = i
    except (TypeError, ValueError, IndexError):
        return False
    return inside


def _point_in_polygon(rings: Any, x: float, y: float) -> bool:
    if not isinstance(rings, list) or not rings:
        return False
    if not _point_in_ring(rings[0], x, y):
        return False
    for hole in rings[1:]:
        if _point_in_ring(hole, x, y):
            return False
    return True


def point_in_feature(feature: Any, lat: float, lon: float) -> bool:
    """True when the GeoJSON Polygon/MultiPolygon geometry covers ``(lat, lon)``."""
    if not isinstance(feature, dict):
        return False
    geometry = feature.get("geometry")
    if not isinstance(geometry, dict):
        return False
    gtype = geometry.get("type")
    coords = geometry.get("coordinates")
    if gtype == "Polygon":
        return _point_in_polygon(coords, lon, lat)
    if gtype == "MultiPolygon" and isinstance(coords, list):
        return any(_point_in_polygon(polygon, lon, lat) for polygon in coords)
    return False


# ── normalization ──────────────────────────────────────────────────────────────


def normalize_nws(feature: dict[str, Any]) -> dict[str, Any]:
    """Normalize one NWS alert Feature into the plugin's alert record shape."""
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    alert_id = _text(props.get("id")) or _text(feature.get("id")) or ""
    detail_url = _text(feature.get("id"))
    if not detail_url and alert_id:
        detail_url = f"{NWS_BASE}/alerts/{quote(alert_id, safe=':')}"
    severity = _lower(props.get("severity"))
    if severity not in SEVERITY_RANK:
        severity = "unknown"
    event = _text(props.get("event"))
    return {
        "id": alert_id,
        "source": "nws",
        "event": event,
        "headline": _text(props.get("headline")) or event,
        "severity": severity,
        "severity_basis": "feed",
        "urgency": _lower(props.get("urgency")),
        "certainty": _lower(props.get("certainty")),
        "status": _lower(props.get("status")),
        "alert_type": None,
        "alert_code": _nws_code(props.get("eventCode")),
        "area": _text(props.get("areaDesc")),
        "province": None,
        "sent": _text(props.get("sent")),
        "effective": _text(props.get("effective")),
        "onset": _text(props.get("onset")),
        "expires": _text(props.get("expires")),
        "ends": _text(props.get("ends")),
        "description": _text(props.get("description")),
        "description_truncated": False,
        "detail_url": detail_url,
        "instruction": _text(props.get("instruction")),
        "risk_colour": None,
    }


def normalize_eccc(feature: dict[str, Any]) -> dict[str, Any]:
    """Normalize one ECCC weather-alert Feature into the plugin's alert record shape."""
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    alert_id = _text(feature.get("id")) or _text(props.get("feature_id")) or ""
    alert_type = _lower(props.get("alert_type"))
    alert_name = _text(props.get("alert_name_en"))
    feature_name = _text(props.get("feature_name_en"))
    if alert_name and feature_name:
        headline = f"{alert_name}: {feature_name}"
    else:
        headline = alert_name or feature_name
    severity = ECCC_TYPE_SEVERITY.get(alert_type or "", "unknown")
    status = _lower(props.get("status_en")) or _lower(props.get("status_fr"))
    detail_url = f"{ECCC_BASE}/items/{quote(alert_id, safe='')}" if alert_id else None
    return {
        "id": alert_id,
        "source": "eccc",
        "event": alert_name,
        "headline": headline,
        "severity": severity,
        "severity_basis": "derived",
        "urgency": None,
        "certainty": None,
        "status": status,
        "alert_type": alert_type,
        "alert_code": _text(props.get("alert_code")),
        "area": feature_name,
        "province": _text(props.get("province")),
        "sent": _text(props.get("publication_datetime")),
        "effective": _text(props.get("validity_datetime")),
        "onset": None,
        "expires": _text(props.get("expiration_datetime")),
        "ends": _text(props.get("event_end_datetime")),
        "description": _text(props.get("alert_text_en")),
        "description_truncated": False,
        "detail_url": detail_url,
        "instruction": None,
        "risk_colour": _lower(props.get("risk_colour_en")),
    }


# ── service ────────────────────────────────────────────────────────────────────


class WeatherAlertsService:
    def __init__(
        self,
        services: Any,
        *,
        transport: Any = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._services = services
        redact = None
        redaction = getattr(services, "redaction", None)
        if redaction is not None:
            try:
                redact = redaction.redact
            except Exception:
                redact = None
        self._transport = transport or HttpTransport(services, redact=redact)
        self._clock = clock or time.time

    # -- public API -----------------------------------------------------------

    def active(
        self,
        area: str,
        severity: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        """Active alerts for one US or Canadian area code."""
        code, source = resolve_area(area)
        severities = parse_severity_filter(severity)
        limit = validate_limit(limit)
        notes: list[str] = []

        if source == "nws":
            url = f"{NWS_BASE}/alerts/active?{urlencode({'area': code})}"
            payload = self._transport.get_json("nws", url, allowed_hosts={NWS_HOST})
            features = _collection_features(payload, "nws")
            updated = _text(payload.get("updated"))
            records = [normalize_nws(feature) for feature in features]
            kept = [record for record in records if record["status"] == "actual"]
            excluded_inactive = len(records) - len(kept)
            if excluded_inactive:
                notes.append(
                    f"{excluded_inactive} NWS alert(s) with status other than 'actual' "
                    "(for example test or draft) were excluded from this active listing; "
                    "alert_detail can still fetch one by id."
                )
        else:
            features, meta = self._eccc_items({"province": code})
            updated = meta.get("updated")
            records = [normalize_eccc(feature) for feature in features]
            kept = [record for record in records if not _is_ended(record["status"])]
            excluded_inactive = len(records) - len(kept)
            if excluded_inactive:
                notes.append(
                    f"{excluded_inactive} ended ECCC alert(s) were excluded from this active "
                    "listing; alert_detail can still fetch one by id."
                )
            notes.append(ECCC_SEVERITY_NOTE)
            if meta.get("truncated"):
                notes.append(
                    "The ECCC feed returned more items than this tool pages through; "
                    "results may be incomplete."
                )

        matched = [
            record
            for record in kept
            if severities is None or record["severity"] in severities
        ]
        matched.sort(key=_sort_key)
        alerts = [_summary(record) for record in matched[:limit]]

        return {
            "source": source,
            "area": code,
            "severity_filter": sorted(severities) if severities else None,
            "fetched_at": _utc_iso(self._clock()),
            "updated": updated,
            "total": len(matched),
            "count": len(alerts),
            "excluded_inactive": excluded_inactive,
            "alerts": alerts,
            "notes": notes,
        }

    def for_point(self, lat: float, lon: float) -> dict[str, Any]:
        """Active alerts covering one latitude/longitude from both feeds."""
        lat, lon = validate_coordinates(lat, lon)
        notes: list[str] = []
        errors: dict[str, str] = {}
        alerts: list[dict[str, Any]] = []
        sources_queried: list[str] = []
        succeeded = 0

        # ── NWS point query ────────────────────────────────────────────────
        point = f"{_format_coord(lat)},{_format_coord(lon)}"
        nws_url = f"{NWS_BASE}/alerts/active?{urlencode({'point': point}, safe=',')}"
        sources_queried.append("nws")
        try:
            payload = self._transport.get_json("nws", nws_url, allowed_hosts={NWS_HOST})
            features = _collection_features(payload, "nws")
            records = [normalize_nws(feature) for feature in features]
            kept = [record for record in records if record["status"] == "actual"]
            alerts.extend(kept)
            succeeded += 1
            if len(kept) < len(records):
                notes.append(
                    f"{len(records) - len(kept)} NWS alert(s) with status other than "
                    "'actual' were excluded."
                )
        except FetchError as exc:
            if exc.status == 400:
                # A 400 means NWS does not cover this point: a successful determination
                # that there are no NWS alerts, not a failed request.
                succeeded += 1
                notes.append(
                    "NWS returned HTTP 400 for this point; its alert feed covers the "
                    "United States (and US marine areas) only."
                )
            else:
                errors["nws"] = str(exc) or "NWS request failed"

        # ── ECCC bounding-box query + point-in-polygon refinement ──────────
        if self._within_eccc_extent(lat, lon):
            delta = ECCC_BBOX_DEGREES
            bbox = ",".join(
                _format_coord(value)
                for value in (lon - delta, lat - delta, lon + delta, lat + delta)
            )
            sources_queried.append("eccc")
            try:
                features, meta = self._eccc_items({"bbox": bbox})
                succeeded += 1
                pairs = [(normalize_eccc(feature), feature) for feature in features]
                active_pairs = [
                    (record, feature)
                    for record, feature in pairs
                    if not _is_ended(record["status"])
                ]
                excluded_ended = len(pairs) - len(active_pairs)
                if excluded_ended:
                    notes.append(
                        f"{excluded_ended} ended ECCC alert(s) were excluded from this "
                        "active listing."
                    )
                eccc_alerts = [
                    record
                    for record, feature in active_pairs
                    if point_in_feature(feature, lat, lon)
                ]
                if eccc_alerts:
                    alerts.extend(eccc_alerts)
                    notes.append(ECCC_SEVERITY_NOTE)
                if meta.get("truncated"):
                    notes.append(
                        "The ECCC feed returned more items than this tool pages through; "
                        "results may be incomplete."
                    )
            except FetchError as exc:
                errors["eccc"] = str(exc) or "ECCC request failed"

        if succeeded == 0:
            detail = "; ".join(f"{name}: {message}" for name, message in errors.items())
            detail = detail or "no source could be queried"
            raise ServiceError(f"Could not fetch weather alerts for this point ({detail}).")

        if errors:
            notes.append(
                "Some feeds failed for this request: "
                + ", ".join(sorted(errors))
                + "; alerts shown come from the feeds that answered."
            )

        alerts.sort(key=_sort_key)
        return {
            "latitude": lat,
            "longitude": lon,
            "fetched_at": _utc_iso(self._clock()),
            "sources_queried": sources_queried,
            "count": len(alerts),
            "alerts": [_summary(record) for record in alerts],
            "errors": errors,
            "notes": notes,
        }

    def detail(self, alert_id: str) -> dict[str, Any]:
        """Full details for one alert by id, URL or prefixed reference."""
        source, ident = parse_alert_reference(alert_id)
        if source == "nws":
            url = f"{NWS_BASE}/alerts/{quote(ident, safe=':')}"
            try:
                payload = self._transport.get_json("nws", url, allowed_hosts={NWS_HOST})
            except FetchError as exc:
                if exc.status == 404:
                    raise AlertNotFound(
                        f"No NWS alert found with id {ident!r}; it may have expired from "
                        "the feed."
                    ) from exc
                raise
            feature = _single_feature(payload, "nws")
            record = normalize_nws(feature)
            notes: list[str] = []
        else:
            url = f"{ECCC_BASE}/items/{quote(ident, safe='')}?f=json"
            try:
                payload = self._transport.get_json("eccc", url, allowed_hosts={ECCC_HOST})
            except FetchError as exc:
                if exc.status == 404:
                    raise AlertNotFound(
                        f"No ECCC alert found with id {ident!r}; it may have expired from "
                        "the feed."
                    ) from exc
                raise
            feature = _single_feature(payload, "eccc")
            record = normalize_eccc(feature)
            notes = [ECCC_SEVERITY_NOTE]

        record["description_truncated"] = False
        record["description"] = _text(record.get("description"))
        if record.get("source") == "eccc" and _is_ended(record.get("status")):
            notes.append(
                "This ECCC alert is marked ended in the feed; it is returned because it "
                "was requested by id."
            )
        if record.get("source") == "nws" and record.get("status") not in (None, "actual"):
            notes.append(
                f"This NWS alert has status {record['status']!r} in the feed; it is not a "
                "current actual warning."
            )
        return {
            "fetched_at": _utc_iso(self._clock()),
            "alert": record,
            "notes": notes,
        }

    # -- internals ------------------------------------------------------------

    @staticmethod
    def _within_eccc_extent(lat: float, lon: float) -> bool:
        min_lon, min_lat, max_lon, max_lat = ECCC_EXTENT
        return min_lat <= lat <= max_lat and min_lon <= lon <= max_lon

    def _eccc_items(self, query: dict[str, str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Fetch ECCC weather-alert features, paging through the OGC API items."""
        features: list[dict[str, Any]] = []
        meta: dict[str, Any] = {}
        offset = 0
        truncated = False
        for _page in range(ECCC_MAX_PAGES):
            params: dict[str, str] = {"f": "json", **query, "limit": str(ECCC_PAGE_SIZE)}
            if offset:
                params["offset"] = str(offset)
            url = f"{ECCC_BASE}/items?{urlencode(params, safe=',')}"
            payload = self._transport.get_json("eccc", url, allowed_hosts={ECCC_HOST})
            batch = _collection_features(payload, "eccc")
            features.extend(batch)
            meta = {"updated": _text(payload.get("timeStamp"))}
            matched = payload.get("numberMatched")
            matched = matched if isinstance(matched, int) and matched >= 0 else None
            if matched is not None:
                meta["matched"] = matched
            if not batch or matched is None or len(features) >= matched:
                break
            offset += len(batch)
        else:
            truncated = True
        meta["truncated"] = truncated
        return features, meta
