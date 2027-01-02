"""NPS API v1, Recreation.gov RIDB and Parks Canada links for parks-desk.

Sources verified live on 2027-01-02:
- NPS API v1 (https://developer.nps.gov/api/v1): a keyless GET of /parks,
  /campgrounds or /alerts returns HTTP 403 with
  ``{"error": {"code": "API_KEY_MISSING", "message": "..."}}``. With the shared
  DEMO_KEY, /parks, /campgrounds and /alerts returned HTTP 200 and the response
  shapes used below; DEMO_KEY hit HTTP 429 ``OVER_RATE_LIMIT`` quickly, so a real
  free key is required in practice. /parks/{id} paths are 404; use
  ``/parks?parkCode=`` for details and ``/campgrounds?id=`` for campgrounds.
- Recreation.gov RIDB API v1 (https://ridb.recreation.gov/api/v1): keyless
  /recareas and /facilities return HTTP 401 ``{"error":"Unauthorized Access"}``;
  /recreationareas returns HTTP 404 (the live Swagger path is /recareas).
  Parameters and response fields were read from the live
  https://ridb.recreation.gov/shared/swagger/ridb.yaml (Apikey header, query,
  limit <= 50, state, full; RECDATA + METADATA envelope). Authenticated calls
  were not exercised from this host because no RIDB key was configured.
- Parks Canada: Open Government Canada CKAN package_search (2027-01-02) lists
  600 Parks Canada datasets (attendance, fees, boundaries, monitoring) but no
  clean national park/campground registry or real-time facility API. The plugin
  therefore returns link-only registry entries for https://www.pc.gc.ca/en/pn-np
  and https://reservation.pc.gc.ca/ and discloses that limitation.

Production HTTP uses ``urllib_fetch`` only: fixed HTTPS base URLs, no redirects,
timeouts, a descriptive User-Agent and a 4 MB response cap. Tests inject a fake
fetcher or monkeypatch ``urllib_fetch``; no network calls occur in tests.
"""

from __future__ import annotations

import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable, Mapping

USER_AGENT = (
    "EvaParksDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; "
    "Akita Labs; contact@example.invalid)"
)
NPS_BASE = "https://developer.nps.gov/api/v1"
NPS_KEY_URL = "https://www.nps.gov/subjects/developer/get-started.htm"
RIDB_BASE = "https://ridb.recreation.gov/api/v1"
RIDB_KEY_URL = "https://ridb.recreation.gov/docs"
RIDB_SWAGGER_URL = "https://ridb.recreation.gov/shared/swagger/ridb.yaml"
PARKS_CANADA_NP_URL = "https://www.pc.gc.ca/en/pn-np"
PARKS_CANADA_RES_URL = "https://reservation.pc.gc.ca/"
CKAN_PARKS_SEARCH_URL = "https://open.canada.ca/data/api/3/action/package_search"

DEFAULT_TIMEOUT = 20.0
MIN_TIMEOUT = 5.0
MAX_TIMEOUT = 60.0
MAX_BODY_BYTES = 4 * 1024 * 1024
DEFAULT_LIMIT = 10
MAX_LIMIT = 25
RIDB_MAX_LIMIT = 50
MAX_QUERY_LEN = 120
VERIFIED_ON = "2027-01-02"

_STATE_RE = re.compile(r"^[A-Za-z]{2}$")
_PARK_CODE_RE = re.compile(r"^[A-Za-z0-9]{2,20}$")
_RIDB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_TAG_RE = re.compile(r"<[^>]+>")
_CAMEL_RE = re.compile(r"(?<!^)(?=[A-Z])")

_AMENITY_PRIORITY = (
    "toilets",
    "potableWater",
    "showers",
    "dumpStation",
    "campStore",
    "firewoodForSale",
    "foodStorageLockers",
    "cellPhoneReception",
    "internetConnectivity",
    "trashRecyclingCollection",
    "staffOrVolunteerHostOnsite",
    "amphitheater",
    "laundry",
    "iceAvailableForSale",
)

_CANADA_REGISTRY: tuple[dict[str, Any], ...] = (
    {
        "source": "parks_canada",
        "id": "parks-canada-national-parks",
        "name": "Parks Canada — National Parks",
        "type": "national_parks_registry_link",
        "country": "CA",
        "state": None,
        "description_short": (
            "Official Parks Canada directory of national parks, national historic "
            "sites and marine conservation areas. Link-only: no clean machine-readable "
            "park/campground API was verified."
        ),
        "url": PARKS_CANADA_NP_URL,
        "lat": None,
        "lon": None,
        "link_only": True,
    },
    {
        "source": "parks_canada",
        "id": "parks-canada-reservations",
        "name": "Parks Canada Reservations",
        "type": "reservation_site_link",
        "country": "CA",
        "state": None,
        "description_short": (
            "Official Parks Canada reservation service for campsites, roofed "
            "accommodation and day-use experiences. Link-only: check live "
            "availability, fees and closures on the reservation site."
        ),
        "url": PARKS_CANADA_RES_URL,
        "lat": None,
        "lon": None,
        "link_only": True,
    },
)


class StoreError(RuntimeError):
    """An expected failure surfaced to the model as a ToolError."""

    def __init__(
        self, message: str, *, reason: str = "unavailable", status: int | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def urllib_fetch(
    url: str,
    *,
    method: str = "GET",
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[int, dict[str, str], bytes]:
    """Fetch one fixed HTTPS URL. HTTP errors are returned as (status, headers, body)."""
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError:
        raise StoreError("invalid request URL", reason="invalid_url") from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or port not in (None, 443)
    ):
        raise StoreError("refused a non-HTTPS or credentialed URL", reason="invalid_url")
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json, */*;q=0.5"}
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
    request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=float(timeout)) as response:
            data = response.read(MAX_BODY_BYTES + 1)
            if len(data) > MAX_BODY_BYTES:
                raise StoreError(
                    "upstream response exceeded the size limit; narrow the query or limit",
                    reason="too_large",
                )
            resp_headers = {
                str(k).lower(): str(v) for k, v in response.headers.items()
            }
            return int(response.status), resp_headers, data
    except urllib.error.HTTPError as exc:
        try:
            error_raw = exc.read(4096)
        except Exception:  # noqa: BLE001 - best-effort error body
            error_raw = b""
        try:
            resp_headers = {
                str(k).lower(): str(v) for k, v in (exc.headers or {}).items()
            }
        except Exception:  # noqa: BLE001
            resp_headers = {}
        return int(exc.code), resp_headers, error_raw
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise StoreError(
            f"network request failed: {type(exc).__name__}", reason="network"
        ) from None


# ── helpers ────────────────────────────────────────────────────────────────────


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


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


def _clamp(value: Any, default: int, low: int, high: int) -> int:
    number = _int_or_none(value)
    return default if number is None else max(low, min(number, high))


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _clip(value: Any, limit: int = 300) -> str:
    text = _clean_text(value)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _strip_html(value: Any) -> str:
    text = _TAG_RE.sub(" ", str(value or ""))
    text = html.unescape(text)
    text = _TAG_RE.sub(" ", text)
    return " ".join(text.split())


def _safe_https_url(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text or len(text) > 1200:
        return None
    if not text.lower().startswith("https://"):
        return None
    return text


def _clean_query(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) > MAX_QUERY_LEN:
        raise StoreError(
            f"query is too long (max {MAX_QUERY_LEN} characters)",
            reason="invalid_arguments",
        )
    if _CONTROL_RE.search(text):
        raise StoreError("query contains control characters", reason="invalid_arguments")
    return " ".join(text.split())


def _country(value: Any) -> str:
    code = str(value or "us").strip().lower()
    if code not in ("us", "ca"):
        raise StoreError("country must be 'us' or 'ca'", reason="invalid_arguments")
    return code


def _state_code(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if not _STATE_RE.fullmatch(text):
        raise StoreError(
            "state must be a 2-letter US state code (e.g. 'CA')",
            reason="invalid_arguments",
        )
    return text.upper()


def _source(value: Any, default: str = "all") -> str:
    code = str(value or default).strip().lower()
    if code not in ("all", "nps", "ridb"):
        raise StoreError(
            "source must be one of: all, nps, ridb", reason="invalid_arguments"
        )
    return code


def _park_code(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if not _PARK_CODE_RE.fullmatch(text):
        raise StoreError(
            "park_code must be an NPS park code such as 'yose' or 'grca'",
            reason="invalid_arguments",
        )
    return text.lower()


def _clean_id(value: Any, pattern: re.Pattern[str], label: str) -> str:
    text = str(value or "").strip()
    if not text or not pattern.fullmatch(text):
        raise StoreError(f"invalid {label}", reason="invalid_arguments")
    return text


def _setting(services: Any, key: str, default: Any = None) -> Any:
    settings = getattr(services, "settings", None)
    if settings is None:
        return default
    try:
        value = settings.get(key, default)
    except Exception:  # noqa: BLE001
        try:
            value = settings.get(key)
        except Exception:  # noqa: BLE001
            return default
    return default if value is None else value


def _error_detail(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except Exception:
        return _clip(text, 300)
    if isinstance(data, Mapping):
        err = data.get("error")
        if isinstance(err, Mapping):
            code = _clean_text(err.get("code"))
            message = ""
            for key in ("message", "detail", "error"):
                value = err.get(key)
                if isinstance(value, str) and value.strip():
                    message = _clean_text(value)
                    break
            if code and message:
                return _clip(f"{code}: {message}", 300)
            for value in (message, code):
                if value:
                    return _clip(value, 300)
        if isinstance(err, str) and err.strip():
            return _clip(err, 300)
        for key in ("message", "detail", "title", "code"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value, 300)
    return _clip(text, 300)


def _address_state(addresses: Any) -> str | None:
    if not isinstance(addresses, list):
        return None
    for entry in addresses:
        if not isinstance(entry, Mapping):
            continue
        for key in ("AddressStateCode", "stateCode", "StateCode"):
            state = _clean_text(entry.get(key)).upper()
            if state:
                return state
    return None


def _official_link(links: Any) -> str | None:
    if not isinstance(links, list):
        return None
    for entry in links:
        if not isinstance(entry, Mapping):
            continue
        kind = " ".join(
            str(entry.get(key) or "") for key in ("LinkType", "Title", "Description")
        ).casefold()
        if "official" in kind or "website" in kind:
            url = _safe_https_url(entry.get("URL"))
            if url:
                return url
    return None


def _first_named(items: Any, key: str, limit: int = 25) -> list[str]:
    names: list[str] = []
    if not isinstance(items, list):
        return names
    for entry in items:
        if not isinstance(entry, Mapping):
            continue
        name = _clean_text(entry.get(key) or entry.get("name") or entry.get("Name"))
        if name and name not in names:
            names.append(name)
        if len(names) >= limit:
            break
    return names


def _nps_contact(contacts: Any) -> dict[str, str | None] | None:
    if not isinstance(contacts, Mapping):
        return None
    phone = None
    email = None
    phones = contacts.get("phoneNumbers")
    if isinstance(phones, list):
        for entry in phones:
            if isinstance(entry, Mapping):
                phone = _clean_text(entry.get("phoneNumber")) or None
                if phone:
                    break
    emails = contacts.get("emailAddresses")
    if isinstance(emails, list):
        for entry in emails:
            if isinstance(entry, Mapping):
                email = _clean_text(entry.get("emailAddress")) or None
                if email:
                    break
    if not phone and not email:
        return None
    return {"phone": phone, "email": email}


def _nps_hours(item: Mapping[str, Any]) -> list[dict[str, Any]]:
    hours: list[dict[str, Any]] = []
    entries = item.get("operatingHours")
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            name = _clean_text(entry.get("name")) or None
            description = _clip(_strip_html(entry.get("description")), 300) or None
            if name or description:
                hours.append({"name": name, "description": description})
    if not hours:
        featured = _clip(_strip_html(item.get("featuredHours")), 300)
        if featured:
            hours.append({"name": "Featured hours", "description": featured})
    return hours[:10]


def _nps_fees(item: Mapping[str, Any]) -> list[dict[str, Any]]:
    fees: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for section in ("entranceFees", "fees", "entrancePasses"):
        entries = item.get(section)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            title = _clean_text(entry.get("title")) or None
            cost = _clean_text(entry.get("cost")) or None
            description = _clip(_strip_html(entry.get("description")), 200) or None
            key = (str(title or ""), str(cost or ""), str(description or ""))
            if not any(key) or key in seen:
                continue
            seen.add(key)
            fees.append({"title": title, "cost": cost, "description": description})
            if len(fees) >= 20:
                return fees
    return fees


def _amenities_short(amenities: Any) -> str | None:
    if not isinstance(amenities, Mapping):
        return None
    parts: list[str] = []
    for key in _AMENITY_PRIORITY:
        if key not in amenities:
            continue
        value = amenities.get(key)
        if isinstance(value, list):
            values = [_clean_text(entry) for entry in value if _clean_text(entry)]
            text = values[0] if values else ""
        else:
            text = _clean_text(value)
        if not text or text.casefold() in ("no", "none", "false", "0"):
            continue
        label = _CAMEL_RE.sub(" ", key).lower()
        parts.append(f"{label}: {text}")
        if len(parts) >= 4:
            break
    return _clip("; ".join(parts), 240) or None


def _campsite_total(campsites: Any) -> int | None:
    if isinstance(campsites, Mapping):
        for key in ("totalSites", "total", "total_sites"):
            number = _int_or_none(campsites.get(key))
            if number is not None:
                return number
    return None


class ParksStore:
    """NPS API v1, Recreation.gov RIDB v1 and the Parks Canada link registry."""

    def __init__(
        self,
        services: Any = None,
        *,
        fetcher: Callable[..., tuple[int, Mapping[str, str], bytes]] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._clock = clock or time.time
        self._timeout = self._read_timeout()
        self._nps_key, self._nps_source = self._read_key("nps_api_key", "NPS_API_KEY")
        self._ridb_key, self._ridb_source = self._read_key(
            "ridb_api_key", "RIDB_API_KEY"
        )

    # ── settings & credentials ────────────────────────────────────────────────

    def _setting(self, key: str, default: Any = None) -> Any:
        return _setting(self._services, key, default)

    def _read_timeout(self) -> float:
        raw = self._setting("timeout_seconds", DEFAULT_TIMEOUT)
        if isinstance(raw, bool):
            return DEFAULT_TIMEOUT
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return DEFAULT_TIMEOUT
        if value != value:
            return DEFAULT_TIMEOUT
        return max(MIN_TIMEOUT, min(value, MAX_TIMEOUT))

    def _read_key(self, setting_key: str, env_key: str) -> tuple[str | None, str | None]:
        """Read a key from settings, env or secrets (never logged or echoed)."""
        candidates: list[tuple[str, Callable[[], Any]]] = [
            ("settings", lambda: self._setting(setting_key, "")),
            ("env", lambda: os.environ.get(env_key, "")),
        ]
        secrets = getattr(self._services, "secrets", None)
        if secrets is not None:
            candidates.append(("secrets", lambda: secrets.get(env_key)))
            candidates.append(("secrets", lambda: secrets.get(setting_key)))
        for source, getter in candidates:
            try:
                value = getter()
            except Exception:  # noqa: BLE001
                continue
            if isinstance(value, str) and value.strip():
                return value.strip(), source
        return None, None

    def _require_key(self, provider: str) -> str:
        if provider == "nps":
            if not self._nps_key:
                raise StoreError(
                    "NPS API key is not configured. Set nps_api_key in plugin settings "
                    f"or NPS_API_KEY in the environment (free key: {NPS_KEY_URL}).",
                    reason="missing_key",
                )
            return self._nps_key
        if provider == "ridb":
            if not self._ridb_key:
                raise StoreError(
                    "Recreation.gov RIDB API key is not configured. Set ridb_api_key in "
                    "plugin settings or RIDB_API_KEY in the environment (free key: "
                    f"{RIDB_KEY_URL}).",
                    reason="missing_key",
                )
            return self._ridb_key
        raise StoreError("unknown provider", reason="invalid_arguments")

    # ── transport ──────────────────────────────────────────────────────────────

    def _request(
        self, url: str, headers: Mapping[str, str] | None = None
    ) -> tuple[int, dict[str, str], bytes]:
        fetch = self._fetcher or urllib_fetch
        try:
            result = fetch(
                url,
                method="GET",
                headers=dict(headers or {}),
                body=None,
                timeout=self._timeout,
            )
        except StoreError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise StoreError(
                f"network request failed: {type(exc).__name__}", reason="network"
            ) from None
        try:
            status, resp_headers, raw = result
        except (TypeError, ValueError):
            raise StoreError(
                "fetcher returned an invalid response", reason="bad_response"
            ) from None
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        if not isinstance(raw, (bytes, bytearray)):
            raise StoreError("fetcher returned an invalid body", reason="bad_response")
        return int(status), dict(resp_headers or {}), bytes(raw)

    def _get_json(self, url: str, headers: Mapping[str, str] | None = None) -> Any:
        status, _resp_headers, raw = self._request(url, headers=headers)
        if status >= 300:
            detail = _error_detail(raw)
            reason = {
                301: "upstream",
                302: "upstream",
                400: "bad_request",
                401: "unauthorized",
                403: "forbidden",
                404: "not_found",
                422: "bad_request",
                429: "rate_limit",
            }.get(status, "upstream")
            message = f"upstream returned HTTP {status}"
            if detail:
                message += f": {detail}"
            raise StoreError(message, reason=reason, status=status)
        if len(raw) > MAX_BODY_BYTES:
            raise StoreError(
                "upstream response exceeded the size limit; narrow the query or limit",
                reason="too_large",
            )
        try:
            return json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            raise StoreError("upstream returned invalid JSON", reason="bad_response") from None

    def _now_iso(self) -> str:
        return datetime.fromtimestamp(float(self._clock()), tz=UTC).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )

    # ── attribution & status ───────────────────────────────────────────────────

    def _attribution(self, source: str | None = None) -> dict[str, Any]:
        data: dict[str, Any] = {
            "nps": (
                "National Park Service API v1 (developer.nps.gov). U.S. federal "
                "data; check NPS terms and branding rules before reuse."
            ),
            "ridb": (
                "Recreation.gov / Recreation Information Database (RIDB). Federal "
                "agency data; Recreation.gov terms apply."
            ),
            "parks_canada": (
                "Parks Canada links only. Content is © His Majesty the King in Right "
                "of Canada; Open Government Licence – Canada where applicable."
            ),
            "note": (
                "Data is a planning aid: verify hours, fees, closures, reservations "
                "and alerts on the official source before travelling."
            ),
        }
        if source:
            data["source"] = source
        return data

    def _canada_links(self) -> list[dict[str, str]]:
        return [
            {"name": "Parks Canada — National Parks", "url": PARKS_CANADA_NP_URL},
            {"name": "Parks Canada Reservations", "url": PARKS_CANADA_RES_URL},
        ]

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "parks-desk",
            "version": "0.1.0",
            "providers": {
                "nps": {
                    "name": "NPS API v1",
                    "base_url": NPS_BASE,
                    "configured": bool(self._nps_key),
                    "key_source": self._nps_source,
                    "key_required": True,
                    "verified": True,
                    "coverage": (
                        "US National Park Service parks, campgrounds and alerts"
                    ),
                    "key_url": NPS_KEY_URL,
                    "note": (
                        "Verified live 2027-01-02: keyless /parks, /campgrounds and "
                        "/alerts returned HTTP 403 JSON with error.code=API_KEY_MISSING; "
                        "DEMO_KEY returned 200 for all three and then HTTP 429 "
                        "OVER_RATE_LIMIT. Use a free personal key and keep requests "
                        "modest. /parks/{id} returns 404; details use /parks?parkCode=."
                    ),
                },
                "ridb": {
                    "name": "Recreation.gov RIDB API v1",
                    "base_url": RIDB_BASE,
                    "configured": bool(self._ridb_key),
                    "key_source": self._ridb_source,
                    "key_required": True,
                    "verified": True,
                    "coverage": (
                        "US federal recreation areas and facilities (campgrounds, "
                        "day-use sites and more)"
                    ),
                    "key_url": RIDB_KEY_URL,
                    "swagger_url": RIDB_SWAGGER_URL,
                    "note": (
                        "Verified live 2027-01-02: keyless /recareas and /facilities "
                        "returned HTTP 401 {\"error\":\"Unauthorized Access\"} and "
                        "/recreationareas returned HTTP 404 (the live Swagger path is "
                        "/recareas). The apikey header, query/limit/state/full "
                        "parameters, RECDATA/METADATA envelope and field names come "
                        "from the live Swagger document; authenticated responses were "
                        "not exercised from this host."
                    ),
                },
                "parks_canada": {
                    "name": "Parks Canada (link-only)",
                    "available": False,
                    "link_only": True,
                    "key_required": False,
                    "verified": False,
                    "coverage": (
                        "Link-only registry for https://www.pc.gc.ca/en/pn-np and "
                        "https://reservation.pc.gc.ca/"
                    ),
                    "ckan_search_url": CKAN_PARKS_SEARCH_URL,
                    "links": self._canada_links(),
                    "note": (
                        "Open Government Canada CKAN package_search (2027-01-02) has "
                        "600 Parks Canada datasets (attendance, fees, boundaries, "
                        "monitoring, master fee list) but no clean national park / "
                        "campground registry API. Tools return link-only entries and "
                        "disclose the gap instead of fabricating park data. Ontario "
                        "Parks is covered separately by the ontario-campsites plugin."
                    ),
                },
            },
            "timeout_seconds": self._timeout,
            "limits": {
                "max_limit": MAX_LIMIT,
                "ridb_max_limit": RIDB_MAX_LIMIT,
                "max_body_bytes": MAX_BODY_BYTES,
            },
            "attribution": self._attribution(),
            "verified": VERIFIED_ON,
            "verified_notes": [
                "NPS keyless /parks?stateCode=CA returned 403 application/json with error.code API_KEY_MISSING; DEMO_KEY returned 200 for /parks, /campgrounds and /alerts; DEMO_KEY later returned 429 OVER_RATE_LIMIT.",
                "NPS /parks/yose, /parks/{uuid} and /campgrounds/{id} paths returned 404; /parks?parkCode=yose, /campgrounds?id={uuid} and /alerts?stateCode=CA returned 200 with DEMO_KEY.",
                "RIDB keyless /recareas and /facilities returned 401 {\"error\":\"Unauthorized Access\"}; /recreationareas returned 404. The live Swagger at https://ridb.recreation.gov/shared/swagger/ridb.yaml documents the apikey header plus query, limit (max 50), state and full parameters, the RECDATA/METADATA envelope and field names; authenticated calls were not exercised from this host.",
                "Open Government Canada CKAN package_search?q=parks%20canada returned 200 with 1215 matches and Parks Canada organization has 600 datasets; no clean national park/campground registry dataset was found.",
            ],
            "notes": [
                "Read-only HTTPS GET requests with fixed base URLs, urlencode, a descriptive User-Agent, per-request timeout and 4 MB response cap; no redirects, cache, telemetry, subprocesses or extra dependencies.",
                "API keys come from settings, environment or secrets (nps_api_key / NPS_API_KEY, ridb_api_key / RIDB_API_KEY), are sent only in the documented parameter/header and are never echoed in status, results or errors.",
                "Parks Canada support is link-only until a clean official park/campground dataset or API is verified; do not invent Canadian campsite details.",
                "NPS and RIDB data can lag current conditions; always check official alerts and reservation pages.",
            ],
        }

    # ── normalization ──────────────────────────────────────────────────────────

    def _normalize_nps_park(self, item: Mapping[str, Any]) -> dict[str, Any] | None:
        name = _clean_text(item.get("fullName") or item.get("name"))
        park_code = _clean_text(item.get("parkCode")).lower()
        if not name:
            return None
        row: dict[str, Any] = {
            "source": "nps",
            "id": park_code or _clean_text(item.get("id")),
            "name": name,
            "type": "park",
            "state": _clean_text(item.get("states")).upper() or None,
            "country": "US",
            "description_short": _clip(_strip_html(item.get("description")), 240) or None,
            "url": _safe_https_url(item.get("url")),
            "lat": _float_or_none(item.get("latitude")),
            "lon": _float_or_none(item.get("longitude")),
        }
        if park_code:
            row["park_code"] = park_code
        return row

    def _normalize_ridb_recarea(
        self, item: Mapping[str, Any], state_filter: str | None = None
    ) -> dict[str, Any] | None:
        rid = _clean_text(item.get("RecAreaID") or item.get("id"))
        name = _clean_text(item.get("RecAreaName") or item.get("name"))
        if not rid or not name:
            return None
        state = (
            _address_state(item.get("RECAREAADDRESS"))
            or _address_state(item.get("RecAreaAddresses"))
            or state_filter
        )
        description = _strip_html(item.get("RecAreaDescription"))
        row: dict[str, Any] = {
            "source": "ridb",
            "id": rid,
            "name": name,
            "type": "recreation_area",
            "state": state,
            "country": "US",
            "description_short": _clip(description, 240) or None,
            "url": _official_link(item.get("LINK"))
            or _safe_https_url(item.get("RecAreaReservationURL")),
            "lat": _float_or_none(item.get("RecAreaLatitude")),
            "lon": _float_or_none(item.get("RecAreaLongitude")),
        }
        if "Reservable" in item:
            row["reservable"] = bool(item.get("Reservable"))
        return row

    def _normalize_ridb_facility(
        self,
        item: Mapping[str, Any],
        state_filter: str | None = None,
        *,
        campground_only: bool = False,
    ) -> dict[str, Any] | None:
        fid = _clean_text(item.get("FacilityID") or item.get("id"))
        name = _clean_text(item.get("FacilityName") or item.get("name"))
        if not fid or not name:
            return None
        type_desc = _clean_text(item.get("FacilityTypeDescription"))
        if campground_only and not (
            "camp" in type_desc.casefold() or "campground" in name.casefold()
        ):
            return None
        parent = None
        parents = item.get("RECAREA")
        if isinstance(parents, list):
            for entry in parents:
                if isinstance(entry, Mapping):
                    parent = _clean_text(entry.get("RecAreaName")) or None
                    if parent:
                        break
        state = (
            _address_state(item.get("FACILITYADDRESS"))
            or _address_state(item.get("FacilityAddresses"))
            or state_filter
        )
        campsites = item.get("CAMPSITE")
        sites = len(campsites) if isinstance(campsites, list) and campsites else None
        reservation_url = _safe_https_url(item.get("FacilityReservationURL"))
        row: dict[str, Any] = {
            "source": "ridb",
            "id": fid,
            "name": name,
            "park": parent,
            "state": state,
            "country": "US",
            "url": _official_link(item.get("LINK")) or reservation_url,
            "reservation_url": reservation_url,
            "sites": sites,
            "amenities_short": None,
            "lat": _float_or_none(item.get("FacilityLatitude")),
            "lon": _float_or_none(item.get("FacilityLongitude")),
        }
        if type_desc:
            row["facility_type"] = type_desc
        return row

    def _normalize_nps_campground(
        self, item: Mapping[str, Any], state_filter: str | None = None
    ) -> dict[str, Any] | None:
        cg_id = _clean_text(item.get("id"))
        name = _clean_text(item.get("name"))
        if not cg_id or not name:
            return None
        park_code = _clean_text(item.get("parkCode")).lower() or None
        state = _address_state(item.get("addresses")) or state_filter
        return {
            "source": "nps",
            "id": cg_id,
            "name": name,
            "park": park_code,
            "state": state,
            "country": "US",
            "url": _safe_https_url(item.get("url")),
            "reservation_url": _safe_https_url(item.get("reservationUrl")),
            "sites": _campsite_total(item.get("campsites")),
            "amenities_short": _amenities_short(item.get("amenities")),
            "lat": _float_or_none(item.get("latitude")),
            "lon": _float_or_none(item.get("longitude")),
        }

    def _normalize_alert(self, item: Mapping[str, Any]) -> dict[str, Any] | None:
        title = _clean_text(item.get("title"))
        if not title:
            return None
        row: dict[str, Any] = {
            "park_code": _clean_text(item.get("parkCode")).lower() or None,
            "title": title,
            "category": _clean_text(item.get("category")) or None,
            "description_short": _clip(_strip_html(item.get("description")), 240) or None,
            "url": _safe_https_url(item.get("url")),
        }
        alert_id = _clean_text(item.get("id"))
        if alert_id:
            row["id"] = alert_id
        return row

    # ── Canada registry ────────────────────────────────────────────────────────

    def _canada_registry(self, query: str | None, limit: int) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        needle = (query or "").casefold()
        for entry in _CANADA_REGISTRY:
            if needle:
                haystack = " ".join(
                    str(entry.get(key) or "")
                    for key in ("id", "name", "type", "description_short")
                ).casefold()
                if needle not in haystack:
                    continue
            rows.append(dict(entry))
            if len(rows) >= limit:
                break
        return rows

    def _canada_response(self, kind: str, query: str | None = None, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
        entries = self._canada_registry(query, limit)
        note = (
            "Parks Canada is link-only: the Open Government Canada CKAN catalogue "
            "has no clean national park/campground registry or alerts feed, so this "
            "plugin returns official links to pc.gc.ca/en/pn-np and "
            "reservation.pc.gc.ca. Check those pages for current park and campsite "
            "details; Ontario Parks is covered separately by ontario-campsites."
        )
        result: dict[str, Any] = {
            "ok": True,
            "country": "ca",
            "source": "parks_canada",
            "link_only": True,
            "query": query,
            "links": self._canada_links(),
            "attribution": self._attribution("parks_canada"),
            "fetched_at": self._now_iso(),
            "notes": [note],
        }
        if kind == "search":
            result.update({"count": len(entries), "results": entries})
            if not entries:
                result["notes"].append("No Parks Canada link entry matched the query.")
        elif kind == "campgrounds":
            result.update({"count": 0, "campgrounds": [], "registry_links": entries})
            result["notes"].append(
                "No machine-readable Parks Canada campground inventory is available here."
            )
        else:
            result.update({"count": 0, "alerts": []})
            result["notes"].append(
                "No machine-readable Parks Canada alerts feed is available here; check "
                "the official park pages and reservation site for closures and warnings."
            )
        return result

    # ── search ─────────────────────────────────────────────────────────────────

    def _search_nps(
        self, query: str | None, state: str | None, limit: int
    ) -> tuple[list[dict[str, Any]], int | None]:
        key = self._require_key("nps")
        params: dict[str, str] = {
            "api_key": key,
            "limit": str(limit),
            "start": "0",
        }
        if query:
            params["q"] = query
        if state:
            params["stateCode"] = state
        url = f"{NPS_BASE}/parks?{urllib.parse.urlencode(params)}"
        data = self._get_json(url)
        if not isinstance(data, Mapping) or not isinstance(data.get("data"), list):
            raise StoreError(
                "NPS returned an unexpected parks response", reason="bad_response"
            )
        rows: list[dict[str, Any]] = []
        for item in data["data"]:
            if not isinstance(item, Mapping):
                continue
            row = self._normalize_nps_park(item)
            if row is not None:
                rows.append(row)
            if len(rows) >= limit:
                break
        return rows, _int_or_none(data.get("total"))

    def _search_ridb(
        self, query: str | None, state: str | None, limit: int
    ) -> tuple[list[dict[str, Any]], int | None]:
        key = self._require_key("ridb")
        params: dict[str, str] = {
            "limit": str(min(limit, RIDB_MAX_LIMIT)),
            "offset": "0",
            "full": "false",
        }
        if query:
            params["query"] = query
        if state:
            params["state"] = state
        url = f"{RIDB_BASE}/recareas?{urllib.parse.urlencode(params)}"
        data = self._get_json(url, headers={"apikey": key})
        if not isinstance(data, Mapping) or not isinstance(data.get("RECDATA"), list):
            raise StoreError(
                "RIDB returned an unexpected recreation areas response",
                reason="bad_response",
            )
        rows: list[dict[str, Any]] = []
        for item in data["RECDATA"]:
            if not isinstance(item, Mapping):
                continue
            row = self._normalize_ridb_recarea(item, state)
            if row is not None:
                rows.append(row)
            if len(rows) >= limit:
                break
        total = None
        metadata = data.get("METADATA")
        if isinstance(metadata, Mapping):
            results = metadata.get("RESULTS")
            if isinstance(results, Mapping):
                total = _int_or_none(results.get("TOTAL_COUNT"))
        return rows, total

    def search(
        self,
        query: Any = None,
        state: Any = None,
        country: Any = "us",
        source: Any = "all",
        limit: Any = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        q = _clean_query(query)
        c = _country(country)
        lim = _clamp(limit, DEFAULT_LIMIT, 1, MAX_LIMIT)
        if c == "ca":
            if state is not None and str(state).strip():
                raise StoreError(
                    "state is a US 2-letter code; omit it when country='ca'",
                    reason="invalid_arguments",
                )
            return self._canada_response("search", q, lim)
        st = _state_code(state)
        src = _source(source)
        if src == "all" and not self._nps_key and not self._ridb_key:
            raise StoreError(
                "No US park provider is configured. Set nps_api_key/NPS_API_KEY and/or "
                f"ridb_api_key/RIDB_API_KEY (NPS: {NPS_KEY_URL}; RIDB: {RIDB_KEY_URL}).",
                reason="missing_key",
            )
        notes: list[str] = []
        providers: dict[str, Any] = {}
        rows: list[dict[str, Any]] = []
        if src in ("all", "nps"):
            if self._nps_key:
                nps_rows, total = self._search_nps(q, st, lim)
                providers["nps"] = {"count": len(nps_rows), "total": total}
                rows.extend(nps_rows)
            elif src == "nps":
                self._require_key("nps")
            else:
                notes.append("NPS skipped: nps_api_key / NPS_API_KEY is not configured.")
        if src in ("all", "ridb"):
            if self._ridb_key:
                ridb_rows, total = self._search_ridb(q, st, lim)
                providers["ridb"] = {"count": len(ridb_rows), "total": total}
                rows.extend(ridb_rows)
            elif src == "ridb":
                self._require_key("ridb")
            else:
                notes.append(
                    "RIDB skipped: ridb_api_key / RIDB_API_KEY is not configured."
                )
        rows = rows[:lim]
        result: dict[str, Any] = {
            "ok": True,
            "country": "us",
            "source": src,
            "query": q,
            "state": st,
            "limit": lim,
            "count": len(rows),
            "results": rows,
            "providers": providers,
            "fetched_at": self._now_iso(),
            "attribution": self._attribution(),
            "notes": notes,
        }
        if not rows:
            result["notes"].append("No parks matched the query and filters.")
        return result

    # ── detail ─────────────────────────────────────────────────────────────────

    def _nps_detail(self, park_code: str) -> dict[str, Any]:
        key = self._require_key("nps")
        params = {"api_key": key, "parkCode": park_code, "limit": "1", "start": "0"}
        url = f"{NPS_BASE}/parks?{urllib.parse.urlencode(params)}"
        data = self._get_json(url)
        if not isinstance(data, Mapping) or not isinstance(data.get("data"), list):
            raise StoreError(
                "NPS returned an unexpected park detail response", reason="bad_response"
            )
        items = data["data"]
        if not items or not isinstance(items[0], Mapping):
            raise StoreError(
                f"No NPS park found for parkCode {park_code!r}.",
                reason="not_found",
                status=404,
            )
        item = items[0]
        name = _clean_text(item.get("fullName") or item.get("name"))
        url_value = _safe_https_url(item.get("url"))
        description = _clip(_strip_html(item.get("description")), 1200) or None
        result: dict[str, Any] = {
            "ok": True,
            "source": "nps",
            "id": _clean_text(item.get("parkCode")).lower() or park_code,
            "name": name,
            "type": "park",
            "state": _clean_text(item.get("states")).upper() or None,
            "country": "US",
            "description": description,
            "hours": _nps_hours(item),
            "fees": _nps_fees(item),
            "contact": _nps_contact(item.get("contacts")),
            "activities": _first_named(item.get("activities"), "name"),
            "topics": _first_named(item.get("topics"), "name", limit=15),
            "url": url_value,
            "lat": _float_or_none(item.get("latitude")),
            "lon": _float_or_none(item.get("longitude")),
            "fetched_at": self._now_iso(),
            "attribution": self._attribution("nps"),
        }
        return result

    def _ridb_single(self, data: Any, key: str) -> Mapping[str, Any] | None:
        if isinstance(data, Mapping):
            recdata = data.get("RECDATA")
            if isinstance(recdata, list):
                if not recdata:
                    return None
                first = recdata[0]
                return first if isinstance(first, Mapping) else None
            if data.get(key):
                return data
        return None

    def _ridb_detail_recarea(self, rid: str) -> dict[str, Any] | None:
        key = self._require_key("ridb")
        url = f"{RIDB_BASE}/recareas/{urllib.parse.quote(rid, safe='')}?full=true"
        try:
            data = self._get_json(url, headers={"apikey": key})
        except StoreError as exc:
            if exc.reason == "not_found":
                return None
            raise
        item = self._ridb_single(data, "RecAreaID")
        if not item:
            return None
        name = _clean_text(item.get("RecAreaName"))
        if not name:
            return None
        state = _address_state(item.get("RECAREAADDRESS")) or _address_state(
            item.get("RecAreaAddresses")
        )
        fee_text = _clip(_strip_html(item.get("RecAreaFeeDescription")), 300)
        result: dict[str, Any] = {
            "ok": True,
            "source": "ridb",
            "id": _clean_text(item.get("RecAreaID")) or rid,
            "name": name,
            "type": "recreation_area",
            "state": state,
            "country": "US",
            "description": _clip(_strip_html(item.get("RecAreaDescription")), 1200)
            or None,
            "hours": None,
            "fees": (
                [{"title": None, "cost": None, "description": fee_text}]
                if fee_text
                else []
            ),
            "contact": _ridb_contact(
                item.get("RecAreaPhone"), item.get("RecAreaEmail")
            ),
            "activities": _first_named(item.get("ACTIVITY"), "ActivityName"),
            "url": _official_link(item.get("LINK"))
            or _safe_https_url(item.get("RecAreaReservationURL"))
            or _safe_https_url(item.get("RecAreaMapURL")),
            "lat": _float_or_none(item.get("RecAreaLatitude")),
            "lon": _float_or_none(item.get("RecAreaLongitude")),
            "fetched_at": self._now_iso(),
            "attribution": self._attribution("ridb"),
        }
        return result

    def _ridb_detail_facility(self, fid: str) -> dict[str, Any] | None:
        key = self._require_key("ridb")
        url = f"{RIDB_BASE}/facilities/{urllib.parse.quote(fid, safe='')}?full=true"
        try:
            data = self._get_json(url, headers={"apikey": key})
        except StoreError as exc:
            if exc.reason == "not_found":
                return None
            raise
        item = self._ridb_single(data, "FacilityID")
        if not item:
            return None
        name = _clean_text(item.get("FacilityName"))
        if not name:
            return None
        parent = None
        parents = item.get("RECAREA")
        if isinstance(parents, list):
            for entry in parents:
                if isinstance(entry, Mapping):
                    parent = _clean_text(entry.get("RecAreaName")) or None
                    if parent:
                        break
        fee_text = _clip(_strip_html(item.get("FacilityUseFeeDescription")), 300)
        result: dict[str, Any] = {
            "ok": True,
            "source": "ridb",
            "id": _clean_text(item.get("FacilityID")) or fid,
            "name": name,
            "type": "facility",
            "facility_type": _clean_text(item.get("FacilityTypeDescription")) or None,
            "park": parent,
            "state": _address_state(item.get("FACILITYADDRESS"))
            or _address_state(item.get("FacilityAddresses")),
            "country": "US",
            "description": _clip(_strip_html(item.get("FacilityDescription")), 1200)
            or None,
            "hours": None,
            "fees": (
                [{"title": None, "cost": None, "description": fee_text}]
                if fee_text
                else []
            ),
            "contact": _ridb_contact(item.get("FacilityPhone"), item.get("FacilityEmail")),
            "activities": _first_named(item.get("ACTIVITY"), "ActivityName"),
            "url": _official_link(item.get("LINK"))
            or _safe_https_url(item.get("FacilityReservationURL"))
            or _safe_https_url(item.get("FacilityMapURL")),
            "reservation_url": _safe_https_url(item.get("FacilityReservationURL")),
            "lat": _float_or_none(item.get("FacilityLatitude")),
            "lon": _float_or_none(item.get("FacilityLongitude")),
            "fetched_at": self._now_iso(),
            "attribution": self._attribution("ridb"),
        }
        return result

    def detail(self, source: Any, id_value: Any) -> dict[str, Any]:
        src = str(source or "").strip().lower()
        if src not in ("nps", "ridb"):
            raise StoreError(
                "source must be 'nps' or 'ridb' for parks_detail",
                reason="invalid_arguments",
            )
        if src == "nps":
            if not self._nps_key:
                self._require_key("nps")
            park_code = _clean_id(id_value, _PARK_CODE_RE, "NPS park code").lower()
            return self._nps_detail(park_code)
        if not self._ridb_key:
            self._require_key("ridb")
        rid = _clean_id(id_value, _RIDB_ID_RE, "RIDB id")
        recarea = self._ridb_detail_recarea(rid)
        if recarea is not None:
            return recarea
        facility = self._ridb_detail_facility(rid)
        if facility is not None:
            return facility
        raise StoreError(
            f"No RIDB recreation area or facility found for id {rid!r}.",
            reason="not_found",
            status=404,
        )

    # ── alerts ─────────────────────────────────────────────────────────────────

    def alerts(
        self,
        country: Any = "us",
        state: Any = None,
        park_code: Any = None,
        limit: Any = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        c = _country(country)
        lim = _clamp(limit, DEFAULT_LIMIT, 1, MAX_LIMIT)
        if c == "ca":
            return self._canada_response("alerts", None, lim)
        st = _state_code(state)
        pc = _park_code(park_code)
        if not st and not pc:
            raise StoreError(
                "Provide state (2-letter US code, e.g. 'CA') or park_code (e.g. 'yose').",
                reason="invalid_arguments",
            )
        key = self._require_key("nps")
        params: dict[str, str] = {"api_key": key, "limit": str(lim), "start": "0"}
        if st:
            params["stateCode"] = st
        if pc:
            params["parkCode"] = pc
        url = f"{NPS_BASE}/alerts?{urllib.parse.urlencode(params)}"
        data = self._get_json(url)
        if not isinstance(data, Mapping) or not isinstance(data.get("data"), list):
            raise StoreError(
                "NPS returned an unexpected alerts response", reason="bad_response"
            )
        rows: list[dict[str, Any]] = []
        for item in data["data"]:
            if not isinstance(item, Mapping):
                continue
            row = self._normalize_alert(item)
            if row is not None:
                rows.append(row)
            if len(rows) >= lim:
                break
        result: dict[str, Any] = {
            "ok": True,
            "country": "us",
            "source": "nps",
            "state": st,
            "park_code": pc,
            "limit": lim,
            "count": len(rows),
            "total": _int_or_none(data.get("total")),
            "alerts": rows,
            "fetched_at": self._now_iso(),
            "attribution": self._attribution("nps"),
            "notes": [],
        }
        if not rows:
            result["notes"].append("No NPS alerts matched the filters.")
        return result

    # ── campgrounds ────────────────────────────────────────────────────────────

    def _campgrounds_nps(
        self, query: str | None, state: str | None, limit: int
    ) -> tuple[list[dict[str, Any]], int | None]:
        key = self._require_key("nps")
        params: dict[str, str] = {"api_key": key, "limit": str(limit), "start": "0"}
        if query:
            params["q"] = query
        if state:
            params["stateCode"] = state
        url = f"{NPS_BASE}/campgrounds?{urllib.parse.urlencode(params)}"
        data = self._get_json(url)
        if not isinstance(data, Mapping) or not isinstance(data.get("data"), list):
            raise StoreError(
                "NPS returned an unexpected campgrounds response",
                reason="bad_response",
            )
        rows: list[dict[str, Any]] = []
        for item in data["data"]:
            if not isinstance(item, Mapping):
                continue
            row = self._normalize_nps_campground(item, state)
            if row is not None:
                rows.append(row)
            if len(rows) >= limit:
                break
        return rows, _int_or_none(data.get("total"))

    def _campgrounds_ridb(
        self, query: str | None, state: str | None, limit: int
    ) -> tuple[list[dict[str, Any]], int | None, int]:
        key = self._require_key("ridb")
        params: dict[str, str] = {
            "limit": str(RIDB_MAX_LIMIT),
            "offset": "0",
            "full": "false",
        }
        if query:
            params["query"] = query
        if state:
            params["state"] = state
        url = f"{RIDB_BASE}/facilities?{urllib.parse.urlencode(params)}"
        data = self._get_json(url, headers={"apikey": key})
        if not isinstance(data, Mapping) or not isinstance(data.get("RECDATA"), list):
            raise StoreError(
                "RIDB returned an unexpected facilities response",
                reason="bad_response",
            )
        rows: list[dict[str, Any]] = []
        scanned = 0
        for item in data["RECDATA"]:
            if not isinstance(item, Mapping):
                continue
            scanned += 1
            row = self._normalize_ridb_facility(
                item, state, campground_only=True
            )
            if row is not None:
                rows.append(row)
            if len(rows) >= limit:
                break
        total = None
        metadata = data.get("METADATA")
        if isinstance(metadata, Mapping):
            results = metadata.get("RESULTS")
            if isinstance(results, Mapping):
                total = _int_or_none(results.get("TOTAL_COUNT"))
        return rows, total, scanned

    def campgrounds(
        self,
        query: Any = None,
        state: Any = None,
        country: Any = "us",
        source: Any = "all",
        limit: Any = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        q = _clean_query(query)
        c = _country(country)
        lim = _clamp(limit, DEFAULT_LIMIT, 1, MAX_LIMIT)
        if c == "ca":
            if state is not None and str(state).strip():
                raise StoreError(
                    "state is a US 2-letter code; omit it when country='ca'",
                    reason="invalid_arguments",
                )
            return self._canada_response("campgrounds", q, lim)
        st = _state_code(state)
        src = _source(source)
        if src == "all" and not self._nps_key and not self._ridb_key:
            raise StoreError(
                "No US park provider is configured. Set nps_api_key/NPS_API_KEY and/or "
                f"ridb_api_key/RIDB_API_KEY (NPS: {NPS_KEY_URL}; RIDB: {RIDB_KEY_URL}).",
                reason="missing_key",
            )
        notes: list[str] = []
        providers: dict[str, Any] = {}
        rows: list[dict[str, Any]] = []
        if src in ("all", "nps"):
            if self._nps_key:
                nps_rows, total = self._campgrounds_nps(q, st, lim)
                providers["nps"] = {"count": len(nps_rows), "total": total}
                rows.extend(nps_rows)
            elif src == "nps":
                self._require_key("nps")
            else:
                notes.append("NPS skipped: nps_api_key / NPS_API_KEY is not configured.")
        if src in ("all", "ridb"):
            if self._ridb_key:
                ridb_rows, total, scanned = self._campgrounds_ridb(q, st, lim)
                providers["ridb"] = {
                    "count": len(ridb_rows),
                    "total": total,
                    "scanned": scanned,
                }
                rows.extend(ridb_rows)
                if scanned:
                    notes.append(
                        "RIDB has no campground-only query parameter in the verified "
                        "schema; facilities are filtered locally by "
                        "FacilityTypeDescription or name containing 'camp' over the "
                        f"first {scanned} row(s) matching the query/state."
                    )
            elif src == "ridb":
                self._require_key("ridb")
            else:
                notes.append(
                    "RIDB skipped: ridb_api_key / RIDB_API_KEY is not configured."
                )
        rows = rows[:lim]
        result: dict[str, Any] = {
            "ok": True,
            "country": "us",
            "source": src,
            "query": q,
            "state": st,
            "limit": lim,
            "count": len(rows),
            "campgrounds": rows,
            "providers": providers,
            "fetched_at": self._now_iso(),
            "attribution": self._attribution(),
            "notes": notes,
        }
        if not rows:
            result["notes"].append("No campgrounds matched the query and filters.")
        return result


def _ridb_contact(phone: Any, email: Any) -> dict[str, str | None] | None:
    phone_text = _clean_text(phone) or None
    email_text = _clean_text(email) or None
    if not phone_text and not email_text:
        return None
    return {"phone": phone_text, "email": email_text}
