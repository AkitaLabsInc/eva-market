"""Bike-share station availability for the bikeshare-desk plugin.

Public keyless sources verified live on 2027-01-02:

- NYC Citi Bike (Lyft): discovery ``https://gbfs.citibikenyc.com/gbfs/gbfs.json``
  (GBFS 1.1, 2,520 stations; feeds on ``gbfs.lyft.com/gbfs/1.1/bkn/en/``). Status
  rows carry ``num_ebikes_available``; the discovery also lists an
  ``ebikes_at_stations`` feed that was empty (``data.stations: []``) at probe time.
- Toronto Bike Share (Toronto Parking Authority): discovery
  ``https://tor.publicbikesystem.net/customer/gbfs/v2/gbfs.json`` (GBFS 2.3, 1,092
  stations). Feed URLs have no ``.json`` suffix but return HTTP 200 JSON. E-bike
  counts come from ``vehicle_types_available`` plus the ``vehicle_types`` feed
  (BOOST, EFIT, EFIT G5, ASTRO, COSMO are ``electric_assist`` bicycles; CHLOE is a
  standing scooter and is excluded).
- Montréal BIXI: discovery ``https://gbfs.velobixi.com/gbfs/gbfs.json`` (no
  ``version`` field in the discovery response; feeds under ``/gbfs/en/``; 262
  stations). Status rows carry ``num_ebikes_available``.
- Chicago Divvy (Lyft): discovery ``https://gbfs.divvybikes.com/gbfs/gbfs.json``
  (GBFS 1.1, 2,097 stations; feeds on ``gbfs.lyft.com/gbfs/1.1/chi/en/``).
- Vancouver Mobi by Rogers (Vancouver Bike Share / Fifteen): discovery
  ``https://gbfs.kappa.fifteen.eu/gbfs/2.2/mobi/en/gbfs.json`` (GBFS 2.2, 262
  stations; system name "Mobi by Rogers (Vancouver)"). E-bike counts come from
  ``vehicle_types_available`` plus the ``vehicle_types`` feed (vehicle_type_id 2
  and 3 are ``electric_assist`` bicycles). The older
  ``https://vancouver-gbfs.smoove.pro/gbfs/gbfs.json`` host failed TLS hostname
  verification on 2027-01-02 and is not used.
- London Santander Cycles (Transport for London): ``https://api.tfl.gov.uk/BikePoint/``
  (TfL BikePoint API, 792 BikePoints, ~2.15 MB JSON; keyless). Each place carries
  ``additionalProperties`` with NbBikes, NbDocks, NbEmptyDocks, NbStandardBikes,
  NbEBikes, Installed, Locked, TerminalName, InstallDate, RemovalDate, Temporary
  and a per-property ``modified`` timestamp. ``/BikePoint/{id}`` returns one place
  (404 for an unknown id); ``/BikePoint/Search?query=`` returns places without
  occupancy counts.

Production transport is stdlib ``urllib`` only: HTTPS, per-request timeout, a
descriptive User-Agent and an 8 MiB response cap. Tests inject a
``fetcher(method, url, headers, data)`` returning :class:`HttpResult`, or
monkeypatch ``urllib.request.urlopen``, so no test touches the network. The plugin
keeps no cache and no local files: each live call fetches the discovery file and
the station feeds, and callers should respect each feed's published ``ttl``.

Station data is published by the system operators and third parties, not by Eva;
availability changes minute by minute, e-bike fields are optional, and station
ids/coverage can change without notice.
"""
from __future__ import annotations

import gzip
import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

VERSION = "0.1.0"
USER_AGENT = "Eva BikeShare Desk/0.1 (contact@example.invalid)"
VERIFIED_DATE = "2027-01-02"
GBFS_DOCS_URL = "https://github.com/MobilityData/gbfs"
TFL_BASE_URL = "https://api.tfl.gov.uk/BikePoint/"

MAX_JSON_BYTES = 8 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 15
DEFAULT_LIMIT = 10
MAX_LIMIT = 30
MAX_RADIUS_M = 100_000
EARTH_RADIUS_M = 6_371_000.0
_TFL_ID_RE = re.compile(r"^BikePoints_\d{1,9}$")

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
}

Fetcher = Callable[[str, str, dict[str, str], bytes | None], "HttpResult"]

AVAILABILITY_NOTE = (
    "Station availability changes minute by minute: counts are a snapshot from the "
    "operator's feed at fetch time. Never promise that a bike or dock will still be "
    "available when the rider arrives."
)

CACHE_TTL_NOTE = (
    "Feeds are fetched live on each call and are not cached by this plugin. Each GBFS "
    "feed publishes a ttl (seconds) saying how long its data stays fresh (observed "
    "2027-01-02: NYC 60 s, Toronto 3-9 s, Montréal 10 s, Chicago 60 s, Vancouver 60 s); "
    "respect the ttl and do not poll in a tight loop."
)


class BikeShareError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self, message: str, *, reason: str = "error", status: int | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


@dataclass(frozen=True)
class HttpResult:
    """Decoded transport result returned by an injected fetcher."""

    status: int
    headers: Mapping[str, str]
    body: bytes


@dataclass(frozen=True)
class City:
    key: str
    name: str
    operator: str
    source: str  # "gbfs" or "tfl"
    discovery_url: str
    feed_version: str | None
    stations_observed: int
    feed_ttl_observed: int | None
    site_url: str
    notes: str = ""


CITIES: dict[str, City] = {
    "nyc": City(
        key="nyc",
        name="New York City (Citi Bike)",
        operator="Lyft (Citi Bike)",
        source="gbfs",
        discovery_url="https://gbfs.citibikenyc.com/gbfs/gbfs.json",
        feed_version="1.1",
        stations_observed=2520,
        feed_ttl_observed=60,
        site_url="https://citibikenyc.com",
        notes="Feeds resolve to gbfs.lyft.com/gbfs/1.1/bkn/en/; status has num_ebikes_available.",
    ),
    "toronto": City(
        key="toronto",
        name="Toronto (Bike Share Toronto)",
        operator="Toronto Parking Authority (Bike Share Toronto)",
        source="gbfs",
        discovery_url="https://tor.publicbikesystem.net/customer/gbfs/v2/gbfs.json",
        feed_version="2.3",
        stations_observed=1092,
        feed_ttl_observed=4,
        site_url="https://bikesharetoronto.com",
        notes="Discovery feed URLs have no .json suffix; e-bikes derived from vehicle_types + vehicle_types_available.",
    ),
    "montreal": City(
        key="montreal",
        name="Montréal (BIXI)",
        operator="BIXI Montréal",
        source="gbfs",
        discovery_url="https://gbfs.velobixi.com/gbfs/gbfs.json",
        feed_version=None,
        stations_observed=262,
        feed_ttl_observed=10,
        site_url="https://bixi.com",
        notes="Discovery response omits the GBFS version field; status has num_ebikes_available.",
    ),
    "chicago": City(
        key="chicago",
        name="Chicago (Divvy)",
        operator="Lyft (Divvy)",
        source="gbfs",
        discovery_url="https://gbfs.divvybikes.com/gbfs/gbfs.json",
        feed_version="1.1",
        stations_observed=2097,
        feed_ttl_observed=60,
        site_url="https://divvybikes.com",
        notes="Feeds resolve to gbfs.lyft.com/gbfs/1.1/chi/en/; status has num_ebikes_available.",
    ),
    "vancouver": City(
        key="vancouver",
        name="Vancouver (Mobi by Rogers)",
        operator="Vancouver Bike Share (Mobi by Rogers)",
        source="gbfs",
        discovery_url="https://gbfs.kappa.fifteen.eu/gbfs/2.2/mobi/en/gbfs.json",
        feed_version="2.2",
        stations_observed=262,
        feed_ttl_observed=60,
        site_url="https://www.mobibikes.ca",
        notes="E-bikes derived from vehicle_types + vehicle_types_available; the old vancouver-gbfs.smoove.pro host fails TLS verification.",
    ),
    "london": City(
        key="london",
        name="London (Santander Cycles)",
        operator="Transport for London (Santander Cycles)",
        source="tfl",
        discovery_url=TFL_BASE_URL,
        feed_version="TfL BikePoint API",
        stations_observed=792,
        feed_ttl_observed=None,
        site_url="https://tfl.gov.uk/modes/cycling/santander-cycles",
        notes="TfL BikePoint API (not GBFS); renting/returning = Installed && !Locked.",
    ),
}

CITY_ALIASES: dict[str, str] = {
    "new_york": "nyc",
    "new_york_city": "nyc",
    "newyork": "nyc",
    "citi_bike": "nyc",
    "citibike": "nyc",
    "tor": "toronto",
    "bike_share_toronto": "toronto",
    "mtl": "montreal",
    "bixi": "montreal",
    "chi": "chicago",
    "divvy": "chicago",
    "van": "vancouver",
    "mobi": "vancouver",
    "ldn": "london",
    "santander": "london",
}

CAVEATS = [
    AVAILABILITY_NOTE,
    "E-bike counts are optional. Some feeds publish num_ebikes_available (NYC, "
    "Montréal, Chicago, TfL); Toronto and Vancouver list vehicle_types_available and "
    "need the vehicle_types feed to identify electric_assist bicycles. When a feed "
    "does not report e-bikes at a station, ebikes_available is omitted rather than "
    "guessed; legacy GBFS 1.1 feeds may include e-bikes in num_bikes_available.",
    "Data is published by the third-party system operators (Lyft for Citi Bike and "
    "Divvy, Toronto Parking Authority for Bike Share Toronto, BIXI Montréal, "
    "Vancouver Bike Share for Mobi by Rogers) and by Transport for London for "
    "Santander Cycles — not by Eva. Coverage, station ids and fields change without "
    "notice and feeds can lag.",
    "London uses the TfL BikePoint API, not GBFS: bikes_available = NbBikes, "
    "ebikes_available = NbEBikes, docks_available = NbEmptyDocks, capacity = NbDocks, "
    "renting/returning = Installed && !Locked, and last_reported is the latest "
    "additionalProperties modified time. /BikePoint/Search?query= returns places "
    "without occupancy counts, so bikeshare_stations reads the full /BikePoint/ list.",
    "Montréal's discovery file omits the GBFS version field (feed_version is null); "
    "the normalizer accepts GBFS v1/v2/v3 station shapes (int or bool flags).",
    "Toronto's discovery URLs have no .json suffix (they return HTTP 200 JSON). "
    "Vancouver's older vancouver-gbfs.smoove.pro host failed TLS hostname "
    "verification on 2027-01-02, so the verified gbfs.kappa.fifteen.eu discovery is "
    "used instead.",
    "No cache, no background polling and no geocoding: each tool call fetches the "
    "discovery file plus station_information and station_status live (and "
    "vehicle_types when e-bike counts need it). A feed failure is returned as a "
    "ToolError rather than stale data.",
]


# -- small normalizers ---------------------------------------------------------


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _int_value(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _bool_value(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value in (0, 1):
            return bool(value)
        return None
    if isinstance(value, str):
        text = value.strip().casefold()
        if text in ("true", "1", "yes"):
            return True
        if text in ("false", "0", "no"):
            return False
    return None


def _iso_utc(seconds: Any) -> str | None:
    value = _int_value(seconds)
    if value is None or value < 0:
        return None
    try:
        return datetime.fromtimestamp(value, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def _iso_text(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _coordinate(value: Any, name: str, low: float, high: float) -> float:
    number = _num(value)
    if number is None:
        raise BikeShareError(
            f"{name} must be a number in [{low}, {high}].", reason="invalid_coordinates"
        )
    result = float(number)
    if not math.isfinite(result) or not (low <= result <= high):
        raise BikeShareError(
            f"{name} must be between {low} and {high}.", reason="invalid_coordinates"
        )
    return result


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres between two WGS84 points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    a = max(0.0, min(1.0, a))
    return 2.0 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


def _safe_feed_url(url: Any, *, source: str = "feed") -> str:
    """Accept only https URLs on a public hostname (SSRF guard for discovery URLs)."""
    text = _clean(url)
    if not text:
        raise BikeShareError(
            f"{source}: feed URL was empty.", reason="bad_upstream_response"
        )
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError as exc:
        raise BikeShareError(
            f"{source}: feed URL was not valid.", reason="bad_upstream_response"
        ) from exc
    hostname = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in (None, 443)
    ):
        raise BikeShareError(
            f"{source}: refused a feed URL that is not plain HTTPS.", reason="bad_upstream_response"
        )
    if (
        hostname == "localhost"
        or hostname.endswith(".local")
        or hostname.endswith(".internal")
        or hostname.endswith(".localhost")
    ):
        raise BikeShareError(
            f"{source}: refused a feed URL on a local host.", reason="bad_upstream_response"
        )
    # Reject literal IP addresses (including private/loopback/link-local ones).
    try:
        import ipaddress

        ipaddress.ip_address(hostname.strip("[]"))
    except ValueError:
        pass
    else:
        raise BikeShareError(
            f"{source}: refused a feed URL with a literal IP host.",
            reason="bad_upstream_response",
        )
    return text


def _decode_json(source: str, body: bytes) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise BikeShareError(
                f"{source}: unreadable gzip response.", reason="bad_upstream_response"
            ) from exc
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise BikeShareError(
            f"{source}: response was not valid JSON.", reason="bad_upstream_response"
        ) from exc


def _extract_feeds(payload: Any) -> dict[str, str]:
    """Return {feed_name: url} from any GBFS discovery shape (v1.0 list, v1.1 language map, v2/v3)."""
    if not isinstance(payload, Mapping):
        raise BikeShareError(
            "GBFS discovery: response was not a JSON object.", reason="bad_upstream_response"
        )
    data = payload.get("data")
    feeds_raw: Any = None
    if isinstance(data, Mapping):
        if isinstance(data.get("feeds"), list):
            feeds_raw = data.get("feeds")
        else:
            language = data.get("en")
            if not isinstance(language, Mapping) or not isinstance(language.get("feeds"), list):
                language = next(
                    (
                        value
                        for value in data.values()
                        if isinstance(value, Mapping) and isinstance(value.get("feeds"), list)
                    ),
                    None,
                )
            if isinstance(language, Mapping):
                feeds_raw = language.get("feeds")
    elif isinstance(data, list):
        feeds_raw = data
    elif isinstance(payload.get("feeds"), list):
        feeds_raw = payload.get("feeds")
    if not isinstance(feeds_raw, list):
        raise BikeShareError(
            "GBFS discovery: response did not include a feeds list.",
            reason="bad_upstream_response",
        )
    feeds: dict[str, str] = {}
    for item in feeds_raw:
        if not isinstance(item, Mapping):
            continue
        name = _clean(item.get("name"))
        url = _clean(item.get("url"))
        if name and url:
            feeds[name] = url
    return feeds


def _stations_from_payload(source: str, payload: Any) -> list[Any]:
    data = payload.get("data") if isinstance(payload, Mapping) else None
    stations = data.get("stations") if isinstance(data, Mapping) else None
    if not isinstance(stations, list):
        raise BikeShareError(
            f"{source}: response did not include a data.stations list.",
            reason="bad_upstream_response",
        )
    return stations


def _lookup_city(city: Any) -> City:
    text = _clean(city)
    if not text:
        raise BikeShareError(
            "city is required. Supported cities: " + ", ".join(CITIES) + ".",
            reason="unknown_city",
        )
    key = text.casefold()
    key = CITY_ALIASES.get(key, key)
    found = CITIES.get(key)
    if found is None:
        raise BikeShareError(
            f"Unknown city {text!r}. Supported cities: " + ", ".join(CITIES) + ".",
            reason="unknown_city",
        )
    return found


def _normalize_gbfs(
    city_key: str,
    info: Mapping[str, Any],
    status: Mapping[str, Any] | None,
    ebike_ids: set[str] | None,
) -> dict[str, Any] | None:
    """Merge one station_information row with its station_status row."""
    station_id = _clean(info.get("station_id"))
    if not station_id:
        return None
    name = _clean(info.get("name"))
    if not name and isinstance(status, Mapping):
        name = _clean(status.get("name"))
    if not name:
        name = f"Station {station_id}"
    lat = _num(info.get("lat"))
    lon = _num(info.get("lon"))
    if lat is None or lon is None:
        return None
    lat_f, lon_f = float(lat), float(lon)
    if not (-90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0):
        return None
    station: dict[str, Any] = {
        "city": city_key,
        "station_id": station_id,
        "name": name,
        "lat": lat_f,
        "lon": lon_f,
    }
    capacity = _int_value(info.get("capacity"))
    if capacity is not None and capacity >= 0:
        station["capacity"] = capacity
    if isinstance(status, Mapping):
        bikes = _int_value(status.get("num_bikes_available"))
        if bikes is not None and bikes >= 0:
            station["bikes_available"] = bikes
        docks = _int_value(status.get("num_docks_available"))
        if docks is not None and docks >= 0:
            station["docks_available"] = docks
        ebikes: int | None = None
        if "num_ebikes_available" in status:
            ebikes = _int_value(status.get("num_ebikes_available"))
            if ebikes is not None and ebikes < 0:
                ebikes = None
        elif ebike_ids is not None and isinstance(status.get("vehicle_types_available"), list):
            total = 0
            seen = False
            for item in status["vehicle_types_available"]:
                if not isinstance(item, Mapping):
                    continue
                if str(item.get("vehicle_type_id")) in ebike_ids:
                    count = _int_value(item.get("count"))
                    if count is not None:
                        total += max(0, count)
                        seen = True
            if seen:
                ebikes = total
        if ebikes is not None:
            station["ebikes_available"] = ebikes
        renting = _bool_value(status.get("is_renting"))
        if renting is not None:
            station["renting"] = renting
        returning = _bool_value(status.get("is_returning"))
        if returning is not None:
            station["returning"] = returning
        reported = _iso_utc(status.get("last_reported"))
        if reported:
            station["last_reported"] = reported
    return station


def _normalize_tfl(place: Any) -> dict[str, Any] | None:
    """Normalize one TfL BikePoint Place (full list entry or /BikePoint/{id} response)."""
    if not isinstance(place, Mapping):
        return None
    station_id = _clean(place.get("id"))
    name = _clean(place.get("commonName"))
    lat = _num(place.get("lat"))
    lon = _num(place.get("lon"))
    if not station_id or not name or lat is None or lon is None:
        return None
    lat_f, lon_f = float(lat), float(lon)
    if not (-90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0):
        return None
    props: dict[str, Mapping[str, Any]] = {}
    raw_props = place.get("additionalProperties")
    if isinstance(raw_props, list):
        for item in raw_props:
            if isinstance(item, Mapping) and item.get("key") is not None:
                props[str(item["key"])] = item

    def prop(key: str) -> Any:
        item = props.get(key)
        return item.get("value") if item is not None else None

    station: dict[str, Any] = {
        "city": "london",
        "station_id": station_id,
        "name": name,
        "lat": lat_f,
        "lon": lon_f,
    }
    bikes = _int_value(prop("NbBikes"))
    if bikes is not None and bikes >= 0:
        station["bikes_available"] = bikes
    ebikes = _int_value(prop("NbEBikes"))
    if ebikes is not None and ebikes >= 0:
        station["ebikes_available"] = ebikes
    empty_docks = _int_value(prop("NbEmptyDocks"))
    if empty_docks is not None and empty_docks >= 0:
        station["docks_available"] = empty_docks
    docks = _int_value(prop("NbDocks"))
    if docks is not None and docks >= 0:
        station["capacity"] = docks
    installed = _bool_value(prop("Installed"))
    locked = _bool_value(prop("Locked"))
    if installed is not None:
        open_now = bool(installed) and not bool(locked)
        station["renting"] = open_now
        station["returning"] = open_now
    modified = [
        str(item.get("modified"))
        for item in props.values()
        if isinstance(item.get("modified"), str) and item.get("modified")
    ]
    if modified:
        reported = _iso_text(max(modified))
        if reported:
            station["last_reported"] = reported
    return station


def _sort_stations(stations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(stations, key=lambda s: (s["name"].casefold(), s["station_id"]))


class BikeShareStore:
    """Live GBFS / TfL BikePoint lookups with injectable transport."""

    def __init__(self, services: Any, *, fetcher: Fetcher | None = None) -> None:
        self._services = services
        self._fetcher = fetcher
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

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw = _num(self._settings.get(key))
        if raw is None or not float(raw).is_integer():
            return default
        return max(low, min(high, int(raw)))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS, 1, 120))

    # -- HTTP -----------------------------------------------------------------

    def _fetch(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        max_bytes: int = MAX_JSON_BYTES,
        source: str = "request",
    ) -> HttpResult:
        merged: dict[str, str] = {"User-Agent": USER_AGENT}
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items() if v is not None})
        if self._fetcher is not None:
            try:
                result = self._fetcher(method, url, dict(merged), None)
            except BikeShareError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise BikeShareError(
                    f"{source}: request failed ({type(exc).__name__}).", reason="network"
                ) from exc
            status = int(getattr(result, "status", 200) or 0)
            body = bytes(getattr(result, "body", b"") or b"")
            resp_headers = {
                str(k).lower(): str(v)
                for k, v in dict(getattr(result, "headers", {}) or {}).items()
            }
            if status >= 400:
                raise _http_error(source, status)
            if len(body) > max_bytes:
                raise BikeShareError(f"{source}: response too large.", reason="too_large")
            return HttpResult(status=status, headers=resp_headers, body=body)

        request = urllib.request.Request(url, headers=merged, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise BikeShareError(f"{source}: response too large.", reason="too_large")
                status = int(getattr(response, "status", 200) or 200)
                resp_headers = {
                    str(k).lower(): str(v)
                    for k, v in dict(getattr(response, "headers", {}) or {}).items()
                }
                return HttpResult(status=status, headers=resp_headers, body=body)
        except BikeShareError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            try:
                exc.close()
            except Exception:  # noqa: BLE001 - best effort close
                pass
            raise _http_error(source, code) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise BikeShareError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc

    def _get_json(self, source: str, url: str) -> Any:
        safe_url = _safe_feed_url(url, source=source)
        result = self._fetch(
            "GET",
            safe_url,
            headers={"Accept": "application/json"},
            max_bytes=MAX_JSON_BYTES,
            source=source,
        )
        return _decode_json(source, result.body)

    # -- city metadata --------------------------------------------------------

    def _city_entry(self, city: City) -> dict[str, Any]:
        return {
            "key": city.key,
            "name": city.name,
            "operator": city.operator,
            "source": city.source,
            "discovery_url": city.discovery_url,
            "feed_version": city.feed_version,
            "stations_observed": city.stations_observed,
            "feed_ttl_observed_seconds": city.feed_ttl_observed,
            "site_url": city.site_url,
            "verified": VERIFIED_DATE,
            "notes": city.notes,
        }

    def cities(self) -> dict[str, Any]:
        entries = [self._city_entry(city) for city in CITIES.values()]
        return {
            "ok": True,
            "count": len(entries),
            "verified_date": VERIFIED_DATE,
            "cities": entries,
            "note": (
                "Supported city keys: " + ", ".join(CITIES) + ". Availability is fetched "
                "live per call from the operator's GBFS feeds (five cities) or the TfL "
                "BikePoint API (London)."
            ),
        }

    def status(self) -> dict[str, Any]:
        entries = [self._city_entry(city) for city in CITIES.values()]
        return {
            "ok": True,
            "plugin": "bikeshare-desk",
            "version": VERSION,
            "keyless": True,
            "verified_date": VERIFIED_DATE,
            "coverage": (
                "Station-based bike-share systems: five GBFS systems (New York City Citi "
                "Bike, Toronto Bike Share, Montréal BIXI, Chicago Divvy, Vancouver Mobi by "
                "Rogers) and London Santander Cycles via the TfL BikePoint API. Free-floating "
                "scooters, trip planning, routing and reservations are not covered."
            ),
            "cities": entries,
            "cache": {
                "mode": "none — live fetch per call",
                "ttl_note": CACHE_TTL_NOTE,
                "observed_feed_ttls_seconds": {
                    city.key: city.feed_ttl_observed
                    for city in CITIES.values()
                    if city.feed_ttl_observed is not None
                },
            },
            "timeout_seconds": self._timeout(),
            "gbfs_docs": GBFS_DOCS_URL,
            "caveats": list(CAVEATS),
            "notes": [
                "Endpoints and feed shapes verified live on 2027-01-02 from this host: "
                "discovery files returned HTTP 200 JSON for NYC, Toronto, Montréal, Chicago "
                "and Vancouver; London /BikePoint/ returned 792 places (~2.15 MB) and "
                "/BikePoint/BikePoints_1 returned one place.",
                "bikeshare_status and bikeshare_cities are offline (no network). The other "
                "tools fetch live from the operator feeds.",
                "No API key, telemetry, subprocesses, extra dependencies or local files; "
                "requests go only to the fixed discovery/feed URLs over HTTPS.",
                "London station ids look like BikePoints_1; bikeshare_station also accepts "
                "the bare number 1.",
            ],
        }

    # -- discovery + feeds ----------------------------------------------------

    def _discover_gbfs(self, city: City) -> dict[str, Any]:
        payload = self._get_json(f"{city.name} discovery", city.discovery_url)
        feeds = _extract_feeds(payload)
        for required in ("station_information", "station_status"):
            if required not in feeds:
                raise BikeShareError(
                    f"{city.name}: discovery feed did not list {required}.",
                    reason="bad_upstream_response",
                )
        return {
            "feeds": feeds,
            "version": _clean(payload.get("version")) if isinstance(payload, Mapping) else None,
            "ttl": _int_value(payload.get("ttl")) if isinstance(payload, Mapping) else None,
            "last_updated": (
                _iso_utc(payload.get("last_updated")) if isinstance(payload, Mapping) else None
            ),
        }

    def _electric_ids(self, city: City, disc: dict[str, Any], status_rows: list[Any]) -> set[str] | None:
        vt_url = disc["feeds"].get("vehicle_types")
        if not vt_url:
            return None
        try:
            vt_payload = self._get_json(f"{city.name} vehicle_types", vt_url)
        except BikeShareError:
            return None
        data = vt_payload.get("data") if isinstance(vt_payload, Mapping) else None
        rows = data.get("vehicle_types") if isinstance(data, Mapping) else None
        if not isinstance(rows, list):
            return None
        electric: set[str] = set()
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            vid = _clean(row.get("vehicle_type_id"))
            propulsion = str(row.get("propulsion_type") or "").strip().casefold()
            form = str(row.get("form_factor") or "bicycle").strip().casefold()
            if not vid:
                continue
            if propulsion in ("electric_assist", "electric") and form != "scooter_standing":
                electric.add(vid)
        return electric or None

    def _load_gbfs(self, city: City) -> dict[str, Any]:
        disc = self._discover_gbfs(city)
        info_payload = self._get_json(
            f"{city.name} station_information", disc["feeds"]["station_information"]
        )
        status_payload = self._get_json(
            f"{city.name} station_status", disc["feeds"]["station_status"]
        )
        info_rows = _stations_from_payload(f"{city.name} station_information", info_payload)
        status_rows = _stations_from_payload(f"{city.name} station_status", status_payload)

        status_map: dict[str, Mapping[str, Any]] = {}
        for row in status_rows:
            if isinstance(row, Mapping):
                sid = _clean(row.get("station_id"))
                if sid:
                    status_map[sid] = row

        has_direct_ebikes = any(
            isinstance(row, Mapping) and "num_ebikes_available" in row for row in status_rows
        )
        has_vehicle_types = any(
            isinstance(row, Mapping) and isinstance(row.get("vehicle_types_available"), list)
            for row in status_rows
        )
        ebike_ids: set[str] | None = None
        ebikes_source: str | None = None
        if has_direct_ebikes:
            ebikes_source = "num_ebikes_available"
        elif has_vehicle_types:
            ebike_ids = self._electric_ids(city, disc, status_rows)
            if ebike_ids:
                ebikes_source = "vehicle_types"

        stations: list[dict[str, Any]] = []
        with_status = 0
        skipped = 0
        for row in info_rows:
            if not isinstance(row, Mapping):
                skipped += 1
                continue
            sid = _clean(row.get("station_id"))
            if not sid:
                skipped += 1
                continue
            status_row = status_map.get(sid)
            if status_row is not None:
                with_status += 1
            station = _normalize_gbfs(city.key, row, status_row, ebike_ids)
            if station is None:
                skipped += 1
                continue
            stations.append(station)
        stations = _sort_stations(stations)

        version = (
            _clean(info_payload.get("version"))
            or _clean(status_payload.get("version"))
            or disc.get("version")
        )
        ttl = (
            _int_value(info_payload.get("ttl"))
            or _int_value(status_payload.get("ttl"))
            or disc.get("ttl")
        )
        info_updated = _iso_utc(info_payload.get("last_updated"))
        status_updated = _iso_utc(status_payload.get("last_updated"))
        updated_values = [value for value in (info_updated, status_updated) if value]
        meta = {
            "source": "gbfs",
            "feed_version": version,
            "ttl_seconds": ttl,
            "discovery_ttl_seconds": disc.get("ttl"),
            "last_updated": max(updated_values) if updated_values else disc.get("last_updated"),
            "info_last_updated": info_updated,
            "status_last_updated": status_updated,
            "station_information_url": disc["feeds"]["station_information"],
            "station_status_url": disc["feeds"]["station_status"],
            "stations_in_information": len(info_rows),
            "stations_with_status": with_status,
            "stations_with_vehicle_types": has_vehicle_types,
            "ebikes_source": ebikes_source,
            "skipped": skipped,
        }
        return {"stations": stations, "meta": meta}

    def _load_tfl(self, city: City) -> dict[str, Any]:
        payload = self._get_json("TfL BikePoint", TFL_BASE_URL)
        if not isinstance(payload, list):
            raise BikeShareError(
                "TfL BikePoint: response was not a JSON list.", reason="bad_upstream_response"
            )
        stations: list[dict[str, Any]] = []
        skipped = 0
        for place in payload:
            station = _normalize_tfl(place)
            if station is None:
                skipped += 1
                continue
            stations.append(station)
        stations = _sort_stations(stations)
        meta = {
            "source": "tfl",
            "feed_version": "TfL BikePoint API",
            "ttl_seconds": None,
            "last_updated": None,
            "stations_in_information": len(payload),
            "stations_with_status": len(stations),
            "skipped": skipped,
        }
        return {"stations": stations, "meta": meta}

    def _load_city(self, city: City) -> dict[str, Any]:
        if city.source == "tfl":
            return self._load_tfl(city)
        return self._load_gbfs(city)

    # -- tools ----------------------------------------------------------------

    def stations(
        self,
        city: Any,
        *,
        query: Any = None,
        lat: Any = None,
        lon: Any = None,
        radius_m: Any = None,
        limit: Any = None,
    ) -> dict[str, Any]:
        found = _lookup_city(city)
        query_text = _clean(query)
        lat_value = _coordinate(lat, "lat", -90.0, 90.0) if lat is not None else None
        lon_value = _coordinate(lon, "lon", -180.0, 180.0) if lon is not None else None
        if (lat_value is None) != (lon_value is None):
            raise BikeShareError(
                "lat and lon must be provided together.", reason="invalid_coordinates"
            )
        radius_value: float | None = None
        if radius_m is not None:
            if lat_value is None or lon_value is None:
                raise BikeShareError(
                    "radius_m requires both lat and lon.", reason="invalid_radius"
                )
            raw_radius = _num(radius_m)
            if (
                raw_radius is None
                or not math.isfinite(float(raw_radius))
                or float(raw_radius) <= 0
                or float(raw_radius) > MAX_RADIUS_M
            ):
                raise BikeShareError(
                    f"radius_m must be between 1 and {MAX_RADIUS_M} metres.",
                    reason="invalid_radius",
                )
            radius_value = float(raw_radius)
        if limit is None:
            limit_value = DEFAULT_LIMIT
        else:
            raw_limit = _int_value(limit)
            if raw_limit is None:
                raise BikeShareError("limit must be an integer.", reason="invalid_limit")
            limit_value = max(1, min(MAX_LIMIT, raw_limit))

        loaded = self._load_city(found)
        rows = list(loaded["stations"])
        if query_text:
            needle = query_text.casefold()
            rows = [row for row in rows if needle in row["name"].casefold()]
        if lat_value is not None and lon_value is not None:
            nearby: list[dict[str, Any]] = []
            for row in rows:
                distance = haversine_m(lat_value, lon_value, row["lat"], row["lon"])
                item = dict(row)
                item["distance_m"] = int(round(distance))
                nearby.append(item)
            if radius_value is not None:
                nearby = [item for item in nearby if item["distance_m"] <= radius_value]
            nearby.sort(
                key=lambda item: (item["distance_m"], item["name"].casefold(), item["station_id"])
            )
            rows = nearby
        selected = rows[:limit_value]
        meta = loaded["meta"]
        result: dict[str, Any] = {
            "ok": True,
            "city": found.key,
            "city_name": found.name,
            "operator": found.operator,
            "source": meta.get("source"),
            "feed_version": meta.get("feed_version"),
            "query": query_text,
            "lat": lat_value,
            "lon": lon_value,
            "radius_m": int(radius_value) if radius_value is not None else None,
            "limit": limit_value,
            "count": len(selected),
            "matched": len(rows),
            "stations": selected,
            "feed_ttl_seconds": meta.get("ttl_seconds"),
            "feed_last_updated": meta.get("last_updated"),
            "ebikes_source": meta.get("ebikes_source"),
            "retrieved_at": _now_iso(),
            "note": AVAILABILITY_NOTE,
        }
        if not selected:
            if query_text:
                result["empty_note"] = (
                    f"No {found.name} station name matched {query_text!r}."
                    + (" Try a wider radius or drop the query." if radius_value is not None else "")
                )
            else:
                result["empty_note"] = f"{found.name} returned no stations at this time."
        return result

    def station(self, city: Any, station_id: Any) -> dict[str, Any]:
        found = _lookup_city(city)
        raw_id = _clean(station_id)
        if not raw_id:
            raise BikeShareError(
                "station_id is required (a GBFS station id, or a TfL BikePoint id such as "
                "BikePoints_1).",
                reason="invalid_station_id",
            )
        if found.source == "tfl":
            if raw_id.casefold().startswith("bikepoints_"):
                candidate = "BikePoints_" + raw_id.split("_", 1)[1]
            elif raw_id.isdigit():
                candidate = f"BikePoints_{raw_id}"
            else:
                candidate = raw_id
            if not _TFL_ID_RE.fullmatch(candidate):
                raise BikeShareError(
                    "London station_id must look like BikePoints_1 (or the bare number 1).",
                    reason="invalid_station_id",
                )
            try:
                payload = self._get_json("TfL BikePoint", TFL_BASE_URL + candidate)
            except BikeShareError as exc:
                if exc.status == 404:
                    raise BikeShareError(
                        f"Station {candidate} was not found in London (TfL BikePoint).",
                        reason="not_found",
                        status=404,
                    ) from exc
                raise
            normalized = _normalize_tfl(payload)
            if normalized is None:
                raise BikeShareError(
                    f"TfL BikePoint: unexpected response for {candidate}.",
                    reason="bad_upstream_response",
                )
            return {
                "ok": True,
                "city": found.key,
                "city_name": found.name,
                "operator": found.operator,
                "source": "tfl",
                "feed_version": "TfL BikePoint API",
                "station": normalized,
                "retrieved_at": _now_iso(),
                "note": AVAILABILITY_NOTE,
            }

        loaded = self._load_city(found)
        for row in loaded["stations"]:
            if row["station_id"] == raw_id:
                meta = loaded["meta"]
                return {
                    "ok": True,
                    "city": found.key,
                    "city_name": found.name,
                    "operator": found.operator,
                    "source": "gbfs",
                    "feed_version": meta.get("feed_version"),
                    "station": row,
                    "feed_ttl_seconds": meta.get("ttl_seconds"),
                    "feed_last_updated": meta.get("last_updated"),
                    "ebikes_source": meta.get("ebikes_source"),
                    "retrieved_at": _now_iso(),
                    "note": AVAILABILITY_NOTE,
                }
        raise BikeShareError(
            f"Station {raw_id!r} was not found in {found.name}. Station ids are "
            "case-sensitive; call bikeshare_stations to list ids.",
            reason="not_found",
        )


def _http_error(source: str, status: int) -> BikeShareError:
    if status == 404:
        reason = "not_found"
    elif status in (401, 403):
        reason = "auth_failed"
    elif status == 429:
        reason = "rate_limited"
    elif status == 400:
        reason = "bad_request"
    else:
        reason = "http"
    return BikeShareError(f"{source}: HTTP {status}.", reason=reason, status=status)
