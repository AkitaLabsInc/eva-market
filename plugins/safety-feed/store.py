"""Public-safety incident feeds from verified open city data (safety-feed plugin).

Two keyless Socrata open-data endpoints, both live-verified on 2027-01-02:

- Seattle Fire Department Real-Time Fire 911 Dispatch (dataset kzjm-xkqj):
  ``https://data.seattle.gov/resource/kzjm-xkqj.json``
- San Francisco Police Department Incident Reports: 2018 to Present (dataset wg3w-h783):
  ``https://data.sfgov.org/resource/wg3w-h783.json`` (redirects to data.sf.gov)

Only public open data is used: no scanner audio, no credentials and no personal
identification. Queries are read-only HTTPS GETs with stdlib ``urllib``, timeouts,
``urlencode`` and a descriptive User-Agent. Tool arguments never carry URLs. Sources
are fixed in this module; no other city is fetched. No API keys, files, cache,
database, telemetry or subprocesses.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

VERSION = "0.1.0"
USER_AGENT = "EvaSafetyFeed/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 4 * 1024 * 1024
VERIFIED_AT = "2027-01-02"
TIMEZONE_NAME = "America/Los_Angeles"
DEFAULT_SINCE_HOURS = 6
MAX_SINCE_HOURS = 48
DEFAULT_LIMIT = 20
MAX_LIMIT = 25
MAX_TYPE_LENGTH = 80

DEFAULTS: dict[str, Any] = {"request_timeout_seconds": 15}

DISCLAIMER = (
    "Public open-data safety feed — NOT live emergency dispatch and NOT for emergencies; "
    "call 911. Data is delayed, redacted and may be incomplete or updated later. No scanner "
    "audio, no credentials and no personal identification; do not use to identify, surveil "
    "or profile individuals. Informational only."
)

# Verified sources only. Each entry maps published Socrata columns into the normalized
# incident shape. Only datasets that returned valid JSON in a live check on VERIFIED_AT
# are listed; other cities are not fetched or guessed.
SOURCES: dict[str, dict[str, Any]] = {
    "seattle": {
        "city": "seattle",
        "label": "Seattle, WA",
        "aliases": ["sea", "seattle-wa", "seattle wa", "city of seattle"],
        "dataset_id": "kzjm-xkqj",
        "name": "Seattle Real Time Fire 911 Calls",
        "agency": "Seattle Fire Department",
        "source": "Seattle Fire Department Real-Time Fire 911 Dispatch",
        "api_endpoint": "https://data.seattle.gov/resource/kzjm-xkqj.json",
        "portal_url": (
            "https://data.seattle.gov/Public-Safety/"
            "Seattle-Real-Time-Fire-911-Calls/kzjm-xkqj"
        ),
        "description": (
            "Seattle Fire Department 911 dispatches (fire/EMS), published near real time."
        ),
        "update_cadence": (
            "Near real time; Socrata metadata says the dataset is updated every 5 minutes."
        ),
        "verified": True,
        "verified_at": VERIFIED_AT,
        "verification": (
            "GET https://data.seattle.gov/resource/kzjm-xkqj.json?$limit=2&$order=datetime DESC "
            "returned HTTP 200 JSON on 2027-01-02. Fields: address, type, datetime, latitude, "
            "longitude, report_location, incident_number. Dataset metadata: 5-minute refresh; "
            "newest dispatch was about 6 minutes old at check time. SoQL $where (datetime), "
            "$order, $limit and contains() type filter confirmed live."
        ),
        "timezone": TIMEZONE_NAME,
        "timezone_note": "Timestamps are published as local Pacific wall-clock time with no UTC offset.",
        "coverage": (
            "Seattle Fire Department fire/EMS 911 dispatches only; not Seattle police and "
            "not every 911 call."
        ),
        "redaction": (
            "Only the public published fields are returned; addresses are as published by the "
            "city. No caller names, phone numbers or narratives are present or requested."
        ),
        "lag_note": (
            "Near real time in the 2027-01-02 check: newest dispatch was about 6 minutes old "
            "against a 5-minute refresh cadence."
        ),
        "datetime_field": "datetime",
        "type_field": "type",
        "order": "datetime DESC",
        "fields": {
            "id": "incident_number",
            "type": "type",
            "address": "address",
            "datetime": "datetime",
            "lat": "latitude (fallback report_location coordinates)",
            "lon": "longitude (fallback report_location coordinates)",
            "status": None,
        },
    },
    "sf": {
        "city": "sf",
        "label": "San Francisco, CA",
        "aliases": [
            "san-francisco",
            "san francisco",
            "san-francisco-ca",
            "san francisco, ca",
            "sfgov",
            "sfpd",
        ],
        "dataset_id": "wg3w-h783",
        "name": "Police Department Incident Reports: 2018 to Present",
        "agency": "San Francisco Police Department",
        "source": "San Francisco Police Department Incident Reports",
        "api_endpoint": "https://data.sfgov.org/resource/wg3w-h783.json",
        "portal_url": (
            "https://data.sf.gov/Public-Safety/"
            "Police-Department-Incident-Reports-2018-to-Present/wg3w-h783"
        ),
        "description": (
            "SFPD incident reports filed since 2018; the city maps locations to nearby "
            "intersections to ensure anonymity."
        ),
        "update_cadence": (
            "Socrata metadata lists daily publishing (hourly data change frequency); the "
            "published data_as_of field is the freshness marker."
        ),
        "verified": True,
        "verified_at": VERIFIED_AT,
        "verification": (
            "GET https://data.sfgov.org/resource/wg3w-h783.json?$limit=2&$order=incident_datetime DESC "
            "returned HTTP 200 JSON on 2027-01-02 (HTTPS redirect to data.sf.gov). Fields include "
            "incident_number, incident_id, incident_datetime, incident_category, incident_subcategory, "
            "incident_description, resolution, intersection, latitude, longitude, data_as_of, "
            "data_loaded_at. SoQL $where, multi-column $order, $limit and contains() filter confirmed live."
        ),
        "timezone": TIMEZONE_NAME,
        "timezone_note": "Timestamps are published as local Pacific wall-clock time with no UTC offset.",
        "coverage": (
            "SFPD police incident reports (2018-present); not fire/EMS and not a live CAD feed. "
            "Several offense rows can share one incident_number; the plugin deduplicates by id."
        ),
        "redaction": (
            "The city maps incident locations to nearby intersections for anonymity; treat "
            "address as approximate, not an exact site. No suspect/victim names are present or requested."
        ),
        "lag_note": (
            "On 2027-01-02 around 08:00 PST the newest published incident was 2026-12-31T23:35 "
            "local and data_as_of read 2027-01-01T09:36:45 local — expect a lag of a day or more. "
            "An empty recent window does not mean no incidents occurred; check feed_latest_incident_at."
        ),
        "datetime_field": "incident_datetime",
        "type_field": "incident_category",
        "order": "incident_datetime DESC, row_id DESC",
        "fields": {
            "id": "incident_number (fallback incident_id, row_id)",
            "type": "incident_category",
            "address": "intersection",
            "datetime": "incident_datetime",
            "lat": "latitude (fallback point coordinates)",
            "lon": "longitude (fallback point coordinates)",
            "status": "resolution (SF published resolution, e.g. 'Cite or Arrest Adult', 'Open or Active')",
        },
    },
}
SUPPORTED_CITIES = ("seattle", "sf")

Fetcher = Callable[[str, dict[str, str]], Any]


class SafetyError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _coord_pair(lat_raw: Any, lon_raw: Any) -> tuple[float | None, float | None]:
    lat = _num(lat_raw)
    lon = _num(lon_raw)
    if lat is None or lon is None:
        return None, None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None, None
    return round(lat, 6), round(lon, 6)


def _coords_from_point(value: Any) -> tuple[float | None, float | None]:
    """Read (lat, lon) from a GeoJSON Point dict ({coordinates: [lon, lat]})."""
    if not isinstance(value, dict):
        return None, None
    coords = value.get("coordinates")
    if not isinstance(coords, (list, tuple)) or len(coords) < 2:
        return None, None
    return _coord_pair(coords[1], coords[0])


def _pacific() -> tzinfo:
    try:
        return ZoneInfo(TIMEZONE_NAME)
    except (ZoneInfoNotFoundError, ValueError):
        # No tzdata on the host: fall back to fixed PST (UTC-8). The status note still
        # names America/Los_Angeles; DST boundaries would be approximate.
        return timezone(timedelta(hours=-8))


def _pacific_local(dt: datetime) -> datetime:
    """Convert an aware datetime to naive Pacific wall-clock time."""
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(UTC).astimezone(_pacific()).replace(tzinfo=None)


def _parse_published_local(value: Any) -> datetime | None:
    """Parse a published timestamp. Naive values are treated as Pacific local time."""
    text = _clean(value)
    if not text:
        return None
    probe = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(probe)
    except ValueError:
        return None
    return _pacific_local(parsed).replace(microsecond=0)


def _cutoff_local(now_ts: float, since_hours: int) -> datetime:
    now_utc = datetime.fromtimestamp(float(now_ts), tz=UTC)
    cutoff_utc = now_utc - timedelta(hours=since_hours)
    return cutoff_utc.astimezone(_pacific()).replace(tzinfo=None, microsecond=0)


def _soql_ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def _soql_quote(text: str) -> str:
    """Single-quoted SoQL string literal; embedded single quotes are doubled."""
    return "'" + text.replace("'", "''") + "'"


def _city_key(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"[\s_]+", "-", text)
    text = re.sub(r"-+", "-", text).strip("-")
    return text


def _normalize_seattle(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    published = _clean(raw.get("datetime"))
    if not published or _parse_published_local(published) is None:
        return None
    lat, lon = _coord_pair(raw.get("latitude"), raw.get("longitude"))
    if lat is None or lon is None:
        lat, lon = _coords_from_point(raw.get("report_location"))
    source = SOURCES["seattle"]
    return {
        "city": "seattle",
        "id": _clean(raw.get("incident_number")),
        "type": _clean(raw.get("type")) or "Unknown",
        "address": _clean(raw.get("address")),
        "datetime": published,
        "lat": lat,
        "lon": lon,
        "status": None,
        "source": source["source"],
        "source_url": source["api_endpoint"],
    }


def _normalize_sf(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    published = _clean(raw.get("incident_datetime"))
    if not published or _parse_published_local(published) is None:
        return None
    lat, lon = _coord_pair(raw.get("latitude"), raw.get("longitude"))
    if lat is None or lon is None:
        lat, lon = _coords_from_point(raw.get("point"))
    source = SOURCES["sf"]
    incident_id = (
        _clean(raw.get("incident_number"))
        or _clean(raw.get("incident_id"))
        or _clean(raw.get("row_id"))
    )
    return {
        "city": "sf",
        "id": incident_id,
        "type": _clean(raw.get("incident_category")) or "Unknown",
        "address": _clean(raw.get("intersection")),
        "datetime": published,
        "lat": lat,
        "lon": lon,
        "status": _clean(raw.get("resolution")),
        "source": source["source"],
        "source_url": source["api_endpoint"],
    }


_NORMALIZERS = {"seattle": _normalize_seattle, "sf": _normalize_sf}


class SafetyStore:
    def __init__(
        self,
        services: Any,
        *,
        fetcher: Fetcher | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._clock = clock
        self._settings = self._read_settings()

    # -- settings -------------------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULTS.items():
            try:
                value = settings.get(key, default)
            except Exception:
                continue
            if value is not None:
                out[key] = value
        return out

    def _setting(self, key: str) -> Any:
        return self._settings.get(key, DEFAULTS[key])

    def _timeout(self) -> float:
        value = self._setting("request_timeout_seconds")
        try:
            if isinstance(value, bool):
                raise ValueError
            number = int(value)
        except (TypeError, ValueError):
            number = 15
        return float(max(1, min(number, 120)))

    # -- registry -------------------------------------------------------------

    def _resolve_city(self, city: Any) -> tuple[str, dict[str, Any]]:
        key = _city_key(city)
        if not key:
            raise SafetyError("city is required (seattle or sf).", reason="invalid_city")
        if key in SOURCES:
            return key, SOURCES[key]
        for slug in SUPPORTED_CITIES:
            entry = SOURCES[slug]
            for alias in entry.get("aliases") or []:
                if _city_key(alias) == key:
                    return slug, entry
        raise SafetyError(
            f"Unknown or unverified city {str(city)!r}. Supported verified feeds: "
            f"{', '.join(SUPPORTED_CITIES)} (Seattle Fire and SFPD only).",
            reason="unknown_city",
        )

    def _type_filter(self, value: Any) -> str | None:
        if value is None:
            return None
        text = " ".join(str(value).split())
        if not text:
            return None
        if any(ord(ch) < 32 for ch in str(value)):
            raise SafetyError("type filter must not contain control characters.", reason="invalid_type")
        if len(text) > MAX_TYPE_LENGTH:
            raise SafetyError(
                f"type filter must be at most {MAX_TYPE_LENGTH} characters.", reason="invalid_type"
            )
        return text

    # -- HTTP -----------------------------------------------------------------

    def _fetch_json(
        self,
        source: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> Any:
        merged = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items()})
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, merged)
            except SafetyError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise SafetyError(
                    f"{source}: request failed ({type(exc).__name__}).", reason="network"
                ) from exc
            if isinstance(payload, (bytes, bytearray, str)):
                try:
                    text = (
                        payload.decode("utf-8", "replace")
                        if isinstance(payload, (bytes, bytearray))
                        else payload
                    )
                    return json.loads(text)
                except (ValueError, TypeError) as exc:
                    raise SafetyError(
                        f"{source}: response was not valid JSON.", reason="bad_upstream_response"
                    ) from exc
            return payload
        request = urllib.request.Request(url, headers=merged, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise SafetyError(f"{source}: response too large.", reason="too_large")
                return json.loads(body.decode("utf-8", "replace"))
        except SafetyError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(getattr(exc, "code", 0) or 0)
            if code == 429:
                raise SafetyError(
                    f"{source}: rate limited (HTTP 429); retry later.", reason="rate_limited"
                ) from exc
            raise SafetyError(f"{source}: HTTP {code}.", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise SafetyError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise SafetyError(
                f"{source}: response was not valid JSON.", reason="bad_upstream_response"
            ) from exc

    def _payload_rows(self, source: str, payload: Any) -> list[Any]:
        if isinstance(payload, dict):
            if payload.get("error"):
                message = _clean(payload.get("message")) or "upstream error"
                raise SafetyError(f"{source}: {message}.", reason="upstream_error")
            raise SafetyError(
                f"{source}: unexpected response (expected a JSON list).",
                reason="bad_upstream_response",
            )
        if not isinstance(payload, list):
            raise SafetyError(
                f"{source}: unexpected response (expected a JSON list).",
                reason="bad_upstream_response",
            )
        return payload

    def _query_url(
        self,
        slug: str,
        *,
        where: str | None,
        limit: int,
    ) -> str:
        entry = SOURCES[slug]
        params: dict[str, str] = {"$order": entry["order"], "$limit": str(limit)}
        if where:
            params["$where"] = where
        return f"{entry['api_endpoint']}?{urllib.parse.urlencode(params)}"

    def _type_clause(self, slug: str, type_filter: str) -> str:
        field = SOURCES[slug]["type_field"]
        return f"contains(lower({field}), {_soql_quote(type_filter.lower())})"

    def _latest_item(self, slug: str, type_filter: str | None) -> dict[str, Any]:
        """One-row query for the newest matching item in the feed (lag reporting)."""
        source = f"{SOURCES[slug]['name']} ({slug})"
        where = self._type_clause(slug, type_filter) if type_filter else None
        url = self._query_url(slug, where=where, limit=1)
        payload = self._fetch_json(source, url)
        rows = self._payload_rows(source, payload)
        raw = rows[0] if rows else None
        out: dict[str, Any] = {
            "latest_incident_at": None,
            "data_as_of": None,
            "data_loaded_at": None,
            "url": url,
        }
        if isinstance(raw, dict):
            item = _NORMALIZERS[slug](raw)
            if item is not None:
                out["latest_incident_at"] = item["datetime"]
            out["data_as_of"] = _clean(raw.get("data_as_of"))
            out["data_loaded_at"] = _clean(raw.get("data_loaded_at"))
        return out

    # -- incidents ------------------------------------------------------------

    def incidents(
        self,
        city: Any,
        *,
        since_hours: Any = DEFAULT_SINCE_HOURS,
        type: Any = None,
        limit: Any = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        slug, entry = self._resolve_city(city)

        def _bounded(value: Any, default: int, high: int) -> int:
            if value is None or value == "":
                return default
            if isinstance(value, bool):
                raise SafetyError("numeric argument expected.", reason="invalid_argument")
            try:
                number = int(value)
            except (TypeError, ValueError) as exc:
                raise SafetyError("numeric argument expected.", reason="invalid_argument") from exc
            return max(1, min(number, high))

        hours = _bounded(since_hours, DEFAULT_SINCE_HOURS, MAX_SINCE_HOURS)
        limit_value = _bounded(limit, DEFAULT_LIMIT, MAX_LIMIT)
        type_filter = self._type_filter(type)
        now_ts = float(self._clock())
        cutoff = _cutoff_local(now_ts, hours)
        source = f"{entry['name']} ({slug})"

        clauses = [f"{entry['datetime_field']} > {_soql_quote(_soql_ts(cutoff))}"]
        if type_filter:
            clauses.append(self._type_clause(slug, type_filter))
        where = " AND ".join(clauses)
        # Fetch a little extra so SF's multiple offense rows per incident_number still
        # leave up to `limit` unique incidents after dedupe.
        fetch_limit = min(max(limit_value * 4, 20), 100)
        url = self._query_url(slug, where=where, limit=fetch_limit)
        payload = self._fetch_json(source, url)
        rows = self._payload_rows(source, payload)

        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        skipped = 0
        deduplicated = 0
        filtered_out = 0
        data_as_of: str | None = None
        data_loaded_at: str | None = None
        for raw in rows:
            if isinstance(raw, dict):
                data_as_of = data_as_of or _clean(raw.get("data_as_of"))
                data_loaded_at = data_loaded_at or _clean(raw.get("data_loaded_at"))
            item = _NORMALIZERS[slug](raw)
            if item is None:
                skipped += 1
                continue
            published = _parse_published_local(item["datetime"])
            if published is None or published <= cutoff:
                filtered_out += 1
                continue
            if type_filter and type_filter.lower() not in item["type"].lower():
                filtered_out += 1
                continue
            key = item["id"] or f"{item['datetime']}|{item['type']}|{item['address']}"
            if key in seen:
                deduplicated += 1
                continue
            seen.add(key)
            items.append(item)
        items = items[:limit_value]

        feed_latest_incident_at = items[0]["datetime"] if items else None
        feed_latest_queried = False
        feed_latest_error = None
        if not items:
            # Honest lag check: an empty window on a slow feed (notably SFPD) does not
            # mean nothing happened — report the newest published matching item instead.
            feed_latest_queried = True
            try:
                latest = self._latest_item(slug, type_filter)
                feed_latest_incident_at = latest["latest_incident_at"]
                data_as_of = data_as_of or latest["data_as_of"]
                data_loaded_at = data_loaded_at or latest["data_loaded_at"]
            except SafetyError as exc:
                feed_latest_error = str(exc)

        notes = [
            (
                f"{entry['name']} ({entry['dataset_id']}) — {entry['update_cadence']} "
                f"{entry['lag_note']}"
            ),
            entry["timezone_note"],
            (
                "The since_hours window is computed in UTC and converted to Pacific wall-clock "
                "time for the SoQL $where filter; returned timestamps are the published local "
                "values. Result order is newest first; deduplicated by incident id."
            ),
            entry["coverage"],
            entry["redaction"],
            DISCLAIMER,
        ]
        if not items:
            if feed_latest_incident_at:
                notes.insert(
                    1,
                    f"No matching incidents in the last {hours}h window. Newest matching item "
                    f"in the feed overall: {feed_latest_incident_at} (feed may lag).",
                )
            else:
                notes.insert(
                    1,
                    f"No matching incidents in the last {hours}h window; the feed returned no "
                    "newer item either (feed may be empty or lagging).",
                )
            if feed_latest_error:
                notes.insert(2, f"Latest-item check failed: {feed_latest_error}")

        return {
            "ok": True,
            "fetched_at": iso_utc(now_ts),
            "city": slug,
            "label": entry["label"],
            "source": entry["source"],
            "dataset_id": entry["dataset_id"],
            "source_url": entry["api_endpoint"],
            "portal_url": entry["portal_url"],
            "since_hours": hours,
            "type_filter": type_filter,
            "limit": limit_value,
            "retrieved": len(rows),
            "skipped": skipped,
            "deduplicated": deduplicated,
            "filtered_out": filtered_out,
            "count": len(items),
            "incidents": items,
            "latest_incident_at": items[0]["datetime"] if items else None,
            "feed_latest_incident_at": feed_latest_incident_at,
            "feed_data_as_of": data_as_of,
            "feed_data_loaded_at": data_loaded_at,
            "feed_latest_queried": feed_latest_queried,
            "query": {
                "where": where,
                "order": entry["order"],
                "fetch_limit": fetch_limit,
                "since_hours": hours,
                "type": type_filter,
                "limit": limit_value,
            },
            "request_url": url,
            "timezone": TIMEZONE_NAME,
            "note": " ".join(notes),
            "notes": notes,
            "disclaimer": DISCLAIMER,
        }

    # -- status / sources -----------------------------------------------------

    def _public_source(self, slug: str, *, detailed: bool = True) -> dict[str, Any]:
        entry = SOURCES[slug]
        item: dict[str, Any] = {
            "city": slug,
            "label": entry["label"],
            "dataset_id": entry["dataset_id"],
            "name": entry["name"],
            "agency": entry["agency"],
            "source": entry["source"],
            "verified": bool(entry.get("verified")),
            "verified_at": entry.get("verified_at"),
            "api_endpoint": entry["api_endpoint"],
            "portal_url": entry["portal_url"],
            "update_cadence": entry["update_cadence"],
            "timezone": entry["timezone"],
            "timezone_note": entry["timezone_note"],
            "coverage": entry["coverage"],
            "lag_note": entry["lag_note"],
        }
        if detailed:
            item.update(
                {
                    "aliases": list(entry.get("aliases") or []),
                    "description": entry["description"],
                    "redaction": entry["redaction"],
                    "verification": entry["verification"],
                    "fields": dict(entry["fields"]),
                    "normalized_fields": [
                        "city", "id", "type", "address", "datetime",
                        "lat", "lon", "status", "source", "source_url",
                    ],
                }
            )
        return item

    def status(self) -> dict[str, Any]:
        sources = [self._public_source(slug, detailed=False) for slug in SUPPORTED_CITIES]
        return {
            "ok": True,
            "plugin": "safety-feed",
            "version": VERSION,
            "checked_at": iso_utc(self._clock()),
            "verified_at": VERIFIED_AT,
            "verified_cities": list(SUPPORTED_CITIES),
            "supported_cities": list(SUPPORTED_CITIES),
            "unsupported_note": (
                "Only Seattle Fire (seattle) and SFPD (sf) are verified and supported. "
                "Other cities are not fetched; no credential or scanner-audio source is used."
            ),
            "sources": sources,
            "filters": {
                "since_hours": {
                    "default": DEFAULT_SINCE_HOURS,
                    "min": 1,
                    "max": MAX_SINCE_HOURS,
                },
                "limit": {"default": DEFAULT_LIMIT, "min": 1, "max": MAX_LIMIT},
                "type": "Optional case-insensitive substring filter on the normalized type/category.",
            },
            "timezone": TIMEZONE_NAME,
            "timeout_seconds": self._timeout(),
            "settings": {"request_timeout_seconds": self._timeout()},
            "settings_errors": [],
            "emergency": "Not for emergencies — call 911.",
            "ethics": [
                "Public open data only: no private scanner audio, no credentials, no personal identification, no caller/victim/suspect details.",
                "Delayed and redacted: feeds lag, omit calls and may be revised later; SFPD maps locations to nearby intersections for anonymity.",
                "Do not use for surveillance, profiling or identifying individuals; report only what the published dataset exposes.",
                "Not live dispatch and not official advice — for an emergency call 911; for official information contact the responsible agency.",
            ],
            "disclaimer": DISCLAIMER,
            "notes": [
                "No network request is made by safety_status or safety_sources; safety_incidents fetches live from the selected Socrata feed only.",
                "Read-only HTTPS GET with stdlib urllib, timeout, urlencode and a descriptive User-Agent. No API keys, cache, database, telemetry, subprocesses or background polling.",
                "Timestamps are published local Pacific wall-clock time without a UTC offset; lat/lon are null when the feed does not publish usable coordinates.",
            ],
        }

    def sources(self) -> dict[str, Any]:
        entries = [self._public_source(slug, detailed=True) for slug in SUPPORTED_CITIES]
        return {
            "ok": True,
            "checked_at": iso_utc(self._clock()),
            "verified_at": VERIFIED_AT,
            "count": len(entries),
            "supported_cities": list(SUPPORTED_CITIES),
            "sources": entries,
            "field_mapping": {slug: dict(SOURCES[slug]["fields"]) for slug in SUPPORTED_CITIES},
            "disclaimer": DISCLAIMER,
            "notes": [
                "Verified means the live Socrata endpoint returned valid JSON on 2027-01-02 and is the only kind of dataset this plugin queries.",
                "Columns are normalized to {city, id, type, address, datetime, lat, lon, status, source, source_url}; missing values are null.",
                "No scanner audio, credentials or personal identification; public, delayed and redacted data only — not for emergencies, call 911.",
            ],
        }
