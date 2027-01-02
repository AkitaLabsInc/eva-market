"""Multi-city municipal data (311 requests and waste schedules) for the city-services plugin.

Every source is a keyless public HTTPS API queried with ``urllib`` and
``urllib.parse.urlencode``; tool arguments never carry URLs.

- NYC 311: Socrata ``https://data.cityofnewyork.us/resource/erm2-nwe9.json`` (verified live
  2027-01-02) with ``$where`` (created_date window + optional free-text match), ``$order``
  and ``$limit``.
- Vancouver 311: OpenDataSoft v2.1 catalog dataset ``3-1-1-service-requests`` on
  ``opendata.vancouver.ca`` (verified live 2027-01-02) with ODSQL ``where`` date window
  and ``search()``.
- Toronto waste: CKAN ``package_show`` for ``solid-waste-pickup-schedule`` (latest active
  ``pickup-schedule-YYYY`` datastore resource) and ``datastore_search``; plus the
  ``cot_geospatial21`` ArcGIS FeatureServer layer 3 for collection-area polygons.
  Verified live 2027-01-02: latest resource was ``pickup-schedule-2026`` and layer 3
  exposed 51 polygons / 9 distinct AREA_NAME labels.
- Calgary waste: Socrata ``https://data.calgary.ca/resource/jq4t-b745.json`` (verified
  live 2027-01-02): address/community lookup returning commodity (Black/Blue/Green)
  weekday and season window; it publishes no per-date schedule.
- Toronto 311 is NOT available via an API: the current dataset
  ``311-service-requests-customer-initiated`` has annual ZIP resources only (no datastore)
  and ``311-open311-api-calls-for-service-requests`` was retired 2021-12-05. The adapter
  returns an honest error rather than inventing an endpoint.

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
USER_AGENT = "EvaCityServices/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 4 * 1024 * 1024
VERIFIED_AT = "2027-01-02"

DEFAULT_DAYS = 7
DEFAULT_311_LIMIT = 15
DEFAULT_WASTE_LIMIT = 25
MAX_DAYS = 30
MAX_LIMIT = 25

NYC_311_ENDPOINT = "https://data.cityofnewyork.us/resource/erm2-nwe9.json"
NYC_311_PORTAL = "https://data.cityofnewyork.us/d/erm2-nwe9"
NYC_311_FIELDS = [
    "unique_key",
    "created_date",
    "complaint_type",
    "descriptor",
    "status",
    "borough",
    "incident_address",
    "street_name",
    "intersection_street_1",
    "intersection_street_2",
    "latitude",
    "longitude",
]

VAN_311_ENDPOINT = (
    "https://opendata.vancouver.ca/api/explore/v2.1/catalog/datasets/"
    "3-1-1-service-requests/records"
)
VAN_311_PORTAL = "https://opendata.vancouver.ca/explore/dataset/3-1-1-service-requests/"
VAN_311_FIELDS = [
    "service_request_type",
    "department",
    "status",
    "closure_reason",
    "service_request_open_timestamp",
    "address",
    "local_area",
    "latitude",
    "longitude",
]

TORONTO_CKAN_BASE = "https://ckan0.cf.opendata.inter.prod-toronto.ca/api/3/action"
TORONTO_PACKAGE_ENDPOINT = f"{TORONTO_CKAN_BASE}/package_show"
TORONTO_DATASTORE_ENDPOINT = f"{TORONTO_CKAN_BASE}/datastore_search"
TORONTO_WASTE_PACKAGE = "solid-waste-pickup-schedule"
TORONTO_WASTE_PORTAL = "https://open.toronto.ca/dataset/solid-waste-pickup-schedule/"
TORONTO_WASTE_LAYER = (
    "https://gis.toronto.ca/arcgis/rest/services/cot_geospatial21/FeatureServer/3"
)
TORONTO_WASTE_LAYER_QUERY = f"{TORONTO_WASTE_LAYER}/query"

CALGARY_WASTE_ENDPOINT = "https://data.calgary.ca/resource/jq4t-b745.json"
CALGARY_WASTE_PORTAL = "https://data.calgary.ca/d/jq4t-b745"
CALGARY_WASTE_FIELDS = [
    "address",
    "quadrant",
    "community",
    "commodity",
    "current_season",
    "summer_start",
    "summer_end",
    "winter_start",
    "winter_end",
    "collection_day_summer",
    "collection_day_winter",
    "create_dt_utc",
]

DEFAULTS: dict[str, Any] = {"request_timeout_seconds": 15}

CITY_ALIASES: dict[str, str] = {
    "nyc": "nyc",
    "new-york": "nyc",
    "new-york-city": "nyc",
    "new york": "nyc",
    "new york city": "nyc",
    "toronto": "toronto",
    "tor": "toronto",
    "toronto-on": "toronto",
    "vancouver": "vancouver",
    "van": "vancouver",
    "yvr": "vancouver",
    "vancouver-bc": "vancouver",
    "calgary": "calgary",
    "yyc": "calgary",
    "calgary-ab": "calgary",
}

WEEKDAYS = ("Tuesday", "Wednesday", "Thursday", "Friday")
WEEKDAY_ALIASES: dict[str, str] = {
    "tue": "Tuesday",
    "tues": "Tuesday",
    "tuesday": "Tuesday",
    "wed": "Wednesday",
    "weds": "Wednesday",
    "wednesday": "Wednesday",
    "thu": "Thursday",
    "thur": "Thursday",
    "thurs": "Thursday",
    "thursday": "Thursday",
    "fri": "Friday",
    "friday": "Friday",
}
TORONTO_STREAM_FIELDS: tuple[tuple[str, str], ...] = (
    ("Garbage", "garbage"),
    ("Recycling", "recycling"),
    ("GreenBin", "organics"),
    ("YardWaste", "yard"),
    ("ChristmasTree", "christmas_tree"),
)
TORONTO_DAY_CODES = {"T": "Tuesday", "W": "Wednesday", "R": "Thursday", "F": "Friday"}
CALGARY_COMMODITY_TYPES = {
    "black": "garbage",
    "blue": "recycling",
    "green": "organics",
}
CALGARY_TYPE_ORDER = {"garbage": 0, "recycling": 1, "organics": 2}

Fetcher = Callable[[str, dict[str, str]], Any]


class CityError(RuntimeError):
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


def _is_http_url(value: Any) -> bool:
    text = _clean(value)
    if not text:
        return False
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return False
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)


def _city_key(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"[\s_]+", "-", text)
    text = re.sub(r"-+", "-", text).strip("-")
    return text


def _query_text(value: Any, *, max_len: int = 80) -> str | None:
    text = _clean(value)
    if not text:
        return None
    return text[:max_len]


def _iso_date(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return text


def _normalize_311_record(city: str, raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    if city == "nyc":
        record_id = _clean(raw.get("unique_key"))
        if not record_id:
            return None
        address = _clean(raw.get("incident_address"))
        if not address:
            cross1 = _clean(raw.get("intersection_street_1"))
            cross2 = _clean(raw.get("intersection_street_2"))
            if cross1 and cross2:
                address = f"{cross1} & {cross2}"
            else:
                address = _clean(raw.get("street_name"))
        lat, lon = _coord_pair(raw.get("latitude"), raw.get("longitude"))
        descriptor = _clean(raw.get("descriptor"))
        if descriptor and descriptor.upper() == "N/A":
            descriptor = None
        return {
            "city": "nyc",
            "id": record_id,
            "type": _clean(raw.get("complaint_type")) or "Unknown",
            "descriptor": descriptor,
            "status": _clean(raw.get("status")),
            "created": _clean(raw.get("created_date")),
            "address": address,
            "area": _clean(raw.get("borough")),
            "url": NYC_311_PORTAL,
            "lat": lat,
            "lon": lon,
        }
    record_id = None
    lat, lon = _coord_pair(raw.get("latitude"), raw.get("longitude"))
    return {
        "city": "vancouver",
        "id": record_id,
        "type": _clean(raw.get("service_request_type")) or "Unknown",
        "descriptor": _clean(raw.get("department")),
        "status": _clean(raw.get("status")),
        "created": _clean(raw.get("service_request_open_timestamp")),
        "address": _clean(raw.get("address")),
        "area": _clean(raw.get("local_area")),
        "url": VAN_311_PORTAL,
        "lat": lat,
        "lon": lon,
    }


def _normalize_toronto_area(name: Any) -> dict[str, Any] | None:
    text = _clean(name)
    if not text:
        return None
    match = re.fullmatch(r"(tuesday|wednesday|thursday|friday)\s*([12])", text, re.I)
    if match:
        day: str | None = match.group(1).capitalize()
        zone: str | None = match.group(2)
        collection_type = "residential"
    elif text.lower().startswith("no collection"):
        day = None
        zone = None
        collection_type = "none"
    else:
        day = None
        zone = None
        collection_type = "residential"
    return {
        "city": "toronto",
        "address": None,
        "area": text,
        "day": day,
        "zone": zone,
        "collection_type": collection_type,
        "date": None,
        "source": "City of Toronto ArcGIS FeatureServer cot_geospatial21 layer 3 (Residential Waste Collection Schedule areas)",
    }


def _normalize_toronto_schedule_rows(
    raw_rows: Any, *, resource_name: str
) -> list[dict[str, Any]]:
    if not isinstance(raw_rows, list):
        return []
    out: list[dict[str, Any]] = []
    source = f"City of Toronto Open Data {resource_name} (CKAN datastore)"
    for raw in raw_rows:
        if not isinstance(raw, dict):
            continue
        calendar = _clean(raw.get("Calendar"))
        if not calendar:
            continue
        date_iso = None
        week = _clean(raw.get("WeekStarting"))
        if week:
            for fmt in ("%m/%d/%y", "%Y-%m-%d"):
                try:
                    date_iso = datetime.strptime(week, fmt).date().isoformat()
                    break
                except ValueError:
                    continue
        calendar_day = None
        match = re.match(r"(tuesday|wednesday|thursday|friday)", calendar, re.I)
        if match:
            calendar_day = match.group(1).capitalize()
        for field, collection_type in TORONTO_STREAM_FIELDS:
            cell = _clean(raw.get(field))
            if not cell:
                continue
            code = cell.upper()
            if code in ("0", "-", "N/A"):
                continue
            day = TORONTO_DAY_CODES.get(code, calendar_day)
            out.append(
                {
                    "city": "toronto",
                    "address": None,
                    "area": calendar,
                    "day": day,
                    "collection_type": collection_type,
                    "date": date_iso,
                    "source": source,
                }
            )
    out.sort(
        key=lambda row: (
            row.get("date") or "",
            -next(
                (
                    index
                    for index, pair in enumerate(TORONTO_STREAM_FIELDS)
                    if pair[1] == row["collection_type"]
                ),
                0,
            ),
        ),
        reverse=True,
    )
    return out


def _normalize_calgary_row(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    address = _clean(raw.get("address"))
    community = _clean(raw.get("community"))
    commodity = _clean(raw.get("commodity"))
    if not address and not community:
        return None
    collection_type = CALGARY_COMMODITY_TYPES.get(
        (commodity or "").lower(), (commodity or "unknown").lower()
    )
    season = _clean(raw.get("current_season"))
    season_key = (season or "").upper()
    if season_key == "WINTER":
        day = _clean(raw.get("collection_day_winter")) or _clean(raw.get("collection_day_summer"))
        season_start = _iso_date(raw.get("winter_start"))
        season_end = _iso_date(raw.get("winter_end"))
    else:
        day = _clean(raw.get("collection_day_summer")) or _clean(raw.get("collection_day_winter"))
        season_start = _iso_date(raw.get("summer_start"))
        season_end = _iso_date(raw.get("summer_end"))
    return {
        "city": "calgary",
        "address": address,
        "area": community,
        "community": community,
        "quadrant": _clean(raw.get("quadrant")),
        "collection_type": collection_type,
        "date": None,
        "day": day,
        "season": season,
        "season_start": season_start,
        "season_end": season_end,
        "source": "City of Calgary Open Data (jq4t-b745)",
    }


class CityStore:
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

    def _settings_view(self) -> dict[str, Any]:
        return {"request_timeout_seconds": int(self._timeout())}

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
            except CityError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise CityError(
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
                    raise CityError(
                        f"{source}: response was not valid JSON.",
                        reason="bad_upstream_response",
                    ) from exc
            return payload
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise CityError(f"{source}: response too large.", reason="too_large")
                return json.loads(body.decode("utf-8", "replace"))
        except CityError:
            raise
        except urllib.error.HTTPError as exc:
            raise CityError(f"{source}: HTTP {int(exc.code)}.", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise CityError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise CityError(
                f"{source}: response was not valid JSON.", reason="bad_upstream_response"
            ) from exc

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "city-services",
            "version": VERSION,
            "verified_at": VERIFIED_AT,
            "checked_at": iso_utc(self._clock()),
            "capabilities": {
                "city_311": ["nyc", "vancouver"],
                "city_waste": ["toronto", "calgary"],
                "registered_cities": ["nyc", "toronto", "vancouver", "calgary"],
            },
            "cities": {
                "nyc": {
                    "label": "New York City, NY",
                    "country": "US",
                    "311": {
                        "status": "verified",
                        "dataset": "NYC 311 Service Requests (Socrata erm2-nwe9)",
                        "endpoint": NYC_311_ENDPOINT,
                        "portal_url": NYC_311_PORTAL,
                        "verified_at": VERIFIED_AT,
                        "fields": NYC_311_FIELDS,
                        "notes": (
                            "Live-checked 2027-01-02: newest records were dated 2027-01-01; "
                            "$where/$order/$limit and last-N-days date filtering work keyless."
                        ),
                    },
                    "waste": {
                        "status": "not_covered",
                        "notes": "Residential waste collection is not covered for NYC in this plugin.",
                    },
                },
                "toronto": {
                    "label": "Toronto, ON",
                    "country": "CA",
                    "311": {
                        "status": "unavailable",
                        "dataset": "311-service-requests-customer-initiated",
                        "retired_dataset": "311-open311-api-calls-for-service-requests",
                        "portal_url": "https://open.toronto.ca/dataset/311-service-requests-customer-initiated/",
                        "verified_at": VERIFIED_AT,
                        "notes": (
                            "The named 311-open311-api-calls-for-service-requests dataset is retired "
                            "(2021-12-05) and its CKAN datastore_search returned nothing usable; the "
                            "current 311 dataset publishes annual ZIP resources only (no active "
                            "datastore), so city_311 returns an honest unavailable error for Toronto."
                        ),
                    },
                    "waste": {
                        "status": "verified",
                        "dataset": "solid-waste-pickup-schedule",
                        "resources": "latest active pickup-schedule-YYYY resource via package_show",
                        "areas_layer": TORONTO_WASTE_LAYER,
                        "portal_url": TORONTO_WASTE_PORTAL,
                        "verified_at": VERIFIED_AT,
                        "fields": [
                            "Calendar",
                            "WeekStarting",
                            "GreenBin",
                            "Garbage",
                            "Recycling",
                            "YardWaste",
                            "ChristmasTree",
                        ],
                        "notes": (
                            "Live-checked 2027-01-02: latest active resource was pickup-schedule-2026 "
                            "(418 rows; dates 2026-01-01..2026-12-31; dataset modified 2026-11-23) "
                            "and layer 3 exposed 51 polygons / 9 distinct AREA_NAME labels "
                            "(Tuesday1..Friday2 plus No Collection). Area-level schedule only: no "
                            "address lookup; as of the check date no 2027 resource was published."
                        ),
                    },
                },
                "vancouver": {
                    "label": "Vancouver, BC",
                    "country": "CA",
                    "311": {
                        "status": "verified",
                        "dataset": "3-1-1-service-requests (OpenDataSoft v2.1)",
                        "endpoint": VAN_311_ENDPOINT,
                        "portal_url": VAN_311_PORTAL,
                        "verified_at": VERIFIED_AT,
                        "fields": VAN_311_FIELDS,
                        "notes": (
                            "Live-checked 2027-01-02: 1,361,025 records, modified 2027-01-02; ODSQL "
                            "where=service_request_open_timestamp >= date'YYYY-MM-DD' and "
                            "search(\"text\") both work keyless. The dataset publishes no "
                            "request/case id, so normalized id is null."
                        ),
                    },
                    "waste": {
                        "status": "not_covered",
                        "notes": "Residential waste collection is not covered for Vancouver in this plugin.",
                    },
                },
                "calgary": {
                    "label": "Calgary, AB",
                    "country": "CA",
                    "311": {
                        "status": "not_covered",
                        "notes": "311 service requests are not covered for Calgary in this plugin.",
                    },
                    "waste": {
                        "status": "verified",
                        "dataset": "Waste and Recycling Collection Schedule (Socrata jq4t-b745)",
                        "endpoint": CALGARY_WASTE_ENDPOINT,
                        "portal_url": CALGARY_WASTE_PORTAL,
                        "verified_at": VERIFIED_AT,
                        "fields": CALGARY_WASTE_FIELDS,
                        "notes": (
                            "Live-checked 2027-01-02: commodity counts Black 372,583 / Blue 370,065 / "
                            "Green 370,170; rows updated 2027-01-02. Publishes collection weekday and "
                            "summer/winter season window per address, not calendar dates; address "
                            "and community LIKE filters work keyless."
                        ),
                    },
                },
            },
            "settings": self._settings_view(),
            "notes": [
                "Public municipal feeds can lag, omit updates, or be unavailable; results are informational and not official municipal advice.",
                "Toronto's collection calendar is published by area (Calendar such as Tuesday1), not by address; city_waste never guesses a calendar area for an address.",
                "Calgary's dataset gives a collection weekday and season window, not a per-date schedule; holidays can shift collection days.",
                "Vancouver's 3-1-1 dataset has no request/case id; normalized records use id=null and include the open timestamp, type, address and local area.",
            ],
        }

    # -- city_311 -------------------------------------------------------------

    def records_311(
        self,
        city: Any,
        *,
        query: Any = None,
        days: Any = DEFAULT_DAYS,
        limit: Any = DEFAULT_311_LIMIT,
    ) -> dict[str, Any]:
        raw_city = _clean(city) or ""
        key = _city_key(raw_city)
        if not key:
            raise CityError(
                "city is required. Supported city_311 cities: nyc, vancouver.", reason="invalid_city"
            )
        slug = CITY_ALIASES.get(key)
        if slug == "toronto":
            raise CityError(
                "Toronto 311 is not available through an API: the current dataset "
                "'311-service-requests-customer-initiated' publishes annual ZIP downloads only "
                "(no CKAN datastore), and the older '311-open311-api-calls-for-service-requests' "
                "dataset was retired on 2021-12-05. Dataset: "
                "https://open.toronto.ca/dataset/311-service-requests-customer-initiated/",
                reason="unavailable",
            )
        if slug not in ("nyc", "vancouver"):
            raise CityError(
                f"Unknown city {raw_city!r} for city_311. Supported cities: nyc, vancouver. "
                "(Toronto is registered but its 311 data is download-only.)",
                reason="unknown_city",
            )
        try:
            days_value = max(1, min(int(days), MAX_DAYS))
        except (TypeError, ValueError):
            days_value = DEFAULT_DAYS
        try:
            limit_value = max(1, min(int(limit), MAX_LIMIT))
        except (TypeError, ValueError):
            limit_value = DEFAULT_311_LIMIT
        q = _query_text(query)
        now = datetime.fromtimestamp(self._clock(), tz=UTC)
        since = now - timedelta(days=days_value)

        if slug == "nyc":
            since_text = since.strftime("%Y-%m-%dT%H:%M:%S")
            where = f"created_date >= '{since_text}'"
            if q:
                escaped = q.replace("'", "''").replace("%", "").replace("_", "").replace("\\", "")
                if escaped:
                    where += (
                        f" and (upper(complaint_type) like '%{escaped.upper()}%'"
                        f" or upper(descriptor) like '%{escaped.upper()}%'"
                        f" or upper(incident_address) like '%{escaped.upper()}%'"
                        f" or upper(borough) like '%{escaped.upper()}%')"
                    )
            params = [
                ("$limit", str(limit_value)),
                ("$order", "created_date DESC"),
                ("$where", where),
                ("$select", ",".join(NYC_311_FIELDS)),
            ]
            payload = self._get_json("NYC 311 Socrata", NYC_311_ENDPOINT, params)
            if isinstance(payload, dict):
                if payload.get("error"):
                    error = payload.get("error")
                    detail = error.get("message") if isinstance(error, dict) else error
                    raise CityError(
                        f"NYC 311 Socrata: {_clean(detail) or 'upstream error'}.",
                        reason="upstream_error",
                    )
                raise CityError(
                    "NYC 311 Socrata: unexpected object response (expected a JSON array).",
                    reason="bad_upstream_response",
                )
            if not isinstance(payload, list):
                raise CityError(
                    "NYC 311 Socrata: unexpected response (expected a JSON array).",
                    reason="bad_upstream_response",
                )
            raw_rows = payload
            records = [
                item
                for item in (_normalize_311_record("nyc", raw) for raw in raw_rows)
                if item is not None
            ]
            records = records[:limit_value]
            latest = records[0]["created"] if records else None
            return {
                "ok": True,
                "fetched_at": iso_utc(self._clock()),
                "city": "nyc",
                "label": "New York City, NY",
                "source": "NYC 311 Service Requests (Socrata erm2-nwe9)",
                "days": days_value,
                "since": since_text,
                "query": q,
                "count": len(records),
                "retrieved": len(raw_rows),
                "latest_created": latest,
                "records": records,
                "dataset_url": NYC_311_PORTAL,
                "note": (
                    "NYC 311 complaints from Socrata erm2-nwe9 filtered by created_date >= "
                    f"{since_text}; the newest returned record was created {latest or 'n/a'}. "
                    "Feeds can lag and complaint statuses change; coordinates are rounded to 6 dp."
                ),
            }

        # Vancouver / OpenDataSoft v2.1
        where = f"service_request_open_timestamp >= date'{since:%Y-%m-%d}'"
        if q:
            escaped = q.replace("\\", " ").replace('"', " ")
            if escaped.strip():
                where += f' and search("{escaped.strip()}")'
        params = [
            ("limit", str(limit_value)),
            ("order_by", "service_request_open_timestamp desc"),
            ("where", where),
            ("select", ",".join(VAN_311_FIELDS)),
        ]
        payload = self._get_json("Vancouver 3-1-1 (OpenDataSoft)", VAN_311_ENDPOINT, params)
        if not isinstance(payload, dict):
            raise CityError(
                "Vancouver 3-1-1 (OpenDataSoft): unexpected response.",
                reason="bad_upstream_response",
            )
        if payload.get("error_code") or payload.get("error"):
            raise CityError(
                f"Vancouver 3-1-1 (OpenDataSoft): {_clean(payload.get('message')) or 'upstream error'}.",
                reason="upstream_error",
            )
        raw_rows = payload.get("results")
        if not isinstance(raw_rows, list):
            raise CityError(
                "Vancouver 3-1-1 (OpenDataSoft): response missing results list.",
                reason="bad_upstream_response",
            )
        records = [
            item
            for item in (_normalize_311_record("vancouver", raw) for raw in raw_rows)
            if item is not None
        ]
        records = records[:limit_value]
        latest = records[0]["created"] if records else None
        result: dict[str, Any] = {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "city": "vancouver",
            "label": "Vancouver, BC",
            "source": "Vancouver 3-1-1 Service Requests (OpenDataSoft v2.1 dataset 3-1-1-service-requests)",
            "days": days_value,
            "since": since.strftime("%Y-%m-%d"),
            "query": q,
            "count": len(records),
            "retrieved": len(raw_rows),
            "latest_created": latest,
            "records": records,
            "dataset_url": VAN_311_PORTAL,
            "note": (
                "Vancouver dataset 3-1-1-service-requests selected by service_request_open_timestamp "
                f">= date'{since:%Y-%m-%d}'"
                + (f' and search("{q}")' if q else "")
                + ". The dataset publishes no request/case id, so id is null; department is mapped "
                "to descriptor and local_area to area. Feeds may lag."
            ),
        }
        if isinstance(payload.get("total_count"), int):
            result["total"] = payload["total_count"]
        return result

    # -- city_waste -----------------------------------------------------------

    def _toronto_schedule_meta(self) -> dict[str, Any]:
        payload = self._get_json(
            "City of Toronto Open Data (CKAN package_show)",
            TORONTO_PACKAGE_ENDPOINT,
            [("id", TORONTO_WASTE_PACKAGE)],
        )
        if not isinstance(payload, dict) or not payload.get("success"):
            raise CityError(
                "City of Toronto Open Data: unexpected package_show response.",
                reason="bad_upstream_response",
            )
        package = payload.get("result")
        if not isinstance(package, dict):
            raise CityError(
                "City of Toronto Open Data: package_show result missing.",
                reason="bad_upstream_response",
            )
        candidates: list[tuple[int, str, str]] = []
        for resource in package.get("resources") or []:
            if not isinstance(resource, dict):
                continue
            name = _clean(resource.get("name")) or ""
            match = re.fullmatch(r"pickup-schedule-(\d{4})", name)
            if match and resource.get("datastore_active"):
                resource_id = _clean(resource.get("id"))
                if resource_id:
                    candidates.append((int(match.group(1)), resource_id, name))
        if not candidates:
            raise CityError(
                "City of Toronto Open Data: no active pickup-schedule-YYYY resource found.",
                reason="bad_upstream_response",
            )
        year, resource_id, name = max(candidates)
        return {
            "schedule_year": year,
            "resource_id": resource_id,
            "resource_name": name,
            "dataset_modified": _clean(package.get("metadata_modified")),
        }

    def _toronto_schedule_records(self, meta: dict[str, Any]) -> tuple[list[Any], int | None]:
        payload = self._get_json(
            "City of Toronto Open Data (CKAN datastore_search)",
            TORONTO_DATASTORE_ENDPOINT,
            [("resource_id", str(meta["resource_id"])), ("limit", "1000")],
        )
        if not isinstance(payload, dict) or not payload.get("success"):
            raise CityError(
                "City of Toronto Open Data: unexpected datastore_search response.",
                reason="bad_upstream_response",
            )
        result = payload.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("records"), list):
            raise CityError(
                "City of Toronto Open Data: datastore_search missing records.",
                reason="bad_upstream_response",
            )
        total = result.get("total")
        return result["records"], total if isinstance(total, int) else None

    def _toronto_areas(self) -> list[dict[str, Any]]:
        payload = self._get_json(
            "City of Toronto ArcGIS (FeatureServer layer 3)",
            TORONTO_WASTE_LAYER_QUERY,
            [
                ("where", "1=1"),
                ("returnDistinctValues", "true"),
                ("outFields", "AREA_NAME,AREA_DESC"),
                ("returnGeometry", "false"),
                ("f", "json"),
            ],
        )
        if not isinstance(payload, dict):
            raise CityError(
                "City of Toronto ArcGIS: unexpected response.", reason="bad_upstream_response"
            )
        if payload.get("error"):
            raise CityError(
                f"City of Toronto ArcGIS: {_clean(payload['error'].get('message') if isinstance(payload['error'], dict) else payload['error']) or 'upstream error'}.",
                reason="upstream_error",
            )
        features = payload.get("features")
        if not isinstance(features, list):
            raise CityError(
                "City of Toronto ArcGIS: response missing features list.",
                reason="bad_upstream_response",
            )
        areas: list[dict[str, Any]] = []
        seen: set[str] = set()
        for feature in features:
            if not isinstance(feature, dict):
                continue
            attrs = feature.get("attributes")
            if not isinstance(attrs, dict):
                continue
            item = _normalize_toronto_area(attrs.get("AREA_NAME") or attrs.get("AREA_DESC"))
            if item is None or item["area"].lower() in seen:
                continue
            seen.add(item["area"].lower())
            areas.append(item)
        areas.sort(
            key=lambda row: (
                WEEKDAYS.index(row["day"]) if row.get("day") in WEEKDAYS else len(WEEKDAYS),
                str(row.get("zone") or ""),
                row.get("area") or "",
            )
        )
        return areas

    def _waste_toronto(self, query: Any, limit_value: int) -> dict[str, Any]:
        q = _query_text(query)
        calendar = None
        weekday = None
        if q:
            compact = re.sub(r"[\s_-]+", "", q).lower()
            match = re.fullmatch(r"(tuesday|wednesday|thursday|friday)([12])", compact)
            if match:
                calendar = match.group(1).capitalize() + match.group(2)
            elif compact in WEEKDAY_ALIASES:
                weekday = WEEKDAY_ALIASES[compact]
        if not (calendar or weekday):
            # Area-level fallback: no calendar matched (or no query). No CKAN call needed.
            areas = self._toronto_areas()
            rows = areas[:limit_value]
            if q:
                note = (
                    f"Toronto Open Data publishes residential collection by calendar area "
                    f"(e.g. Tuesday1, Friday2), not by address; {q!r} did not match a calendar "
                    "area, so the area-level schedule from ArcGIS layer 3 is returned. Pass "
                    "query='Tuesday1' for dated schedule rows from the CKAN datastore, or use "
                    "the City map. No address lookup is available; call city_status for the "
                    "latest schedule resource year."
                )
            else:
                note = (
                    "Toronto Open Data publishes residential collection by calendar area "
                    "(e.g. Tuesday1, Friday2), not by address; the area-level schedule from "
                    "ArcGIS layer 3 is returned. Pass query='Tuesday1' for dated schedule rows "
                    "from the CKAN datastore, or use the City map. No address lookup is "
                    "available; call city_status for the latest schedule resource year."
                )
            return {
                "ok": True,
                "fetched_at": iso_utc(self._clock()),
                "city": "toronto",
                "label": "Toronto, ON",
                "source": "City of Toronto ArcGIS FeatureServer cot_geospatial21 layer 3 (area schedule)",
                "mode": "areas",
                "query": q,
                "count": len(rows),
                "retrieved": len(areas),
                "records": rows,
                "dataset_url": TORONTO_WASTE_PORTAL,
                "map_url": TORONTO_WASTE_LAYER,
                "note": note,
            }

        meta = self._toronto_schedule_meta()
        now_year = datetime.fromtimestamp(self._clock(), tz=UTC).year
        year_note = (
            f"Latest active Toronto schedule resource is {meta['resource_name']} "
            f"(schedule year {meta['schedule_year']}, dataset modified "
            f"{meta['dataset_modified'] or 'n/a'})."
        )
        if meta["schedule_year"] < now_year:
            year_note += (
                f" No {now_year} schedule resource had been published as of {VERIFIED_AT}; "
                f"dates below are from the {meta['schedule_year']} schedule."
            )
        raw_rows, total = self._toronto_schedule_records(meta)
        all_rows = _normalize_toronto_schedule_rows(
            raw_rows, resource_name=str(meta["resource_name"])
        )
        if calendar:
            rows = [row for row in all_rows if (row["area"] or "").lower() == calendar.lower()]
            mode = "calendar"
            selection = f"Calendar={calendar}"
        else:
            rows = [
                row
                for row in all_rows
                if (row["area"] or "").lower().startswith((weekday or "").lower())
            ]
            mode = "weekday"
            selection = f"{weekday} collections"
        rows = rows[:limit_value]
        note = (
            f"Toronto residential waste schedule from CKAN datastore resource "
            f"{meta['resource_name']} ({selection}). {year_note} Stream values (T/W/R/F) are "
            "mapped to weekdays; calendar areas are day+zone labels such as Tuesday1. Address "
            "lookup is not available: pass query='Tuesday1' style areas, or use the City map."
        )
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "city": "toronto",
            "label": "Toronto, ON",
            "source": "City of Toronto Open Data (solid-waste-pickup-schedule CKAN datastore)",
            "mode": mode,
            "query": q,
            "count": len(rows),
            "retrieved": len(raw_rows),
            "schedule_rows_normalized": len(all_rows),
            "total": total,
            "schedule": dict(meta),
            "records": rows,
            "dataset_url": TORONTO_WASTE_PORTAL,
            "map_url": TORONTO_WASTE_LAYER,
            "note": note,
        }

    def _waste_calgary(self, query: Any, limit_value: int) -> dict[str, Any]:
        q = _query_text(query)
        if not q:
            raise CityError(
                "Calgary waste lookup needs an address or community query (e.g. "
                "'CANYON MEADOWS' or '12231 CANFIELD RD SW'); the dataset publishes no citywide "
                "area list.",
                reason="query_required",
            )
        escaped = q.replace("'", "''").replace("%", "").replace("_", "").replace("\\", "")
        if not escaped:
            raise CityError(
                "Calgary waste query is empty after removing wildcard characters.", reason="invalid_query"
            )
        where = (
            f"upper(address) like '%{escaped.upper()}%' "
            f"or upper(community) like '%{escaped.upper()}%'"
        )
        params = [
            ("$limit", str(limit_value)),
            ("$order", "address ASC"),
            ("$where", where),
            ("$select", ",".join(CALGARY_WASTE_FIELDS)),
        ]
        payload = self._get_json("Calgary Open Data (Socrata jq4t-b745)", CALGARY_WASTE_ENDPOINT, params)
        if isinstance(payload, dict):
            if payload.get("error"):
                raise CityError(
                    f"Calgary Open Data: {_clean(payload.get('message')) or 'upstream error'}.",
                    reason="upstream_error",
                )
            raise CityError(
                "Calgary Open Data: unexpected object response (expected a JSON array).",
                reason="bad_upstream_response",
            )
        if not isinstance(payload, list):
            raise CityError(
                "Calgary Open Data: unexpected response (expected a JSON array).",
                reason="bad_upstream_response",
            )
        rows = [
            item for item in (_normalize_calgary_row(raw) for raw in payload) if item is not None
        ]
        rows.sort(
            key=lambda row: (
                str(row.get("address") or ""),
                CALGARY_TYPE_ORDER.get(str(row.get("collection_type")), 9),
            )
        )
        rows = rows[:limit_value]
        latest_build = None
        for raw in payload:
            if isinstance(raw, dict) and _clean(raw.get("create_dt_utc")):
                latest_build = _clean(raw.get("create_dt_utc"))
                break
        note = (
            f"Calgary jq4t-b745 rows matching address/community {q!r} "
            f"(upper(address/community) LIKE). Calgary publishes a collection weekday and "
            "summer/winter season window per address, not calendar dates (date is null); "
            "collection days can shift around holidays — confirm with the City of Calgary "
            "collection calendar."
        )
        if latest_build:
            note += f" Dataset build timestamp on the returned rows: {latest_build}."
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "city": "calgary",
            "label": "Calgary, AB",
            "source": "City of Calgary Open Data (Socrata jq4t-b745)",
            "query": q,
            "count": len(rows),
            "retrieved": len(payload),
            "records": rows,
            "dataset_url": CALGARY_WASTE_PORTAL,
            "note": note,
        }

    def waste(
        self, city: Any, *, query: Any = None, limit: Any = DEFAULT_WASTE_LIMIT
    ) -> dict[str, Any]:
        raw_city = _clean(city) or ""
        key = _city_key(raw_city)
        if not key:
            raise CityError(
                "city is required. Supported city_waste cities: toronto, calgary.",
                reason="invalid_city",
            )
        slug = CITY_ALIASES.get(key)
        if slug not in ("toronto", "calgary"):
            raise CityError(
                f"Unknown city {raw_city!r} for city_waste. Supported cities: toronto, calgary.",
                reason="unknown_city",
            )
        try:
            limit_value = max(1, min(int(limit), MAX_LIMIT))
        except (TypeError, ValueError):
            limit_value = DEFAULT_WASTE_LIMIT
        if slug == "toronto":
            return self._waste_toronto(query, limit_value)
        return self._waste_calgary(query, limit_value)
