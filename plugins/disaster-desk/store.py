"""US and Caribbean/global disaster board data for the disaster-desk plugin.

Every source is a keyless public HTTPS API queried with ``urllib`` and
``urllib.parse.urlencode``; tool arguments never carry URLs.

- OpenFEMA API v2: ``DisasterDeclarationsSummaries`` (verified live 2027-01-02; OData
  ``$filter``, ``$orderby``, ``$top``, ``$skip``; newest declaration observed was
  FM-5680-HI dated 2026-12-29). One declaration can appear once per designated area,
  so results are deduplicated by declaration.
- GDACS: ``geteventlist/SEARCH`` (verified live 2027-01-02; ``eventlist``,
  ``alertlevel`` and ``fromDate``/``toDate`` filters; alert levels Green/Orange/Red;
  event types EQ, TC, FL, VO, DR, WF). The endpoint ignored the ``limit`` parameter on
  the check date (returned up to 100 features), so results are capped locally.
- ReliefWeb API v2: ``/v2/disasters``. v1 was decommissioned (HTTP 410 on 2027-01-02);
  v2 requires a pre-approved ``appname`` (HTTP 403 AccessDeniedHttpException without
  one), so the adapter is implemented but honestly refuses calls until
  ``reliefweb_appname`` is configured.
- FEMA National Shelter System ArcGIS FeatureServer: layer 0 ``Open Shelters``, layer 1
  ``Closed Shelters``, layer 5 ``Shelter Locations``. Verified live 2027-01-02: layer 0
  returned 0 rows, layer 1 72,035, layer 5 71,938; ``shelter_status_code`` was OPEN 0 /
  CLOSED 71,938. NSS is a planning registry and may lag; closed facilities remain in the
  general locations layer.

The store accepts an injected ``fetcher(url, headers)`` returning decoded JSON so offline
tests never touch the network.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "EvaDisasterDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 4 * 1024 * 1024
VERIFIED_AT = "2027-01-02"

DEFAULT_LIMIT = 15
MAX_LIMIT = 25
MAX_DAYS = 90

OPENFEMA_ENDPOINT = (
    "https://www.fema.gov/api/open/v2/DisasterDeclarationsSummaries"
)
OPENFEMA_FIELDS = [
    "disasterNumber",
    "femaDeclarationString",
    "declarationTitle",
    "state",
    "declarationType",
    "incidentType",
    "declarationDate",
    "incidentBeginDate",
    "incidentEndDate",
    "designatedArea",
]
FEMA_DISASTER_URL = "https://www.fema.gov/disaster/{disaster_number}"

GDACS_SEARCH_ENDPOINT = (
    "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"
)
GDACS_EVENT_TYPES = ("EQ", "TC", "FL", "VO", "DR", "WF")
GDACS_ALERT_LEVELS = ("Green", "Orange", "Red")

RELIEFWEB_ENDPOINT = "https://api.reliefweb.int/v2/disasters"

NSS_BASE = "https://gis.fema.gov/arcgis/rest/services/NSS/FEMA_NSS/FeatureServer"
NSS_LAYERS = {
    0: "Open Shelters",
    1: "Closed Shelters",
    2: "Full Shelters",
    3: "Alert Shelters",
    5: "Shelter Locations",
}
NSS_FIELDS = [
    "shelter_name",
    "address_1",
    "city",
    "state",
    "zip",
    "latitude",
    "longitude",
    "shelter_status_code",
    "status",
    "org_main_phone",
    "evacuation_capacity",
    "post_impact_capacity",
]

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 15,
    "reliefweb_appname": "",
}

# US states, DC and territories/associated states that appear in FEMA declarations.
US_STATE_CODES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID",
    "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS",
    "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK",
    "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV",
    "WI", "WY", "DC", "PR", "VI", "GU", "AS", "MP", "FM", "MH", "PW",
}

DISCLAIMERS = [
    "Official emergency instructions and evacuation orders always prevail over this data.",
    "Public disaster feeds may lag, omit updates or be unavailable; verify with the responsible agency before acting.",
    "GDACS alert levels and FEMA NSS shelter statuses are derived or registry data, not an official determination of safety.",
]

Fetcher = Callable[[str, dict[str, str]], Any]


class DisasterError(RuntimeError):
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


def _int_or_none(value: Any) -> int | None:
    number = _num(value)
    if number is None or not number.is_integer():
        return None
    return int(number)


def _coord_pair(lat_raw: Any, lon_raw: Any) -> tuple[float | None, float | None]:
    lat = _num(lat_raw)
    lon = _num(lon_raw)
    if lat is None or lon is None:
        return None, None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None, None
    return round(lat, 6), round(lon, 6)


def _is_http_url(value: Any) -> bool:
    text = _clean(value)
    if not text:
        return False
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return False
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)


def _iso_date(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return text


def _query_text(value: Any, *, max_len: int = 120) -> str | None:
    text = _clean(value)
    if not text:
        return None
    return text[:max_len]


def _state_code(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    code = text.upper()
    if not re.fullmatch(r"[A-Z]{2}", code) or code not in US_STATE_CODES:
        raise DisasterError(
            f"Invalid state {text!r}: OpenFEMA covers US states, DC and territories only; "
            "use a 2-letter code such as CA, TX, FL or PR.",
            reason="invalid_state",
        )
    return code


def _normalize_declaration(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    number = _int_or_none(raw.get("disasterNumber"))
    declaration_string = _clean(raw.get("femaDeclarationString"))
    if number is None and not declaration_string:
        return None
    declaration_id = declaration_string or (str(number) if number is not None else None)
    url = FEMA_DISASTER_URL.format(disaster_number=number) if number is not None else None
    return {
        "id": declaration_id,
        "disaster_number": number,
        "title": _clean(raw.get("declarationTitle")) or "Untitled declaration",
        "state": _clean(raw.get("state")),
        "type": _clean(raw.get("declarationType")),
        "incident_type": _clean(raw.get("incidentType")),
        "declaration_date": _iso_date(raw.get("declarationDate")),
        "start": _iso_date(raw.get("incidentBeginDate")),
        "end": _iso_date(raw.get("incidentEndDate")),
        "url": url if _is_http_url(url) else None,
    }


def _normalize_gdacs_event(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    props = raw.get("properties")
    if not isinstance(props, dict):
        return None
    event_id = props.get("eventid")
    if event_id is None:
        return None
    event_type = _clean(props.get("eventtype")) or ""
    episode_id = props.get("episodeid")
    alert_level = _clean(props.get("alertlevel")) or _clean(props.get("episodealertlevel"))
    severity: Any = None
    severity_data = props.get("severitydata")
    if isinstance(severity_data, dict):
        severity = _clean(severity_data.get("severitytext"))
        if severity is None:
            severity = severity_data.get("severity")
            if isinstance(severity, bool):
                severity = None
            elif severity is not None:
                number = _num(severity)
                severity = number if number is not None else None
    elif isinstance(severity_data, str):
        severity = _clean(severity_data)
    lat = lon = None
    geometry = raw.get("geometry")
    if isinstance(geometry, dict):
        coords = geometry.get("coordinates")
        if isinstance(coords, (list, tuple)) and len(coords) >= 2:
            lat, lon = _coord_pair(coords[1], coords[0])
    url_value = None
    urls = props.get("url")
    if isinstance(urls, dict):
        candidate = _clean(urls.get("report"))
        if _is_http_url(candidate):
            url_value = candidate
    identifier = f"{event_type}-{event_id}" if event_type else str(event_id)
    return {
        "id": identifier,
        "type": event_type or None,
        "episode_id": _int_or_none(episode_id) if episode_id is not None else None,
        "title": (
            _clean(props.get("name"))
            or _clean(props.get("description"))
            or _clean(props.get("htmldescription"))
            or _clean(props.get("eventname"))
            or "GDACS event"
        ),
        "alert_level": alert_level,
        "severity": severity,
        "country": _clean(props.get("country")),
        "lat": lat,
        "lon": lon,
        "from_date": _clean(props.get("fromdate")),
        "to_date": _clean(props.get("todate")),
        "url": url_value,
        "source": "GDACS",
    }


def _normalize_reliefweb_item(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    raw_id = raw.get("id")
    item_id = str(raw_id) if raw_id is not None and str(raw_id) != "" else None
    title = _clean(raw.get("name")) or _clean(raw.get("title"))
    if not item_id and not title:
        return None
    country = None
    primary = raw.get("primary_country")
    if isinstance(primary, dict):
        country = _clean(primary.get("name"))
    if country is None:
        countries = raw.get("countries")
        if isinstance(countries, list) and countries and isinstance(countries[0], dict):
            country = _clean(countries[0].get("name"))
    status = _clean(raw.get("status"))
    date_value = None
    dates = raw.get("date")
    if isinstance(dates, dict):
        date_value = (
            _clean(dates.get("updated"))
            or _clean(dates.get("created"))
            or _clean(dates.get("original"))
        )
    elif isinstance(dates, str):
        date_value = _clean(dates)
    url = _clean(raw.get("url"))
    if not _is_http_url(url):
        url = None
    return {
        "id": item_id,
        "title": title or "Untitled ReliefWeb item",
        "country": country,
        "status": status,
        "date": date_value,
        "url": url,
        "source": "ReliefWeb",
    }


def _normalize_shelter(raw: Any, *, open_only: bool) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    attrs = raw.get("attributes")
    if not isinstance(attrs, dict):
        return None
    name = _clean(attrs.get("shelter_name"))
    if not name:
        return None
    lat, lon = _coord_pair(attrs.get("latitude"), attrs.get("longitude"))
    status = _clean(attrs.get("shelter_status_code"))
    if status:
        status = status.upper()
    else:
        legacy = _clean(attrs.get("status"))
        status = legacy.upper() if legacy else ("OPEN" if open_only else None)
    phone = _clean(attrs.get("org_main_phone"))
    capacity_raw = attrs.get("post_impact_capacity")
    if capacity_raw is None:
        capacity_raw = attrs.get("evacuation_capacity")
    capacity = _int_or_none(capacity_raw)
    return {
        "name": name,
        "address": _clean(attrs.get("address_1")),
        "city": _clean(attrs.get("city")),
        "state": _clean(attrs.get("state")),
        "zip": _clean(attrs.get("zip")),
        "lat": lat,
        "lon": lon,
        "status": status,
        "phone": phone,
        "capacity": capacity,
        "source": "FEMA NSS",
    }


class DisasterStore:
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

    def _timeout(self) -> float:
        raw = self._settings.get("request_timeout_seconds", 15)
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = 15
        return float(max(1, min(120, value)))

    def _reliefweb_appname(self) -> str:
        return _clean(self._settings.get("reliefweb_appname")) or ""

    def _settings_view(self) -> dict[str, Any]:
        return {
            "request_timeout_seconds": int(self._timeout()),
            "reliefweb_appname_configured": bool(self._reliefweb_appname()),
        }

    # -- HTTP -----------------------------------------------------------------

    def _get_json(
        self, source: str, url: str, params: list[tuple[str, str]] | None = None
    ) -> Any:
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, headers)
            except DisasterError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise DisasterError(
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
                    raise DisasterError(
                        f"{source}: response was not valid JSON.",
                        reason="bad_upstream_response",
                    ) from exc
            return payload
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise DisasterError(f"{source}: response too large.", reason="too_large")
                return json.loads(body.decode("utf-8", "replace"))
        except DisasterError:
            raise
        except urllib.error.HTTPError as exc:
            raise DisasterError(f"{source}: HTTP {int(exc.code)}.", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise DisasterError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise DisasterError(
                f"{source}: response was not valid JSON.", reason="bad_upstream_response"
            ) from exc

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "disaster-desk",
            "version": VERSION,
            "verified_at": VERIFIED_AT,
            "checked_at": iso_utc(self._clock()),
            "sources": {
                "openfema": {
                    "label": "FEMA OpenFEMA API v2 — DisasterDeclarationsSummaries",
                    "coverage": "United States, DC and territories",
                    "status": "verified",
                    "endpoint": OPENFEMA_ENDPOINT,
                    "verified_at": VERIFIED_AT,
                    "fields": OPENFEMA_FIELDS,
                    "notes": (
                        "Live-checked 2027-01-02: keyless OData $filter/$orderby/$top/$skip; "
                        "newest row was FM-5680-HI (declarationDate 2026-12-29); one declaration "
                        "appears once per designated area, so adapter deduplicates by "
                        "femaDeclarationString/disasterNumber."
                    ),
                },
                "gdacs": {
                    "label": "GDACS global disaster alerts (EU JRC)",
                    "coverage": "Global",
                    "status": "verified",
                    "endpoint": GDACS_SEARCH_ENDPOINT,
                    "verified_at": VERIFIED_AT,
                    "event_types": list(GDACS_EVENT_TYPES),
                    "alert_levels": list(GDACS_ALERT_LEVELS),
                    "notes": (
                        "Live-checked 2027-01-02: SEARCH accepts fromDate/toDate, eventlist "
                        "(comma) and alertlevel (semicolon) and returns a GeoJSON "
                        "FeatureCollection; 6 Orange/Red events matched 2026-12-01..2027-01-02. "
                        "The endpoint ignored the limit parameter on the check date (returned "
                        "up to 100 features), so results are capped locally."
                    ),
                },
                "reliefweb": {
                    "label": "ReliefWeb API v2 — humanitarian disasters",
                    "coverage": "Global",
                    "status": "requires_appname",
                    "endpoint": RELIEFWEB_ENDPOINT,
                    "verified_at": VERIFIED_AT,
                    "notes": (
                        "Live-checked 2027-01-02: v1 returned HTTP 410 (decommissioned); v2 "
                        "returned HTTP 403 AccessDeniedHttpException ('not using an approved "
                        "appname') for appname=eva and other unapproved values. The adapter "
                        "refuses calls until reliefweb_appname is configured with an appname "
                        "approved via https://apidoc.reliefweb.int/#appname."
                    ),
                },
                "fema_nss": {
                    "label": "FEMA National Shelter System (ArcGIS FeatureServer)",
                    "coverage": "United States, DC and territories",
                    "status": "verified",
                    "endpoint": NSS_BASE,
                    "verified_at": VERIFIED_AT,
                    "layers": {str(key): value for key, value in NSS_LAYERS.items()},
                    "notes": (
                        "Live-checked 2027-01-02: layer 0 'Open Shelters' returned 0 rows, "
                        "layer 1 'Closed Shelters' 72,035, layer 5 'Shelter Locations' 71,938; "
                        "shelter_status_code was OPEN 0 / CLOSED 71,938 (16 layer-5 rows had "
                        "legacy status='OPEN' while shelter_status_code='CLOSED'). NSS is a "
                        "planning registry, not a live evacuation-order feed; confirm with "
                        "local emergency management."
                    ),
                },
            },
            "settings": self._settings_view(),
            "disclaimers": list(DISCLAIMERS),
            "notes": list(DISCLAIMERS),
        }

    # -- declarations ---------------------------------------------------------

    def declarations(
        self,
        *,
        state: Any = None,
        incident_type: Any = None,
        since_days: Any = 30,
        limit: Any = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        code = _state_code(state)
        incident = _query_text(incident_type, max_len=60)
        try:
            days_value = max(1, min(int(since_days), MAX_DAYS))
        except (TypeError, ValueError):
            days_value = 30
        try:
            limit_value = max(1, min(int(limit), MAX_LIMIT))
        except (TypeError, ValueError):
            limit_value = DEFAULT_LIMIT
        now = datetime.fromtimestamp(self._clock(), tz=UTC)
        since = now - timedelta(days=days_value)
        since_iso = since.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        filters = [f"declarationDate ge '{since_iso}'"]
        if code:
            filters.append(f"state eq '{code}'")
        if incident:
            escaped = incident.replace("'", "''")
            filters.append(f"substringof('{escaped}',incidentType)")
        where = " and ".join(filters)

        fetch_top = min(max(limit_value * 4, 50), 200)
        unique: dict[str, dict[str, Any]] = {}
        areas: dict[str, list[str]] = {}
        rows_scanned = 0
        pages = 0
        skip = 0
        while len(unique) < limit_value and pages < 3:
            params = [
                ("$top", str(fetch_top)),
                ("$skip", str(skip)),
                ("$orderby", "declarationDate desc"),
                ("$filter", where),
                ("$select", ",".join(OPENFEMA_FIELDS)),
            ]
            payload = self._get_json("OpenFEMA v2", OPENFEMA_ENDPOINT, params)
            pages += 1
            if not isinstance(payload, dict):
                raise DisasterError(
                    "OpenFEMA v2: unexpected response (expected an object).",
                    reason="bad_upstream_response",
                )
            if payload.get("error"):
                error = payload.get("error")
                detail = error.get("message") if isinstance(error, dict) else error
                raise DisasterError(
                    f"OpenFEMA v2: {_clean(detail) or 'upstream error'}.",
                    reason="upstream_error",
                )
            rows = payload.get("DisasterDeclarationsSummaries")
            if not isinstance(rows, list):
                raise DisasterError(
                    "OpenFEMA v2: response missing DisasterDeclarationsSummaries list.",
                    reason="bad_upstream_response",
                )
            rows_scanned += len(rows)
            for raw in rows:
                item = _normalize_declaration(raw)
                if item is None:
                    continue
                key = str(item["id"])
                if key not in unique:
                    unique[key] = item
                    areas[key] = []
                area = _clean(raw.get("designatedArea")) if isinstance(raw, dict) else None
                if area and area not in areas[key]:
                    areas[key].append(area)
            if len(rows) < fetch_top:
                break
            skip += fetch_top

        out: list[dict[str, Any]] = []
        for key, item in list(unique.items())[:limit_value]:
            area_list = areas.get(key) or []
            entry = dict(item)
            entry["designated_area_count"] = len(area_list)
            entry["designated_areas"] = area_list[:10]
            out.append(entry)

        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "OpenFEMA v2 (DisasterDeclarationsSummaries)",
            "filters": {
                "state": code,
                "incident_type": incident,
                "since_days": days_value,
                "since": since_iso,
            },
            "count": len(out),
            "retrieved": rows_scanned,
            "rows_scanned": rows_scanned,
            "pages": pages,
            "declarations": out,
            "note": (
                "OpenFEMA rows filtered by "
                + where
                + "; one declaration can cover several designated areas and is returned once "
                "(designated_areas lists up to 10). OpenFEMA declarations cover US states, DC "
                "and territories only and refresh daily; verify with FEMA for the latest status."
            ),
        }

    # -- alerts ---------------------------------------------------------------

    def alerts(
        self,
        *,
        event_type: Any = None,
        min_alert: Any = "Orange",
        days: Any = 30,
        limit: Any = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        raw_type = _clean(event_type)
        if raw_type is None or raw_type.lower() in ("all", "*"):
            types = list(GDACS_EVENT_TYPES)
        else:
            code = raw_type.upper()
            if code not in GDACS_EVENT_TYPES:
                raise DisasterError(
                    f"Invalid GDACS event type {raw_type!r}; use all or one of: "
                    + ", ".join(GDACS_EVENT_TYPES)
                    + ".",
                    reason="invalid_type",
                )
            types = [code]
        raw_alert = _clean(min_alert) or "Orange"
        level = raw_alert.capitalize()
        if level not in GDACS_ALERT_LEVELS:
            raise DisasterError(
                f"Invalid min_alert {raw_alert!r}; use Green, Orange or Red.",
                reason="invalid_alert_level",
            )
        levels = list(GDACS_ALERT_LEVELS[GDACS_ALERT_LEVELS.index(level):])
        try:
            days_value = max(1, min(int(days), MAX_DAYS))
        except (TypeError, ValueError):
            days_value = 30
        try:
            limit_value = max(1, min(int(limit), MAX_LIMIT))
        except (TypeError, ValueError):
            limit_value = DEFAULT_LIMIT
        now = datetime.fromtimestamp(self._clock(), tz=UTC)
        to_date = now.date().isoformat()
        from_date = (now - timedelta(days=days_value)).date().isoformat()
        params = [
            ("fromDate", from_date),
            ("toDate", to_date),
            ("alertlevel", ";".join(levels)),
            ("eventlist", ",".join(types)),
            ("limit", str(limit_value)),
        ]
        payload = self._get_json("GDACS", GDACS_SEARCH_ENDPOINT, params)
        if not isinstance(payload, dict):
            raise DisasterError(
                "GDACS: unexpected response (expected a FeatureCollection).",
                reason="bad_upstream_response",
            )
        if payload.get("error"):
            error = payload.get("error")
            detail = error.get("message") if isinstance(error, dict) else error
            raise DisasterError(
                f"GDACS: {_clean(detail) or 'upstream error'}.", reason="upstream_error"
            )
        features = payload.get("features")
        if not isinstance(features, list):
            raise DisasterError(
                "GDACS: response missing features list.", reason="bad_upstream_response"
            )
        rank = {"Red": 0, "Orange": 1, "Green": 2}
        unique: dict[str, dict[str, Any]] = {}
        for raw in features:
            item = _normalize_gdacs_event(raw)
            if item is None:
                continue
            props = raw.get("properties") if isinstance(raw, dict) else {}
            key = (
                item["id"],
                item.get("episode_id"),
            )
            dedupe_key = f"{key[0]}#{key[1]}"
            if dedupe_key not in unique:
                unique[dedupe_key] = item
        events = list(unique.values())
        # Stable two-pass: alert rank first, then newest from_date first.
        events.sort(key=lambda item: str(item.get("from_date") or ""), reverse=True)
        events.sort(key=lambda item: rank.get(str(item.get("alert_level") or ""), 9))
        events = events[:limit_value]
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "GDACS",
            "filters": {
                "type": types if len(types) != len(GDACS_EVENT_TYPES) else "all",
                "min_alert": level,
                "alert_levels": levels,
                "days": days_value,
                "from_date": from_date,
                "to_date": to_date,
            },
            "count": len(events),
            "retrieved": len(features),
            "alerts": events,
            "note": (
                f"GDACS SEARCH for {from_date}..{to_date}, event types "
                f"{','.join(types)}, alert levels {';'.join(levels)}. GDACS ignores the limit "
                f"parameter ({len(features)} feature(s) returned upstream); results were capped "
                f"locally to {len(events)} of {len(features)} matching feature(s) "
                f"(limit {limit_value}). GDACS alert levels are model-derived global estimates: "
                "official local warnings and evacuation orders prevail; confirm with national "
                "or local authorities."
            ),
        }

    # -- reports (ReliefWeb) --------------------------------------------------

    def reports(
        self, *, query: Any = None, country: Any = None, limit: Any = DEFAULT_LIMIT
    ) -> dict[str, Any]:
        appname = self._reliefweb_appname()
        if not appname:
            raise DisasterError(
                "ReliefWeb API v2 requires a pre-approved appname; none is configured. On "
                "2027-01-02 v1 returned HTTP 410 (decommissioned) and v2 returned HTTP 403 "
                "AccessDeniedHttpException ('not using an approved appname'). Request an "
                "appname via https://apidoc.reliefweb.int/#appname and set it with: "
                "eva config set --force plugins.entries.disaster-desk.settings.reliefweb_appname "
                "<APPNAME> (or leave the tool unused).",
                reason="appname_required",
            )
        q = _query_text(query, max_len=120)
        country_text = _clean(country)
        try:
            limit_value = max(1, min(int(limit), 20))
        except (TypeError, ValueError):
            limit_value = DEFAULT_LIMIT
        params: list[tuple[str, str]] = [
            ("appname", appname),
            ("limit", str(limit_value)),
            ("profile", "list"),
            ("preset", "latest"),
        ]
        if q:
            params.append(("query[value]", q))
        if country_text:
            if re.fullmatch(r"[A-Za-z]{3}", country_text):
                params.append(("filter[field]", "primary_country.iso3"))
                params.append(("filter[value]", country_text.upper()))
                country_value: str | None = country_text.upper()
            else:
                params.append(("filter[field]", "country.name"))
                params.append(("filter[value]", country_text))
                country_value = country_text
        else:
            country_value = None
        payload = self._get_json("ReliefWeb v2", RELIEFWEB_ENDPOINT, params)
        if not isinstance(payload, dict):
            raise DisasterError(
                "ReliefWeb v2: unexpected response (expected an object).",
                reason="bad_upstream_response",
            )
        if payload.get("error") or (
            isinstance(payload.get("status"), int) and payload["status"] >= 400
        ):
            error = payload.get("error")
            detail = error.get("message") if isinstance(error, dict) else error
            status_code = payload.get("status")
            if status_code == 403:
                raise DisasterError(
                    "ReliefWeb v2 rejected the configured appname (HTTP 403): it is not an "
                    "approved appname. Request one via https://apidoc.reliefweb.int/#appname "
                    "and update reliefweb_appname.",
                    reason="appname_rejected",
                )
            raise DisasterError(
                f"ReliefWeb v2: {_clean(detail) or 'upstream error'}.",
                reason="upstream_error",
            )
        data = payload.get("data")
        if not isinstance(data, list):
            raise DisasterError(
                "ReliefWeb v2: response missing data list.", reason="bad_upstream_response"
            )
        unique: dict[str, dict[str, Any]] = {}
        for raw in data:
            item = _normalize_reliefweb_item(raw)
            if item is None:
                continue
            key = item["id"] or f"{item['title']}|{item.get('date')}"
            if key not in unique:
                unique[key] = item
        items = list(unique.values())[:limit_value]
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "ReliefWeb v2 (disasters)",
            "query": q,
            "country": country_value,
            "count": len(items),
            "retrieved": len(data),
            "reports": items,
            "note": (
                "ReliefWeb v2 /disasters with preset=latest"
                + (f" and query[value]={q!r}" if q else "")
                + (f" and country filter={country_value!r}" if country_value else "")
                + ". ReliefWeb statuses and dates are ReliefWeb's own; humanitarian updates can "
                "lag — verify on reliefweb.int."
            ),
        }

    # -- shelters (FEMA NSS) --------------------------------------------------

    def shelters(
        self,
        *,
        state: Any = None,
        lat: Any = None,
        lon: Any = None,
        radius_km: Any = None,
        open_only: Any = True,
        limit: Any = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        code = _state_code(state)
        location_given = any(value is not None for value in (lat, lon, radius_km))
        if location_given:
            if not all(value is not None for value in (lat, lon, radius_km)):
                raise DisasterError(
                    "Provide lat, lon and radius_km together, or omit all three.",
                    reason="invalid_location",
                )
            lat_value = _num(lat)
            lon_value = _num(lon)
            radius_value = _num(radius_km)
            if lat_value is None or lon_value is None or radius_value is None:
                raise DisasterError(
                    "lat, lon and radius_km must be numbers.", reason="invalid_location"
                )
            if not (-90.0 <= lat_value <= 90.0):
                raise DisasterError("lat must be within -90..90.", reason="invalid_location")
            if not (-180.0 <= lon_value <= 180.0):
                raise DisasterError("lon must be within -180..180.", reason="invalid_location")
            if not (1.0 <= radius_value <= 500.0):
                raise DisasterError("radius_km must be within 1..500.", reason="invalid_location")
        else:
            lat_value = lon_value = radius_value = None
        open_flag = bool(open_only)
        try:
            limit_value = max(1, min(int(limit), MAX_LIMIT))
        except (TypeError, ValueError):
            limit_value = DEFAULT_LIMIT
        layer = 0 if open_flag else 5
        params: list[tuple[str, str]] = [
            ("where", f"state='{code}'" if code else "1=1"),
            ("outFields", ",".join(NSS_FIELDS)),
            ("returnGeometry", "false"),
            ("resultRecordCount", str(limit_value)),
            ("f", "json"),
        ]
        if lat_value is not None and lon_value is not None and radius_value is not None:
            geometry = json.dumps(
                {"x": lon_value, "y": lat_value, "spatialReference": {"wkid": 4326}},
                separators=(",", ":"),
            )
            params.extend(
                [
                    ("geometry", geometry),
                    ("geometryType", "esriGeometryPoint"),
                    ("inSR", "4326"),
                    ("spatialRel", "esriSpatialRelIntersects"),
                    ("distance", f"{radius_value:g}"),
                    ("units", "esriSRUnit_Kilometer"),
                ]
            )
        payload = self._get_json(
            "FEMA NSS", f"{NSS_BASE}/{layer}/query", params
        )
        if not isinstance(payload, dict):
            raise DisasterError(
                "FEMA NSS: unexpected response (expected an object).",
                reason="bad_upstream_response",
            )
        if payload.get("error"):
            error = payload.get("error")
            detail = error.get("message") if isinstance(error, dict) else error
            raise DisasterError(
                f"FEMA NSS: {_clean(detail) or 'upstream error'}.",
                reason="upstream_error",
            )
        features = payload.get("features")
        if not isinstance(features, list):
            raise DisasterError(
                "FEMA NSS: response missing features list.", reason="bad_upstream_response"
            )
        unique: dict[tuple[Any, ...], dict[str, Any]] = {}
        for raw in features:
            item = _normalize_shelter(raw, open_only=open_flag)
            if item is None:
                continue
            key = (item["name"], item.get("address"), item.get("city"), item.get("state"))
            if key not in unique:
                unique[key] = item
        items = list(unique.values())
        items.sort(
            key=lambda item: (
                str(item.get("state") or ""),
                str(item.get("city") or ""),
                str(item.get("name") or ""),
            )
        )
        items = items[:limit_value]
        if open_flag and not items:
            note = (
                "FEMA NSS layer 0 (Open Shelters) returned 0 open shelters at fetch time; on "
                "2027-01-02 the same layer also returned 0 (normal outside active shelter "
                "operations). Set open_only=false to search layer 5 (Shelter Locations, "
                "mostly CLOSED facilities), and confirm with local emergency management — "
                "official evacuation orders prevail."
            )
        elif open_flag:
            note = (
                "FEMA NSS layer 0 (Open Shelters); status is FEMA's shelter_status_code. NSS "
                "is a planning registry and may lag — confirm with local emergency management; "
                "official evacuation orders prevail."
            )
        else:
            note = (
                "FEMA NSS layer 5 (Shelter Locations) includes CLOSED and inactive facilities; "
                "status comes from FEMA's shelter_status_code field (with legacy status as "
                "fallback). NSS is a planning registry and may lag — confirm locally; official "
                "evacuation orders prevail."
            )
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "FEMA NSS",
            "open_only": open_flag,
            "layer": layer,
            "layer_name": NSS_LAYERS[layer],
            "filters": {
                "state": code,
                "lat": lat_value,
                "lon": lon_value,
                "radius_km": radius_value,
            },
            "count": len(items),
            "retrieved": len(features),
            "truncated": bool(payload.get("exceededTransferLimit")),
            "shelters": items,
            "note": note,
        }
