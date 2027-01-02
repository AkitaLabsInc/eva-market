"""Surface water-quality stations and sample results for the water-quality-desk plugin.

All requests go to the keyless public HTTPS Water Quality Portal (WQP) at
https://www.waterqualitydata.us (verified live 2027-01-02):

- ``/data/Station/search`` with ``bBox=west,south,east,north&mimeType=geojson&zip=no``
  returns a GeoJSON ``FeatureCollection`` of monitoring stations (coordinates in
  ``geometry.coordinates`` as ``[lon, lat]``; identifiers/names in ``properties``).
  WQP retired JSON data downloads: ``mimeType=json`` answers HTTP 406 on both the
  Station and Result services.
- ``/data/Result/search`` with ``siteid=...&mimeType=csv&zip=no&sorted=no`` returns a
  63-column CSV (one row per sample result; ``ActivityStartDate`` is ISO ``YYYY-MM-DD``
  even though query date filters are ``MM-DD-YYYY``).
- Legacy WQP serves WQX 2.2 profiles and does not include USGS data added after
  2024-03-11; the WQX 3.0 beta lives at https://waterqualitydata.us/beta/.

Radius searches convert ``lat/lon/radius_m`` to an approximate WQP bounding box, then
filter stations with a Haversine distance so the radius is accurate. The store accepts
an injected ``fetcher(url, headers)`` returning text (or bytes/payload) so offline tests
never touch the network.
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = (
    "EvaWaterQualityDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
)
MAX_BODY_BYTES = 8 * 1024 * 1024
VERIFIED_AT = "2027-01-02"

WQP_BASE = "https://www.waterqualitydata.us"
WQP_HOME = f"{WQP_BASE}/"
WQP_DOCS = f"{WQP_BASE}/webservices_documentation/"
WQP_BETA = "https://waterqualitydata.us/beta/"
WQP_CODES = f"{WQP_BASE}/Codes/characteristicname"
STATION_ENDPOINT = f"{WQP_BASE}/data/Station/search"
RESULT_ENDPOINT = f"{WQP_BASE}/data/Result/search"
USGS_OGC_COLLECTIONS = "https://api.waterdata.usgs.gov/ogcapi/v0/collections"
SOURCE_NAME = "Water Quality Portal (WQP)"
ATTR_URL = "https://www.waterqualitydata.us/"

DEFAULT_TIMEOUT = 45
DEFAULT_RADIUS_M = 5000
MAX_RADIUS_M = 25000
DEFAULT_LIMIT = 10
MAX_LIMIT = 25
MAX_SEARCH_SITES_FOR_RESULTS = 3
EARTH_RADIUS_M = 6371008.8

DEFAULTS: dict[str, Any] = {"request_timeout_seconds": DEFAULT_TIMEOUT}

CAVEATS = [
    (
        "WQP aggregates USGS, EPA and 400+ state, tribal and local organizations. "
        "Volunteer and agency data are often unscreened and not uniformly quality-assured; "
        "read result_status, qualifier and detection_condition before drawing conclusions."
    ),
    (
        "Sampling dates vary widely and can be decades old; always report the sample date "
        "and never present historical results as current conditions."
    ),
    (
        "This is not a drinking-water compliance tool. Official EPA, state and local "
        "drinking-water advisories and beach/water-contact notices always prevail."
    ),
    (
        "Values and units are exactly as reported by the contributor. A missing value may "
        "mean 'Not Detected' or 'Present Below Quantification Limit' (see detection_condition); "
        "qualified values can include '<' or '>' markers in the reported string."
    ),
    (
        "Station coordinates are as reported by the contributor; radius searches use a "
        "Haversine distance on those coordinates. Stations without valid geometry are skipped."
    ),
    (
        "Legacy WQP serves WQX 2.2 profiles and does not include USGS data added after "
        "2024-03-11; newer USGS data sits behind the WQX 3.0 beta at waterqualitydata.us/beta/."
    ),
    (
        "WQP responses can be slow or large; requests use a 45 s default timeout and an "
        "8 MiB body cap. Narrow the radius, add a characteristic or add dates if a query "
        "returns too_large."
    ),
    (
        "No API key is required and no SLA is published; avoid hammering the service and "
        "keep bounding boxes small."
    ),
]

DISCLAIMERS = [
    "WQP results are reported sample data, often unscreened volunteer/agency data, not a compliance determination or current-condition guarantee.",
    "Official drinking-water, beach and water-contact advisories always prevail over this data.",
    "Legacy WQP excludes USGS data added after 2024-03-11; do not treat a missing result as proof that no sample exists.",
]

Fetcher = Callable[[str, dict[str, str]], Any]

_SITE_RE = re.compile(r"^[A-Za-z0-9_.:+-]{1,120}$")
_REQUIRED_RESULT_COLUMNS = (
    "MonitoringLocationIdentifier",
    "ActivityStartDate",
    "CharacteristicName",
    "ResultMeasureValue",
    "ResultMeasure/MeasureUnitCode",
)


class WQError(RuntimeError):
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
    if isinstance(value, bool) or value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        number = int(text)
    except (TypeError, ValueError):
        try:
            number = int(float(text))
        except (TypeError, ValueError):
            return None
    return number if number >= 0 else None


def _is_http_url(value: Any) -> bool:
    text = _clean(value)
    if not text:
        return False
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return False
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)


def _is_wqp_url(value: Any) -> bool:
    text = _clean(value)
    if not text:
        return False
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return False
    return parsed.scheme == "https" and parsed.hostname in (
        "waterqualitydata.us",
        "www.waterqualitydata.us",
    )


def _provider_url(provider: Any, organization: Any, site_id: Any) -> str | None:
    prov = _clean(provider)
    org = _clean(organization)
    site = _clean(site_id)
    if not (prov and org and site):
        return None
    return (
        f"{WQP_BASE}/provider/{urllib.parse.quote(prov, safe='')}/"
        f"{urllib.parse.quote(org, safe='')}/{urllib.parse.quote(site, safe='')}/"
    )


def _validate_site_id(value: Any) -> str:
    text = _clean(value)
    if not text:
        raise WQError(
            "site_id is required: pass an exact WQP MonitoringLocationIdentifier "
            "(e.g. USGS-01647595) from wq_stations or wq_search.",
            reason="invalid_site_id",
        )
    if not _SITE_RE.fullmatch(text):
        raise WQError(
            f"Invalid site_id {text!r}: use the exact WQP site identifier (letters, "
            "digits, '_', '-', '.', ':', '+' only; e.g. USGS-01647595).",
            reason="invalid_site_id",
        )
    return text


def _validate_characteristic(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    if len(text) > 120:
        raise WQError(
            "characteristic must be at most 120 characters (e.g. 'Escherichia coli', "
            "'Nitrate', 'pH').",
            reason="invalid_characteristic",
        )
    return text


def _parse_date(value: Any, field: str) -> date | None:
    text = _clean(value)
    if not text:
        return None
    try:
        if len(text) != 10:
            raise ValueError
        return date.fromisoformat(text)
    except ValueError:
        raise WQError(
            f"Invalid {field} {text!r}: use YYYY-MM-DD (e.g. 2020-01-01).",
            reason="invalid_date",
        ) from None


def _wqp_date(value: date) -> str:
    """WQP query date filters are MM-DD-YYYY."""
    return f"{value.month:02d}-{value.day:02d}-{value.year:04d}"


def _validate_location(lat: Any, lon: Any, radius_m: Any) -> tuple[float, float, float | int]:
    lat_value = _num(lat)
    lon_value = _num(lon)
    radius_value = _num(radius_m)
    if lat_value is None or lon_value is None or radius_value is None:
        raise WQError(
            "lat, lon and radius_m must be numbers (lat -90..90, lon -180..180, "
            "radius_m 1-25000).",
            reason="invalid_location",
        )
    if not -90.0 <= lat_value <= 90.0:
        raise WQError("lat must be within -90..90.", reason="invalid_location")
    if not -180.0 <= lon_value <= 180.0:
        raise WQError("lon must be within -180..180.", reason="invalid_location")
    if not 1.0 <= radius_value <= float(MAX_RADIUS_M):
        raise WQError(
            f"radius_m must be within 1..{MAX_RADIUS_M} metres.", reason="invalid_location"
        )
    radius_out: float | int = (
        int(radius_value) if float(radius_value).is_integer() else radius_value
    )
    return lat_value, lon_value, radius_out


def _limit_value(limit: Any, default: int = DEFAULT_LIMIT) -> int:
    try:
        number = int(limit)
    except (TypeError, ValueError):
        return default
    return max(1, min(number, MAX_LIMIT))


def _bbox(lat: float, lon: float, radius_m: float) -> tuple[float, float, float, float]:
    """Approximate bounding box (west, south, east, north) for a radius around a point."""
    dlat = radius_m / 111320.0
    cos_lat = max(math.cos(math.radians(lat)), 1e-6)
    dlon = radius_m / (111320.0 * cos_lat)
    west = max(-180.0, lon - dlon)
    east = min(180.0, lon + dlon)
    south = max(-90.0, lat - dlat)
    north = min(90.0, lat + dlat)
    return round(west, 6), round(south, 6), round(east, 6), round(north, 6)


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def _normalize_station(feature: Any) -> dict[str, Any] | None:
    if not isinstance(feature, dict):
        return None
    props = feature.get("properties")
    if not isinstance(props, dict):
        return None
    site_id = _clean(props.get("MonitoringLocationIdentifier"))
    if not site_id:
        return None
    geometry = feature.get("geometry")
    if not isinstance(geometry, dict):
        return None
    coords = geometry.get("coordinates")
    if not isinstance(coords, (list, tuple)) or len(coords) < 2:
        return None
    lon = _num(coords[0])
    lat = _num(coords[1])
    if lat is None or lon is None:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    provider = _clean(props.get("ProviderName"))
    organization = _clean(props.get("OrganizationIdentifier"))
    site_url = _clean(props.get("siteUrl"))
    if not _is_wqp_url(site_url):
        site_url = _provider_url(provider, organization, site_id)
    return {
        "site_id": site_id,
        "name": _clean(props.get("MonitoringLocationName")) or site_id,
        "organization": organization,
        "organization_name": _clean(props.get("OrganizationFormalName")),
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "county": _clean(props.get("CountyName")),
        "state": _clean(props.get("StateName")),
        "url": site_url if _is_http_url(site_url) else None,
        "type": _clean(props.get("MonitoringLocationTypeName")),
        "provider": provider,
        "result_count": _int_or_none(props.get("resultCount")),
        "activity_count": _int_or_none(props.get("activityCount")),
    }


def _parse_result_csv(text: str) -> list[dict[str, Any]]:
    if not text or not text.strip():
        raise WQError("WQP: result response was empty.", reason="bad_upstream_response")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    fields = reader.fieldnames or []
    missing = [column for column in _REQUIRED_RESULT_COLUMNS if column not in fields]
    if missing:
        raise WQError(
            "WQP: result CSV is missing expected columns "
            f"({', '.join(missing)}).",
            reason="bad_upstream_response",
        )
    rows: list[dict[str, Any]] = []
    for raw in reader:
        if not isinstance(raw, dict):
            continue
        site_id = _clean(raw.get("MonitoringLocationIdentifier"))
        characteristic = _clean(raw.get("CharacteristicName"))
        if not site_id or not characteristic:
            continue
        date_text = _clean(raw.get("ActivityStartDate"))
        sample_date = date_text[:10] if date_text and len(date_text) >= 10 else date_text
        provider = _clean(raw.get("ProviderName"))
        organization = _clean(raw.get("OrganizationIdentifier"))
        rows.append(
            {
                "site_id": site_id,
                "date": sample_date,
                "characteristic": characteristic,
                "value": _clean(raw.get("ResultMeasureValue")),
                "unit": _clean(raw.get("ResultMeasure/MeasureUnitCode")),
                "result_status": _clean(raw.get("ResultStatusIdentifier")),
                "organization": organization,
                "provider": provider,
                "fraction": _clean(raw.get("ResultSampleFractionText")),
                "media": _clean(raw.get("ActivityMediaName")),
                "activity_type": _clean(raw.get("ActivityTypeCode")),
                "detection_condition": _clean(raw.get("ResultDetectionConditionText")),
                "qualifier": _clean(raw.get("MeasureQualifierCode")),
                "url": _provider_url(provider, organization, site_id),
            }
        )
    return rows


def _sort_results(rows: list[dict[str, Any]]) -> None:
    rows.sort(
        key=lambda item: (
            str(item.get("date") or ""),
            str(item.get("site_id") or ""),
            str(item.get("characteristic") or ""),
        ),
        reverse=True,
    )


class WaterQualityStore:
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
        raw = self._settings.get("request_timeout_seconds", DEFAULT_TIMEOUT)
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = DEFAULT_TIMEOUT
        return float(max(5, min(120, value)))

    def _settings_view(self) -> dict[str, Any]:
        return {"request_timeout_seconds": int(self._timeout())}

    # -- HTTP -----------------------------------------------------------------

    def _request_text(
        self,
        source: str,
        url: str,
        params: list[tuple[str, str]] | None = None,
        *,
        accept: str = "application/json",
    ) -> str:
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        headers = {"User-Agent": USER_AGENT, "Accept": accept}
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, headers)
            except WQError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise WQError(
                    f"{source}: request failed ({type(exc).__name__}).", reason="network"
                ) from exc
            if isinstance(payload, (bytes, bytearray)):
                return bytes(payload).decode("utf-8-sig", "replace")
            if isinstance(payload, str):
                return payload
            return json.dumps(payload, ensure_ascii=False)
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise WQError(
                        f"{source}: response too large (over {MAX_BODY_BYTES // (1024 * 1024)} "
                        "MiB); narrow the radius or add characteristic/date filters.",
                        reason="too_large",
                    )
                return body.decode("utf-8-sig", "replace")
        except WQError:
            raise
        except urllib.error.HTTPError as exc:
            raise WQError(f"{source}: HTTP {int(exc.code)}.", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise WQError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc

    def _get_json(
        self,
        source: str,
        url: str,
        params: list[tuple[str, str]] | None = None,
        *,
        accept: str = "application/json",
    ) -> Any:
        text = self._request_text(source, url, params, accept=accept)
        try:
            return json.loads(text)
        except (ValueError, TypeError) as exc:
            raise WQError(
                f"{source}: response was not valid JSON.",
                reason="bad_upstream_response",
            ) from exc

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "water-quality-desk",
            "version": VERSION,
            "verified_at": VERIFIED_AT,
            "checked_at": iso_utc(self._clock()),
            "coverage": (
                "United States: EPA and USGS Water Quality Portal contributors (400+ "
                "state, tribal and local organizations). Coverage varies by location and "
                "does not include every waterbody."
            ),
            "sources": {
                "wqp": {
                    "label": "EPA/USGS Water Quality Portal (WQP)",
                    "coverage": "United States (EPA, USGS and contributing agencies)",
                    "status": "verified",
                    "endpoint": WQP_BASE,
                    "docs": WQP_DOCS,
                    "verified_at": VERIFIED_AT,
                    "endpoints": {
                        "station": STATION_ENDPOINT,
                        "result": RESULT_ENDPOINT,
                        "codes": WQP_CODES,
                    },
                    "formats": {
                        "station": "mimeType=geojson&zip=no (GeoJSON FeatureCollection)",
                        "result": "mimeType=csv&zip=no&sorted=no (63-column CSV)",
                        "json": "retired: mimeType=json returns HTTP 406 (verified 2027-01-02)",
                    },
                    "notes": (
                        "Live-checked 2027-01-02: WQP JSON downloads are retired (mimeType=json "
                        "-> HTTP 406 on Station and Result). Station/search with bBox="
                        "-77.08,38.86,-77.00,38.93&mimeType=geojson&zip=no returned HTTP 200 "
                        "application/vnd.geo+json (284 features; 30 when characteristicName="
                        "Nitrate). Result/search with siteid=USGS-01647595&characteristicName="
                        "Nitrate&mimeType=csv&zip=no&startDateLo=01-01-2020&startDateHi=12-31-2020 "
                        "returned HTTP 200 text/csv (63 columns). Query result dates are "
                        "MM-DD-YYYY while ActivityStartDate values in the CSV are YYYY-MM-DD. "
                        "/webservices_documentation/ is the current guide (/webservices 404). "
                        "Legacy WQP serves WQX 2.2 profiles and omits USGS data added after "
                        "2024-03-11; WQX 3.0 beta is at https://waterqualitydata.us/beta/."
                    ),
                },
                "usgs_ogc": {
                    "label": "USGS Water Data OGC API (ogcapi v0/v1)",
                    "coverage": "United States (continuous/daily streamflow, field measurements, monitoring locations)",
                    "status": "not_used",
                    "endpoint": USGS_OGC_COLLECTIONS,
                    "verified_at": VERIFIED_AT,
                    "notes": (
                        "Live-checked 2027-01-02: 40 collections (latest-continuous, daily, "
                        "field-measurements, monitoring-locations, ...), none offering discrete "
                        "water-quality chemistry sample results; WQP is used instead."
                    ),
                },
                "wqx3_beta": {
                    "label": "WQP WQX 3.0 beta",
                    "coverage": "Newer USGS data added since 2024-03-11",
                    "status": "link_only",
                    "url": WQP_BETA,
                    "verified_at": VERIFIED_AT,
                    "notes": (
                        "The beta site is the new WQX 3.0 profile; this plugin targets the "
                        "legacy WQX 2.2 web services that were live-verified on the check date."
                    ),
                },
            },
            "limits": {
                "radius_m_max": MAX_RADIUS_M,
                "radius_m_default": DEFAULT_RADIUS_M,
                "limit_max": MAX_LIMIT,
                "limit_default": DEFAULT_LIMIT,
                "request_timeout_seconds": int(self._timeout()),
                "max_body_bytes": MAX_BODY_BYTES,
                "search_sites_used_for_results": MAX_SEARCH_SITES_FOR_RESULTS,
            },
            "settings": self._settings_view(),
            "caveats": list(CAVEATS),
            "disclaimers": list(DISCLAIMERS),
            "notes": list(CAVEATS),
        }

    # -- stations -------------------------------------------------------------

    def _station_search(
        self,
        *,
        lat: Any,
        lon: Any,
        radius_m: Any,
        characteristic: Any,
        limit: Any,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        lat_value, lon_value, radius_value = _validate_location(lat, lon, radius_m)
        characteristic_value = _validate_characteristic(characteristic)
        limit_value = _limit_value(limit)
        west, south, east, north = _bbox(lat_value, lon_value, float(radius_value))
        params = [
            ("bBox", f"{west:.6f},{south:.6f},{east:.6f},{north:.6f}"),
            ("mimeType", "geojson"),
            ("zip", "no"),
        ]
        if characteristic_value:
            params.append(("characteristicName", characteristic_value))
        payload = self._get_json(
            "WQP",
            STATION_ENDPOINT,
            params,
            accept="application/geo+json, application/json",
        )
        if not isinstance(payload, dict):
            raise WQError(
                "WQP: station response was not a GeoJSON FeatureCollection.",
                reason="bad_upstream_response",
            )
        features = payload.get("features")
        if not isinstance(features, list):
            raise WQError(
                "WQP: station response is missing a features list.",
                reason="bad_upstream_response",
            )
        seen: set[str] = set()
        in_radius: list[dict[str, Any]] = []
        for feature in features:
            item = _normalize_station(feature)
            if item is None:
                continue
            site_id = item["site_id"]
            if site_id in seen:
                continue
            distance = _haversine_m(lat_value, lon_value, item["lat"], item["lon"])
            if distance > float(radius_value) + 0.5:
                continue
            seen.add(site_id)
            item["distance_km"] = round(distance / 1000.0, 2)
            in_radius.append(item)
        in_radius.sort(key=lambda item: (item.get("distance_km", 0.0), item["site_id"]))
        total = len(in_radius)
        meta = {
            "lat": lat_value,
            "lon": lon_value,
            "radius_m": radius_value,
            "characteristic": characteristic_value,
            "limit": limit_value,
            "bbox": [west, south, east, north],
            "retrieved": len(features),
            "total_in_radius": total,
            "truncated": total > limit_value,
        }
        return in_radius[:limit_value], meta

    def stations(
        self,
        *,
        lat: Any,
        lon: Any,
        radius_m: Any = DEFAULT_RADIUS_M,
        characteristic: Any = None,
        limit: Any = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        stations, meta = self._station_search(
            lat=lat,
            lon=lon,
            radius_m=radius_m,
            characteristic=characteristic,
            limit=limit,
        )
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": SOURCE_NAME,
            "query": {
                "lat": meta["lat"],
                "lon": meta["lon"],
                "radius_m": meta["radius_m"],
                "characteristic": meta["characteristic"],
                "bbox": meta["bbox"],
                "limit": meta["limit"],
            },
            "count": len(stations),
            "retrieved": meta["retrieved"],
            "total_in_radius": meta["total_in_radius"],
            "truncated": meta["truncated"],
            "stations": stations,
            "note": (
                "Monitoring stations from the WQP Station/search GeoJSON service within "
                f"the {meta['radius_m']} m radius, nearest first. Coordinates are as "
                "reported by contributors; result_count/activity_count are WQP's counts "
                "and may include unscreened volunteer or agency records. Legacy WQP omits "
                "USGS data added after 2024-03-11; not a drinking-water compliance source — "
                "official advisories prevail."
            ),
        }

    # -- results --------------------------------------------------------------

    def _result_search(
        self,
        site_ids: list[str],
        *,
        characteristic: Any,
        start_date: Any,
        end_date: Any,
        limit: Any,
    ) -> dict[str, Any]:
        if not site_ids:
            raise WQError("At least one site_id is required.", reason="invalid_site_id")
        characteristic_value = _validate_characteristic(characteristic)
        start = _parse_date(start_date, "start_date")
        end = _parse_date(end_date, "end_date")
        if start and end and start > end:
            raise WQError(
                "start_date must be on or before end_date.", reason="invalid_date"
            )
        limit_value = _limit_value(limit)
        params = [
            ("siteid", ";".join(site_ids)),
            ("mimeType", "csv"),
            ("zip", "no"),
            ("sorted", "no"),
        ]
        if characteristic_value:
            params.append(("characteristicName", characteristic_value))
        if start:
            params.append(("startDateLo", _wqp_date(start)))
        if end:
            params.append(("startDateHi", _wqp_date(end)))
        text = self._request_text(
            "WQP", RESULT_ENDPOINT, params, accept="text/csv"
        )
        rows = _parse_result_csv(text)
        _sort_results(rows)
        total = len(rows)
        return {
            "results": rows[:limit_value],
            "retrieved": total,
            "truncated": total > limit_value,
            "query": {
                "site_ids": site_ids,
                "characteristic": characteristic_value,
                "start_date": start.isoformat() if start else None,
                "end_date": end.isoformat() if end else None,
                "limit": limit_value,
            },
            "note": (
                "Sample results from WQP Result/search (legacy WQX 2.2 CSV), newest first. "
                "Values and units are as reported; check result_status, qualifier and "
                "detection_condition (a null value often means not detected or below the "
                "quantification limit). Sampling dates vary and may be historical; this is "
                "not a drinking-water compliance determination — official advisories prevail."
            ),
        }

    def results(
        self,
        *,
        site_id: Any,
        characteristic: Any = None,
        start_date: Any = None,
        end_date: Any = None,
        limit: Any = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        clean_site = _validate_site_id(site_id)
        payload = self._result_search(
            [clean_site],
            characteristic=characteristic,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
        )
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": SOURCE_NAME,
            "site_id": clean_site,
            "query": payload["query"],
            "count": len(payload["results"]),
            "retrieved": payload["retrieved"],
            "truncated": payload["truncated"],
            "results": payload["results"],
            "note": payload["note"],
        }

    # -- combined search ------------------------------------------------------

    def search(
        self,
        *,
        lat: Any,
        lon: Any,
        radius_m: Any = DEFAULT_RADIUS_M,
        characteristic: Any = None,
        limit: Any = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        stations, meta = self._station_search(
            lat=lat,
            lon=lon,
            radius_m=radius_m,
            characteristic=characteristic,
            limit=limit,
        )
        result_rows: list[dict[str, Any]] = []
        result_query: dict[str, Any] | None = None
        result_retrieved = 0
        result_truncated = False
        result_error: str | None = None
        if meta["characteristic"] and stations:
            site_ids = [
                station["site_id"]
                for station in stations[:MAX_SEARCH_SITES_FOR_RESULTS]
            ]
            try:
                payload = self._result_search(
                    site_ids,
                    characteristic=meta["characteristic"],
                    start_date=None,
                    end_date=None,
                    limit=meta["limit"],
                )
                result_rows = payload["results"]
                result_query = payload["query"]
                result_retrieved = payload["retrieved"]
                result_truncated = payload["truncated"]
            except WQError as exc:
                result_error = str(exc)
        result: dict[str, Any] = {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": SOURCE_NAME,
            "query": {
                "lat": meta["lat"],
                "lon": meta["lon"],
                "radius_m": meta["radius_m"],
                "characteristic": meta["characteristic"],
                "bbox": meta["bbox"],
                "limit": meta["limit"],
            },
            "station_count": len(stations),
            "retrieved": meta["retrieved"],
            "total_in_radius": meta["total_in_radius"],
            "truncated": meta["truncated"],
            "stations": stations,
            "result_count": len(result_rows),
            "result_retrieved": result_retrieved,
            "result_truncated": result_truncated,
            "results": result_rows,
            "note": "",
        }
        if result_query is not None:
            result["result_query"] = result_query
        if result_error is not None:
            result["result_error"] = result_error
        if not meta["characteristic"]:
            note = (
                "Station search only: pass a characteristic (e.g. 'Escherichia coli', "
                "'Nitrate', 'pH') to also fetch recent matching sample results for the "
                "nearest stations (up to "
                f"{MAX_SEARCH_SITES_FOR_RESULTS}). Stations are nearest first; WQP data "
                "may be unscreened volunteer/agency data and is not a drinking-water "
                "compliance determination — official advisories prevail."
            )
        elif result_error is not None:
            note = (
                "Stations found, but the matching result query failed; call wq_results "
                "with an exact site_id (and narrow dates/characteristic) to retry. "
                "WQP data may be unscreened volunteer/agency data; official advisories prevail."
            )
        elif not stations:
            note = (
                f"No WQP stations with characteristic {meta['characteristic']!r} were "
                f"found within {meta['radius_m']} m. Try a wider radius or a different "
                "characteristic name (WQP names are specific, e.g. 'Escherichia coli' vs "
                "'E. coli'). Official advisories prevail."
            )
        elif not result_rows:
            note = (
                f"Found {len(stations)} station(s) within {meta['radius_m']} m, but the "
                f"nearest {min(len(stations), MAX_SEARCH_SITES_FOR_RESULTS)} returned no "
                f"{meta['characteristic']!r} sample results (the station may only have "
                "other characteristics or older records in another WQX profile). Try "
                "wq_results with an exact site_id and a date range, and verify the exact "
                "WQP characteristic name (e.g. 'Escherichia coli'). WQP data may be "
                "unscreened volunteer/agency data; official advisories prevail."
            )
        else:
            note = (
                f"Nearest {len(stations)} station(s) and up to {meta['limit']} recent "
                f"{meta['characteristic']!r} result(s) from the nearest "
                f"{min(len(stations), MAX_SEARCH_SITES_FOR_RESULTS)} station(s), newest "
                "first. Values/units are as reported; check result_status, qualifier and "
                "detection_condition. Sampling dates vary; WQP data may be unscreened "
                "volunteer/agency data and is not a drinking-water compliance "
                "determination — official advisories prevail."
            )
        result["note"] = note
        return result
