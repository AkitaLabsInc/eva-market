"""OpenChargeMap EV charging station lookup for the charge-map plugin.

Source: OpenChargeMap API v3.1 (https://api.openchargemap.io/v3). Verified 2027-01-02:

- ``GET /v3/poi/`` without a key returns HTTP 403 ("You must specify an API key using the
  key query parameter or x-api-key header.").
- ``GET /v3/poi/`` with an invalid key returns HTTP 403 ("Invalid API key.").
- The current OpenAPI spec (openchargemap/ocm-docs) documents ``/poi`` and
  ``/referencedata`` only; single-POI lookup uses the documented ``chargepointid`` filter
  on ``/poi``. ``/v3/poi/{id}`` is not listed in that spec.
- User-contributed data is CC BY 4.0; imported Data Provider data keeps the provider's
  licence. Data Provider attribution and licence terms must be shown to end users.

The store accepts an injected ``fetcher(url, headers)`` returning decoded JSON so tests
never touch the network. Production uses stdlib ``urllib`` with a timeout, a descriptive
User-Agent and ``urllib.parse.urlencode``. The API key is sent only to
api.openchargemap.io as the ``key`` query parameter and is redacted from every error
message; results never include it.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

USER_AGENT = "EvaChargeMap/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
CLIENT_ID = "eva-charge-map"
API_BASE = "https://api.openchargemap.io/v3"
POI_URL = f"{API_BASE}/poi/"
POI_PAGE_URL = "https://openchargemap.org/site/poi/details/"
KEY_ENV = "OPENCHARGEMAP_API_KEY"
KEY_SETTING = "openchargemap_api_key"

MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_RADIUS_KM = 100.0
MIN_RADIUS_KM = 0.1
DEFAULT_RADIUS_KM = 25.0
MAX_NEARBY_LIMIT = 25
MAX_RESULTS_MAX = 50
DEFAULT_MAX_RESULTS = 25
DEFAULT_TIMEOUT_SECONDS = 15
MAX_CONNECTOR_CODES = 10
MAX_CONNECTOR_LENGTH = 64
MILES_TO_KM = 1.609344

DEFAULTS: dict[str, Any] = {
    "openchargemap_api_key": "",
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
    "max_results": DEFAULT_MAX_RESULTS,
}

ATTRIBUTION = (
    "Data © Open Charge Map contributors and their data providers. User-contributed "
    "data is CC BY 4.0; imported provider data keeps each Data Provider's licence. "
    "Show Data Provider attribution and licence terms to end users; see each "
    "station's source_url."
)
NEARBY_NOTE = (
    "OpenChargeMap is crowd-sourced and may be incomplete or stale. Confirm live "
    "availability, pricing and access in the operator's app before relying on it. "
    "Compact results carry operator/connector IDs instead of names where names are "
    "not included; connector-name filters request expanded records."
)
DETAIL_NOTE = (
    "OpenChargeMap is crowd-sourced and may be stale. Confirm live availability, "
    "pricing and access with the operator before relying on it."
)

_CODE_TEXT_RE = re.compile(r"^[\d,\s]+$")
_KEY_QUERY_RE = re.compile(r"([?&]key=)[^&\s'\"<>]+", re.IGNORECASE)

Fetcher = Callable[[str, dict[str, str]], Any]


class ChargeError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def redact(text: Any, key: str = "") -> str:
    """Strip the API key and any key= query parameter from text shown to users."""
    out = str(text)
    if key:
        out = out.replace(key, "[redacted]")
    return _KEY_QUERY_RE.sub(r"\1[redacted]", out)


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def _int(value: Any) -> int | None:
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _first_text(*values: Any) -> str | None:
    for value in values:
        text = _clean(value)
        if text:
            return text
    return None


def _first_int(*values: Any) -> int | None:
    for value in values:
        number = _int(value)
        if number is not None:
            return number
    return None


class ChargeStore:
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

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw = _num(self._setting(key))
        if raw is None or not float(raw).is_integer() or isinstance(self._setting(key), bool):
            value = default
        else:
            value = int(raw)
        return max(low, min(high, value))

    def _timeout_seconds(self) -> float:
        return float(
            self._int_setting("request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS, 1, 120)
        )

    def _max_results(self) -> int:
        return self._int_setting("max_results", DEFAULT_MAX_RESULTS, 1, MAX_RESULTS_MAX)

    def _api_key_info(self) -> tuple[str, str]:
        """Return ``(key, source)`` without ever exposing the key in status output."""
        setting = str(self._setting(KEY_SETTING) or "").strip()
        if setting:
            return setting, "settings"
        try:
            env = str(os.environ.get(KEY_ENV) or "").strip()
        except Exception:
            env = ""
        if env:
            return env, "env"
        return "", "none"

    def _require_key(self) -> str:
        key, _source = self._api_key_info()
        if not key:
            raise ChargeError(
                "OpenChargeMap API key not configured (set "
                f"{KEY_SETTING} in plugin settings or {KEY_ENV}; free key: "
                "https://openchargemap.org/profile/applications).",
                reason="missing_key",
            )
        return key

    # -- HTTP -----------------------------------------------------------------

    def _http_error_message(self, source: str, code: int) -> str:
        if code in (401, 403):
            return (
                f"{source}: HTTP {code} (API key missing or rejected; set "
                f"{KEY_SETTING} or {KEY_ENV})"
            )
        if code == 429:
            return f"{source}: HTTP 429 (rate limited; slow down requests)"
        if code == 404:
            return f"{source}: HTTP 404 (not found)"
        return f"{source}: HTTP {code}"

    def _fetch_json(self, source: str, url: str, *, key: str) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                return self._fetcher(url, headers)
            except ChargeError as exc:
                raise ChargeError(redact(str(exc), key), reason=exc.reason) from exc
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise ChargeError(
                    redact(f"{source}: request failed ({type(exc).__name__})", key),
                    reason="network",
                ) from exc
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_seconds()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise ChargeError(f"{source}: response too large", reason="too_large")
                return json.loads(body.decode("utf-8", "replace"))
        except ChargeError:
            raise
        except urllib.error.HTTPError as exc:
            # Never include the request URL: the API key is a query parameter.
            raise ChargeError(
                redact(self._http_error_message(source, int(exc.code)), key),
                reason="http",
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise ChargeError(
                redact(f"{source}: network error ({type(exc).__name__})", key),
                reason="network",
            ) from exc
        except (ValueError, TypeError) as exc:
            raise ChargeError(
                redact(f"{source}: response was not valid JSON", key),
                reason="bad_upstream_response",
            ) from exc

    # -- validation -----------------------------------------------------------

    def _coord(self, value: Any, name: str, low: float, high: float) -> float:
        if value is None or isinstance(value, bool):
            raise ChargeError(
                f"{name} is required (decimal degrees between {low:g} and {high:g})",
                reason="invalid_arguments",
            )
        if isinstance(value, str) and not value.strip():
            raise ChargeError(
                f"{name} is required (decimal degrees between {low:g} and {high:g})",
                reason="invalid_arguments",
            )
        number = _num(value)
        if number is None or not (low <= float(number) <= high):
            raise ChargeError(
                f"{name} must be a number between {low:g} and {high:g}",
                reason="invalid_arguments",
            )
        return float(number)

    def _radius(self, value: Any) -> float:
        if value is None:
            return DEFAULT_RADIUS_KM
        number = _num(value)
        if number is None or not (MIN_RADIUS_KM <= float(number) <= MAX_RADIUS_KM):
            raise ChargeError(
                f"radius_km must be a number between {MIN_RADIUS_KM:g} and "
                f"{MAX_RADIUS_KM:g}",
                reason="invalid_arguments",
            )
        return float(number)

    def _count(self, limit: Any) -> int:
        maximum = min(self._max_results(), MAX_NEARBY_LIMIT)
        if limit is None:
            return maximum
        number = _num(limit)
        if number is None or not float(number).is_integer():
            raise ChargeError(
                f"limit must be an integer between 1 and {MAX_NEARBY_LIMIT}",
                reason="invalid_arguments",
            )
        requested = int(number)
        if requested < 1 or requested > MAX_NEARBY_LIMIT:
            raise ChargeError(
                f"limit must be between 1 and {MAX_NEARBY_LIMIT}",
                reason="invalid_arguments",
            )
        return min(requested, maximum)

    def _connector(self, value: Any) -> dict[str, str] | None:
        if value is None:
            return None
        text = " ".join(str(value).split())
        if not text:
            return None
        if len(text) > MAX_CONNECTOR_LENGTH:
            raise ChargeError(
                f"connector must be {MAX_CONNECTOR_LENGTH} characters or fewer",
                reason="invalid_arguments",
            )
        if any(ord(ch) < 32 for ch in text):
            raise ChargeError(
                "connector must not contain control characters",
                reason="invalid_arguments",
            )
        if _CODE_TEXT_RE.match(text):
            parts = [part.strip() for part in text.split(",") if part.strip()]
            if not parts or len(parts) > MAX_CONNECTOR_CODES:
                raise ChargeError(
                    "connector type codes must be 1-10 comma-separated positive integers "
                    "(e.g. '25' or '25,33')",
                    reason="invalid_arguments",
                )
            codes: list[int] = []
            for part in parts:
                if not part.isdigit():
                    raise ChargeError(
                        "connector type codes must be comma-separated positive integers "
                        "(e.g. '25' or '25,33')",
                        reason="invalid_arguments",
                    )
                code = int(part)
                if code < 1:
                    raise ChargeError(
                        "connector type codes must be positive integers",
                        reason="invalid_arguments",
                    )
                if code not in codes:
                    codes.append(code)
            return {"mode": "codes", "value": ",".join(str(code) for code in codes)}
        return {"mode": "name", "value": text.lower()}

    def _poi_id(self, value: Any) -> int:
        if isinstance(value, bool) or value is None:
            raise ChargeError(
                "id must be a positive OpenChargeMap POI id (integer)",
                reason="invalid_arguments",
            )
        if isinstance(value, int):
            poi_id = value
        elif isinstance(value, str) and re.fullmatch(r"\d{1,12}", value.strip()):
            poi_id = int(value.strip())
        else:
            raise ChargeError(
                "id must be a positive OpenChargeMap POI id (integer)",
                reason="invalid_arguments",
            )
        if poi_id < 1 or poi_id > 999_999_999_999:
            raise ChargeError(
                "id must be a positive OpenChargeMap POI id (integer)",
                reason="invalid_arguments",
            )
        return poi_id

    # -- normalization --------------------------------------------------------

    def _station(self, raw: dict[str, Any]) -> dict[str, Any] | None:
        station_id = _first_int(raw.get("ID"))
        if station_id is None:
            return None
        addr = raw.get("AddressInfo") if isinstance(raw.get("AddressInfo"), dict) else {}
        operator = raw.get("OperatorInfo") if isinstance(raw.get("OperatorInfo"), dict) else {}
        status_type = raw.get("StatusType") if isinstance(raw.get("StatusType"), dict) else {}
        data_provider = (
            raw.get("DataProvider") if isinstance(raw.get("DataProvider"), dict) else {}
        )

        operator_name = _first_text(
            operator.get("Title"), operator.get("description"), operator.get("Name")
        )
        operator_id = _first_int(raw.get("OperatorID"), operator.get("ID"))

        country = addr.get("Country") if isinstance(addr.get("Country"), dict) else {}
        country_name = _first_text(
            country.get("description"), country.get("Title"), country.get("ISOCode")
        )
        address_parts = [
            _clean(addr.get(key))
            for key in (
                "AddressLine1",
                "AddressLine2",
                "Town",
                "StateOrProvince",
                "Postcode",
            )
        ]
        address_parts.append(country_name)
        address = ", ".join(part for part in address_parts if part) or None

        name = _first_text(addr.get("Title"), addr.get("description"), operator_name)
        if not name:
            name = f"OCM station {station_id}"

        lat = _num(addr.get("Latitude"))
        lon = _num(addr.get("Longitude"))
        if lat is not None and not (-90.0 <= float(lat) <= 90.0):
            lat = None
        if lon is not None and not (-180.0 <= float(lon) <= 180.0):
            lon = None

        distance_km: float | None = None
        raw_distance = _num(addr.get("Distance"))
        if raw_distance is not None:
            unit = _first_int(addr.get("DistanceUnit"))
            if unit == 1:
                distance_km = round(float(raw_distance) * MILES_TO_KM, 2)
            else:
                distance_km = round(float(raw_distance), 2)

        connections: list[dict[str, Any]] = []
        raw_connections = raw.get("Connections")
        if isinstance(raw_connections, list):
            for item in raw_connections:
                if not isinstance(item, dict):
                    continue
                conn_type = (
                    item.get("ConnectionType")
                    if isinstance(item.get("ConnectionType"), dict)
                    else {}
                )
                type_id = _first_int(item.get("ConnectionTypeID"), conn_type.get("ID"))
                type_name = _first_text(
                    conn_type.get("Title"),
                    conn_type.get("description"),
                    conn_type.get("FormalName"),
                )
                if not type_name:
                    type_name = (
                        f"OCM connection type {type_id}"
                        if type_id is not None
                        else "unknown connector"
                    )
                connections.append(
                    {
                        "type": type_name,
                        "type_id": type_id,
                        "power_kw": _num(item.get("PowerKW")),
                        "voltage": _num(item.get("Voltage")),
                        "amps": _num(item.get("Amps")),
                        "quantity": _first_int(item.get("Quantity")),
                    }
                )

        status_id = _first_int(raw.get("StatusTypeID"), status_type.get("ID"))
        status_name = _first_text(status_type.get("Title"), status_type.get("description"))
        if not status_name:
            if status_id == 50:
                status_name = "Operational"
            elif status_id == 0:
                status_name = "Unknown"

        last_verified = _first_text(
            raw.get("DateLastVerified"), raw.get("DateLastConfirmed")
        )
        data_provider_id = _first_int(raw.get("DataProviderID"), data_provider.get("ID"))
        data_provider_name = _first_text(
            data_provider.get("Title"),
            data_provider.get("description"),
            data_provider.get("Name"),
        )
        data_provider_license = _clean(data_provider.get("License"))

        return {
            "id": station_id,
            "name": name,
            "operator": operator_name,
            "operator_id": operator_id,
            "address": address,
            "lat": float(lat) if lat is not None else None,
            "lon": float(lon) if lon is not None else None,
            "distance_km": distance_km,
            "connections": connections,
            "usage_cost": _clean(raw.get("UsageCost")),
            "status": status_name,
            "status_id": status_id,
            "last_verified": last_verified,
            "last_status_update": _clean(raw.get("DateLastStatusUpdate")),
            "number_of_points": _first_int(raw.get("NumberOfPoints")),
            "data_provider": data_provider_name,
            "data_provider_id": data_provider_id,
            "data_provider_license": data_provider_license,
            "source_url": f"{POI_PAGE_URL}{station_id}",
        }

    def _matches_connector(self, raw: dict[str, Any], station: dict[str, Any], needle: str) -> bool:
        candidates: list[str] = []
        for conn in station.get("connections") or []:
            candidates.append(str(conn.get("type") or ""))
            if conn.get("type_id") is not None:
                candidates.append(str(conn["type_id"]))
        raw_connections = raw.get("Connections")
        if isinstance(raw_connections, list):
            for item in raw_connections:
                if not isinstance(item, dict):
                    continue
                if item.get("ConnectionTypeID") is not None:
                    candidates.append(str(item.get("ConnectionTypeID")))
                conn_type = (
                    item.get("ConnectionType")
                    if isinstance(item.get("ConnectionType"), dict)
                    else {}
                )
                for field in ("Title", "description", "FormalName"):
                    value = _clean(conn_type.get(field))
                    if value:
                        candidates.append(value)
        return any(needle in candidate.lower() for candidate in candidates if candidate)

    # -- tools ----------------------------------------------------------------

    def nearby(
        self,
        *,
        latitude: Any = None,
        longitude: Any = None,
        radius_km: Any = DEFAULT_RADIUS_KM,
        connector: Any = None,
        limit: Any = None,
    ) -> dict[str, Any]:
        lat = self._coord(latitude, "latitude", -90.0, 90.0)
        lon = self._coord(longitude, "longitude", -180.0, 180.0)
        radius = self._radius(radius_km)
        connector_filter = self._connector(connector)
        count = self._count(limit)
        key = self._require_key()

        params: list[tuple[str, str]] = [
            ("output", "json"),
            ("latitude", str(lat)),
            ("longitude", str(lon)),
            ("distance", str(radius)),
            ("distanceunit", "km"),
            ("maxresults", str(count)),
            ("client", CLIENT_ID),
        ]
        name_filter: str | None = None
        if connector_filter is not None:
            if connector_filter["mode"] == "codes":
                params.append(("connectiontypeid", connector_filter["value"]))
            else:
                name_filter = connector_filter["value"]
        if name_filter:
            # Reference objects (OperatorInfo, ConnectionType names) are populated in
            # non-compact responses; needed for a name-substring filter.
            params.extend([("compact", "false"), ("verbose", "true")])
        else:
            params.extend([("compact", "true"), ("verbose", "false")])
        params.append(("key", key))
        url = f"{POI_URL}?{urllib.parse.urlencode(params)}"

        payload = self._fetch_json("openchargemap", url, key=key)
        if not isinstance(payload, list):
            raise ChargeError(
                "openchargemap: unexpected response format (expected a JSON list)",
                reason="bad_upstream_response",
            )

        stations: list[dict[str, Any]] = []
        skipped = 0
        for item in payload:
            if not isinstance(item, dict):
                skipped += 1
                continue
            station = self._station(item)
            if station is None or station["lat"] is None or station["lon"] is None:
                skipped += 1
                continue
            if name_filter and not self._matches_connector(item, station, name_filter):
                skipped += 1
                continue
            stations.append(station)
            if len(stations) >= count:
                break

        return {
            "ok": True,
            "source": "openchargemap",
            "api_version": "v3",
            "query": {
                "latitude": lat,
                "longitude": lon,
                "radius_km": radius,
                "connector": None if connector_filter is None else connector_filter["value"],
                "limit": count,
            },
            "count": len(stations),
            "returned_by_api": len(payload),
            "filtered_out": skipped,
            "stations": stations,
            "fetched_at": iso_utc(self._clock()),
            "attribution": ATTRIBUTION,
            "note": NEARBY_NOTE,
        }

    def detail(self, poi_id: Any) -> dict[str, Any]:
        station_id = self._poi_id(poi_id)
        key = self._require_key()
        params = [
            ("output", "json"),
            ("chargepointid", str(station_id)),
            ("compact", "false"),
            ("verbose", "true"),
            ("client", CLIENT_ID),
            ("key", key),
        ]
        url = f"{POI_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("openchargemap", url, key=key)
        if not isinstance(payload, list):
            raise ChargeError(
                "openchargemap: unexpected response format (expected a JSON list)",
                reason="bad_upstream_response",
            )
        if not payload:
            raise ChargeError(
                f"OpenChargeMap has no station with id {station_id}.",
                reason="not_found",
            )
        item = next(
            (
                entry
                for entry in payload
                if isinstance(entry, dict) and _first_int(entry.get("ID")) == station_id
            ),
            None,
        )
        if item is None:
            raise ChargeError(
                "openchargemap: unexpected response format (no station with the "
                "requested id)",
                reason="bad_upstream_response",
            )
        station = self._station(item)
        if station is None:
            raise ChargeError(
                "openchargemap: unexpected response format (station without an ID)",
                reason="bad_upstream_response",
            )
        return {
            "ok": True,
            "source": "openchargemap",
            "api_version": "v3",
            "station": station,
            "fetched_at": iso_utc(self._clock()),
            "attribution": ATTRIBUTION,
            "note": DETAIL_NOTE,
        }

    def status(self) -> dict[str, Any]:
        key, source = self._api_key_info()
        return {
            "ok": True,
            "plugin": "charge-map",
            "version": "0.1.0",
            "provider": "openchargemap",
            "api_version": "v3",
            "endpoint": POI_URL,
            "key_configured": bool(key),
            "key_source": source,
            "requires_key": True,
            "key_setting": KEY_SETTING,
            "key_env_var": KEY_ENV,
            "settings": {
                "request_timeout_seconds": self._int_setting(
                    "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS, 1, 120
                ),
                "max_results": self._max_results(),
            },
            "limits": {
                "radius_km_min": MIN_RADIUS_KM,
                "radius_km_max": MAX_RADIUS_KM,
                "radius_km_default": DEFAULT_RADIUS_KM,
                "nearby_limit_max": MAX_NEARBY_LIMIT,
                "max_results_max": MAX_RESULTS_MAX,
                "detail_id": "positive integer OpenChargeMap POI id",
            },
            "notes": [
                "A free OpenChargeMap API key is required: keyless requests return "
                "HTTP 403 (verified 2027-01-02). Register an application at "
                "https://openchargemap.org/profile/applications.",
                f"The key is read from the {KEY_SETTING} setting or the {KEY_ENV} "
                "environment variable, sent only to api.openchargemap.io and never "
                "included in results or errors.",
                "Single-POI lookup uses GET /v3/poi/?chargepointid=<id>, the documented "
                "filter in the current v3.1 OpenAPI spec; /v3/poi/{id} is not listed "
                "in that spec.",
                "OpenChargeMap data is crowd-sourced and can be stale or incomplete. "
                "Check the operator's app for live availability and pricing.",
                "User-contributed OCM data is CC BY 4.0; imported provider data keeps "
                "each Data Provider's licence (mixed, some share-alike or "
                "non-commercial). Show Data Provider attribution and licence terms "
                "to end users.",
                "OpenChargeMap's fair usage policy asks callers not to repeat "
                "duplicate queries and to throttle requests. No cache, files, "
                "telemetry, subprocesses or background polling are used; each call "
                "fetches live.",
            ],
        }
