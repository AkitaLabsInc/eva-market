"""Core service for the brewery-desk plugin.

Brewery directory data from Open Brewery DB, read-only over HTTPS with the
Python standard library only:

- ``GET /v1/breweries`` with filters (by_name, by_city, by_state, by_country,
  by_type, by_postal, page, per_page)
- ``GET /v1/breweries/search?query=`` (partial, case-insensitive name search)
- ``GET /v1/breweries/{id}``
- ``GET /v1/breweries/meta`` (documented in status, not called by a tool)

Open Brewery DB is a free, keyless, community-maintained dataset of breweries,
cideries, brewpubs and some bottleshops/beer gardens. US coverage is strongest
and international coverage is uneven. It is not a bar or cafe inventory, carries
no hours/menus/tour details, and can be stale — verify before travelling.

Invalid filter values make the API answer with HTTP 302 to its homepage rather
than a JSON error; the plugin detects the redirect and reports ``invalid_filter``
instead of trying to parse the HTML landing page.
"""

from __future__ import annotations

import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from hermes_sdk import Services

VERIFIED_ON = "2027-01-02"

OBDB_BASE = "https://api.openbrewerydb.org/v1"
OBDB_HOST = "api.openbrewerydb.org"
OBDB_SITE = "https://www.openbrewerydb.org"

USER_AGENT = "EvaBreweryDesk/0.1 (contact@example.invalid)"

DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 4 * 1024 * 1024

DEFAULT_LIMIT = 10
MIN_LIMIT = 1
MAX_LIMIT = 25

BREWERY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{1,62}[A-Za-z0-9]$")
POSTAL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{1,14}$")

# by_type values. The first ten are listed in the Open Brewery DB docs
# (https://www.openbrewerydb.org/documentation); taproom, cidery and beergarden
# appear in the live dataset and were accepted by by_type on 2027-01-02 even
# though the docs omit them. An unknown value redirects to the homepage.
BREWERY_TYPES: tuple[dict[str, Any], ...] = (
    {
        "value": "micro",
        "description": "Most craft breweries; for example Samuel Adams is still considered a micro brewery.",
        "documented": True,
        "deprecated": False,
    },
    {
        "value": "nano",
        "description": "An extremely small brewery which typically only distributes locally.",
        "documented": True,
        "deprecated": False,
    },
    {
        "value": "regional",
        "description": "A regional location of an expanded brewery (for example Sierra Nevada's Asheville, NC location).",
        "documented": True,
        "deprecated": False,
    },
    {
        "value": "brewpub",
        "description": "A beer-focused restaurant or restaurant/bar with a brewery on-premise.",
        "documented": True,
        "deprecated": False,
    },
    {
        "value": "large",
        "description": "A very large brewery, likely not for visitors (for example Miller-Coors); marked deprecated in the docs.",
        "documented": True,
        "deprecated": True,
    },
    {
        "value": "planning",
        "description": "A brewery in planning or not yet opened to the public.",
        "documented": True,
        "deprecated": False,
    },
    {
        "value": "bar",
        "description": "A bar with no brewery equipment on premise; marked deprecated in the docs.",
        "documented": True,
        "deprecated": True,
    },
    {
        "value": "contract",
        "description": "A brewery that uses another brewery's equipment.",
        "documented": True,
        "deprecated": False,
    },
    {
        "value": "proprietor",
        "description": "Similar to contract brewing but refers more to a brewery incubator.",
        "documented": True,
        "deprecated": False,
    },
    {
        "value": "closed",
        "description": "A location which has been closed.",
        "documented": True,
        "deprecated": False,
    },
    {
        "value": "taproom",
        "description": "A taproom; present in the live dataset and accepted by the by_type filter, though not in the docs' by_type list.",
        "documented": False,
        "deprecated": False,
    },
    {
        "value": "cidery",
        "description": "A cidery; present in the live dataset and accepted by the by_type filter, though not in the docs' by_type list.",
        "documented": False,
        "deprecated": False,
    },
    {
        "value": "beergarden",
        "description": "A beer garden; present in the live dataset and accepted by the by_type filter, though not in the docs' by_type list.",
        "documented": False,
        "deprecated": False,
    },
)
_TYPE_VALUES = {item["value"] for item in BREWERY_TYPES}


class BreweryError(RuntimeError):
    """One Open Brewery DB request or input that could not be answered."""

    def __init__(
        self, message: str, *, reason: str = "error", status: int | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# ── settings and time ─────────────────────────────────────────────────────────


def _setting(services: Services, key: str, default: Any = None) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _timeout(services: Services) -> int:
    raw = _setting(services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_SECONDS
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_now() -> str:
    return _utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


# ── generic helpers ───────────────────────────────────────────────────────────


def _clean_text(value: Any) -> str:
    return " ".join(str(value if value is not None else "").split())


def _clip(value: Any, limit: int = 300) -> str:
    text = _clean_text(value)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _coord(value: Any, low: float, high: float) -> float | None:
    number = _as_float(value)
    if number is None or number < low or number > high:
        return None
    return number


def _safe_website(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text or len(text) > 600:
        return None
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return None
    return text


def _error_message(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    if not text:
        return ""
    if text.startswith("<"):
        return "Open Brewery DB returned an HTML page instead of JSON"
    try:
        data = json.loads(text)
    except Exception:
        return _clip(text)
    if isinstance(data, Mapping):
        for key in ("message", "error", "detail", "errors", "info"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value)
    return _clip(text)


# ── HTTP ──────────────────────────────────────────────────────────────────────


def fetch_json(url: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> Any:
    """Send one HTTPS GET to Open Brewery DB and return parsed JSON.

    Refuses non-HTTPS URLs, hosts other than api.openbrewerydb.org, credentials
    in the URL and paths outside ``/v1/breweries``. Sends a descriptive
    User-Agent, accepts JSON, enforces a response size cap, detects the API's
    redirect-to-homepage on invalid filter values, and maps HTTP, network, size
    and JSON failures to :class:`BreweryError`.
    """
    parsed = urllib.parse.urlsplit(str(url or ""))
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username
        or parsed.password
        or host != OBDB_HOST
        or not parsed.path.startswith("/v1/breweries")
    ):
        raise BreweryError(
            "Refusing a request that is not HTTPS to api.openbrewerydb.org/v1/breweries.",
            reason="invalid_url",
        )
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
            geturl = getattr(response, "geturl", None)
            final_url = geturl() if callable(geturl) else None
    except urllib.error.HTTPError as exc:
        try:
            error_raw = exc.read(4096)
        except Exception:
            error_raw = b""
        status = int(exc.code)
        detail = _error_message(error_raw) or str(
            getattr(exc, "reason", "") or "request failed"
        )
        if status == 404:
            reason = "not_found"
            message = f"Open Brewery DB request failed (HTTP 404): {detail}"
        elif status == 429:
            reason = "rate_limited"
            message = (
                f"Open Brewery DB rate limit hit (HTTP 429): {detail}. Slow down and "
                "retry later; use the bulk dataset for large lookups."
            )
        elif status == 400:
            reason = "bad_request"
            message = f"Open Brewery DB rejected the request (HTTP 400): {detail}"
        else:
            reason = "http_error"
            message = f"Open Brewery DB request failed (HTTP {status}): {detail}"
        raise BreweryError(message, reason=reason, status=status) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise BreweryError(
            f"Open Brewery DB request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if final_url:
        final = urllib.parse.urlsplit(str(final_url))
        if (
            (final.hostname or "").lower() != host
            or final.path.rstrip("/") != parsed.path.rstrip("/")
        ):
            raise BreweryError(
                "Open Brewery DB redirected the request instead of returning JSON; "
                "a filter value was probably rejected (by_state needs the full state "
                "name, and by_type needs a known type value).",
                reason="invalid_filter",
            )
    if len(raw) > MAX_BODY_BYTES:
        raise BreweryError(
            f"Open Brewery DB response exceeded the size cap ({MAX_BODY_BYTES} bytes).",
            reason="response_too_large",
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BreweryError(
            "Open Brewery DB returned invalid JSON.", reason="invalid_response"
        ) from exc


def _get_json(services: Services, url: str) -> Any:
    return fetch_json(url, timeout=_timeout(services))


# ── validation ────────────────────────────────────────────────────────────────


def _validate_limit(limit: Any) -> int:
    if limit is None:
        return DEFAULT_LIMIT
    if isinstance(limit, bool) or (isinstance(limit, float) and not limit.is_integer()):
        raise BreweryError(
            f"limit must be between {MIN_LIMIT} and {MAX_LIMIT}.",
            reason="invalid_limit",
        )
    try:
        value = int(limit)
    except (TypeError, ValueError) as exc:
        raise BreweryError(
            f"limit must be between {MIN_LIMIT} and {MAX_LIMIT}.",
            reason="invalid_limit",
        ) from exc
    if value < MIN_LIMIT or value > MAX_LIMIT:
        raise BreweryError(
            f"limit must be between {MIN_LIMIT} and {MAX_LIMIT}.",
            reason="invalid_limit",
        )
    return value


def _clean_filter(value: Any, name: str, max_len: int = 80) -> str | None:
    if value is None:
        return None
    text = _clean_text(value)
    if not text:
        return None
    if len(text) > max_len:
        raise BreweryError(
            f"{name} is too long (max {max_len} characters).",
            reason=f"invalid_{name}",
        )
    if not all(ch.isprintable() for ch in text):
        raise BreweryError(
            f"{name} contains control characters.", reason=f"invalid_{name}"
        )
    return text


def _validate_state(state: Any) -> str | None:
    text = _clean_filter(state, "state")
    if text is None:
        return None
    if len(text) == 2 and text.isalpha():
        raise BreweryError(
            "state must be the full state or province name, not a two-letter "
            f"abbreviation (use 'New York', not '{text.upper()}').",
            reason="invalid_state",
        )
    return text


def _validate_type(brewery_type: Any) -> str | None:
    text = _clean_filter(brewery_type, "type", 40)
    if text is None:
        return None
    value = text.lower()
    if value not in _TYPE_VALUES:
        allowed = ", ".join(item["value"] for item in BREWERY_TYPES)
        raise BreweryError(
            f"type must be one of: {allowed}.", reason="invalid_type"
        )
    return value


def _validate_postal(postal: Any) -> str | None:
    text = _clean_filter(postal, "postal", 20)
    if text is None:
        return None
    if not POSTAL_RE.match(text):
        raise BreweryError(
            "postal must be 2-16 characters: letters, digits, spaces, underscore "
            "or hyphen (for example '90210' or 'K1A 0B1').",
            reason="invalid_postal",
        )
    return text


def _validate_id(brewery_id: Any) -> str:
    text = str(brewery_id or "").strip()
    if not BREWERY_ID_RE.match(text):
        raise BreweryError(
            "brewery id must be 3-64 characters: letters, digits or hyphen.",
            reason="invalid_id",
        )
    return text


# ── normalization ─────────────────────────────────────────────────────────────


def _state_of(raw: Mapping[str, Any]) -> str:
    return _clean_text(raw.get("state_province")) or _clean_text(raw.get("state"))


def _normalize_row(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    brewery_id = _clean_text(raw.get("id"))
    name = _clean_text(raw.get("name"))
    if not brewery_id or not name:
        return None
    out: dict[str, Any] = {"id": brewery_id, "name": name}
    btype = _clean_text(raw.get("brewery_type")).lower()
    if btype:
        out["type"] = btype
    address = _clean_text(raw.get("address_1"))
    if address:
        out["address"] = address
    city = _clean_text(raw.get("city"))
    if city:
        out["city"] = city
    state = _state_of(raw)
    if state:
        out["state"] = state
    postal = _clean_text(raw.get("postal_code"))
    if postal:
        out["postal"] = postal
    country = _clean_text(raw.get("country"))
    if country:
        out["country"] = country
    lat = _coord(raw.get("latitude"), -90.0, 90.0)
    if lat is not None:
        out["lat"] = lat
    lon = _coord(raw.get("longitude"), -180.0, 180.0)
    if lon is not None:
        out["lon"] = lon
    phone = _clean_text(raw.get("phone"))
    if phone:
        out["phone"] = phone
    website = _safe_website(raw.get("website_url"))
    if website:
        out["website"] = website
    return out


def _normalize_detail(raw: Any) -> dict[str, Any]:
    base = _normalize_row(raw)
    if base is None:
        raise BreweryError(
            "Open Brewery DB returned a brewery without an id or name.",
            reason="invalid_response",
        )
    out = dict(base)
    for key in ("address_2", "address_3"):
        text = _clean_text(raw.get(key))
        if text:
            out[key] = text
    province = _clean_text(raw.get("state_province"))
    if province:
        out["state_province"] = province
    out["api_url"] = (
        f"{OBDB_BASE}/breweries/{urllib.parse.quote(base['id'], safe='')}"
    )
    out["source"] = "openbrewerydb"
    out["fetched_at"] = _iso_now()
    return out


# ── public service functions ──────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    return {
        "ok": True,
        "plugin": "brewery-desk",
        "source": "Open Brewery DB",
        "base_url": OBDB_BASE,
        "site": OBDB_SITE,
        "keyless": True,
        "verified_on": VERIFIED_ON,
        "timeout_seconds": _timeout(services),
        "tools": ["brewery_status", "brewery_search", "brewery_detail", "brewery_types"],
        "endpoints": {
            "list": "GET https://api.openbrewerydb.org/v1/breweries?by_name=&by_city=&by_state=&by_country=&by_type=&by_postal=&page=&per_page=",
            "search": "GET https://api.openbrewerydb.org/v1/breweries/search?query=&page=&per_page=",
            "detail": "GET https://api.openbrewerydb.org/v1/breweries/{id}",
            "meta": "GET https://api.openbrewerydb.org/v1/breweries/meta",
            "autocomplete": "GET /v1/breweries/autocomplete?query= redirects (301) to /v1/breweries/search?query=; the plugin uses /search",
        },
        "coverage": {
            "scope": (
                "Breweries, cideries, brewpubs and some bottleshops/beer gardens "
                "worldwide — a directory of production locations, not a bar or cafe "
                "inventory. No hours, menus, tours, ratings or availability."
            ),
            "dataset_total_verified": 12875,
            "us_share": "8,476 of 12,875 entries (65.8%) are United States per the dataset README stats updated 2026-12-31.",
            "strongest": "United States; state coverage varies widely (California 919, Washington 530, Colorado 450, New York 420).",
            "international": (
                "Uneven: Germany 1,447; Netherlands 841; Australia 514; Belgium 478; "
                "Canada 283; New Zealand 243; South Africa 104; Portugal 72; Ireland "
                "70; Finland 68; England 62; South Korea 62; many countries have only "
                "a handful of entries."
            ),
            "completeness": (
                "Dataset README reports 81.0% overall completeness (name/type/city/"
                "state/postal/country 100%, address 94%, website 89%, coordinates 88%, "
                "phone 87%). Treat missing fields as unknown, not false."
            ),
        },
        "rate_limits": (
            "Docs say no sign-ups, API keys or rate limits. Live responses on "
            "2027-01-02 carried x-ratelimit-limit: 120 and x-ratelimit-remaining "
            "headers (window not documented), so self-throttle and do not crawl. "
            "The docs ask clients to download the bulk dataset instead of enumerating "
            "API pages; this plugin makes one request per call and caps results at 25."
        ),
        "rate_limit_notes": [
            "One GET per brewery_search / brewery_detail call; no retries or loops.",
            "headers observed: x-ratelimit-limit: 120, x-ratelimit-remaining: 119 → 119 on consecutive calls.",
            "Invalid filter values return HTTP 302 to https://api.openbrewerydb.org/ rather than a JSON error; urllib follows redirects, so fetch_json checks the final URL and reports invalid_filter.",
        ],
        "licensing": (
            "The openbrewerydb/openbrewerydb repository (dataset and code) carries an "
            "MIT License (checked 2027-01-02); the site describes the data as free and "
            "open-source. Attribute Open Brewery DB and link to "
            "https://www.openbrewerydb.org/ when reusing the data."
        ),
        "caveats": [
            "Community-maintained dataset: entries can be stale, closed, duplicated or misclassified; a 'closed' type exists and should not be suggested for a visit.",
            "Not a bar or cafe inventory. The dataset mixes production breweries, brewpubs, taprooms, cideries and beer gardens; bars/cafes are not systematically covered.",
            "US coverage is strongest (~66% of entries) and international coverage is uneven; absence from the dataset does not mean a brewery does not exist.",
            "by_state requires the full state/province name with no abbreviations (use 'New York', not 'NY').",
            "by_name and /search match brewery names only (partial, case-insensitive), not cities, beer styles or menu items.",
            "by_type accepts the documented values plus taproom, cidery and beergarden (observed live); docs mark large and bar as deprecated.",
            "No hours, menus, tours, reservations or current operating status. Phone, website, address and coordinates may be missing or stale: verify before travelling or calling.",
            "Responsible enjoyment: this is a discovery directory, not alcohol promotion. Respect the legal drinking age, local rules, and never drink and drive.",
        ],
        "verified_notes": [
            "GET /v1/breweries?per_page=3&page=1 returned 200 with a JSON array of 3 entries (id UUID, name, brewery_type, address_1..3, city, state_province, postal_code, country, longitude, latitude, phone, website_url, deprecated state/street).",
            "GET /v1/breweries?by_city=toronto&per_page=2 returned 200 (Canada entries); by_state=New%20York returned 200; by_state=NY returned 302 to the homepage.",
            "GET /v1/breweries?by_type=micro returned 200; bogus and field values returned 302 to the homepage; taproom, cidery and beergarden returned 200.",
            "GET /v1/breweries?by_name=Dog&per_page=3 returned 200 with partial matches ('2 Dogz and A Guy Brewing', 'Alpine Dog Brewing Co', 'Bad Bulldogs Brewery').",
            "GET /v1/breweries/search?query=dog&per_page=3 returned 200 with matching entries; GET /v1/breweries/autocomplete?query=dog returned 301 to /search.",
            "GET /v1/breweries/{id} returned 200 for an id from the list; an unknown id returned an HTML 404 page.",
            "GET /v1/breweries/meta returned 200 with total 12875 and by_state / by_type / by_city / by_country breakdowns.",
            "Response headers carried x-ratelimit-limit: 120 and x-ratelimit-remaining.",
        ],
        "responsible_use": (
            "Use for local discovery and trip planning only. Do not present listings "
            "as endorsements or promotions of drinking; remind about legal drinking "
            "age and not drinking and driving when relevant."
        ),
    }


def search(
    services: Services,
    *,
    query: Any = None,
    city: Any = None,
    state: Any = None,
    country: Any = None,
    brewery_type: Any = None,
    postal: Any = None,
    limit: Any = None,
) -> dict[str, Any]:
    name = _clean_filter(query, "query")
    city_v = _clean_filter(city, "city")
    state_v = _validate_state(state)
    country_v = _clean_filter(country, "country")
    type_v = _validate_type(brewery_type)
    postal_v = _validate_postal(postal)
    limit_v = _validate_limit(limit)

    filters: dict[str, str] = {}
    if name:
        filters["query"] = name
    if city_v:
        filters["city"] = city_v
    if state_v:
        filters["state"] = state_v
    if country_v:
        filters["country"] = country_v
    if type_v:
        filters["type"] = type_v
    if postal_v:
        filters["postal"] = postal_v
    if not filters:
        raise BreweryError(
            "Provide at least one filter: query (brewery name), city, state, "
            "country, type or postal.",
            reason="missing_filter",
        )

    per_page = str(limit_v + 1)
    structured = any([city_v, state_v, country_v, type_v, postal_v])
    if name and not structured:
        endpoint = "search"
        params = {"query": name, "per_page": per_page, "page": "1"}
        url = f"{OBDB_BASE}/breweries/search?{urllib.parse.urlencode(params)}"
    else:
        endpoint = "list"
        params: dict[str, str] = {}
        if name:
            params["by_name"] = name
        if city_v:
            params["by_city"] = city_v
        if state_v:
            params["by_state"] = state_v
        if country_v:
            params["by_country"] = country_v
        if type_v:
            params["by_type"] = type_v
        if postal_v:
            params["by_postal"] = postal_v
        params["per_page"] = per_page
        params["page"] = "1"
        url = f"{OBDB_BASE}/breweries?{urllib.parse.urlencode(params)}"

    data = _get_json(services, url)
    if not isinstance(data, list):
        raise BreweryError(
            "Open Brewery DB returned a non-list response for a brewery search.",
            reason="invalid_response",
        )
    normalized = [row for row in (_normalize_row(raw) for raw in data) if row]
    results = normalized[:limit_v]
    has_more = len(normalized) > limit_v
    notes: list[str] = []
    if not results:
        notes.append(
            "No breweries matched. Name search is partial and case-insensitive; "
            "by_state needs the full state/province name (for example 'New York', "
            "not 'NY'); international coverage is uneven."
        )
    elif has_more:
        notes.append(
            f"Showing the first {limit_v} results; more matches exist. Narrow the "
            f"filters or raise limit (max {MAX_LIMIT})."
        )
    notes.append(
        "Community-maintained data: verify hours, address and whether the location "
        "is open before visiting; not a bar/cafe inventory."
    )

    return {
        "source": "openbrewerydb",
        "endpoint": endpoint,
        "filters": filters,
        "count": len(results),
        "limit": limit_v,
        "has_more": has_more,
        "results": results,
        "fetched_at": _iso_now(),
        "notes": notes,
    }


def detail(services: Services, brewery_id: Any) -> dict[str, Any]:
    bid = _validate_id(brewery_id)
    url = f"{OBDB_BASE}/breweries/{urllib.parse.quote(bid, safe='')}"
    data = _get_json(services, url)
    if not isinstance(data, Mapping):
        raise BreweryError(
            "Open Brewery DB returned no brewery object.", reason="invalid_response"
        )
    result = _normalize_detail(data)
    result["notes"] = [
        "Community-maintained entry: verify hours, address, phone and whether it is open before visiting.",
        "Open Brewery DB is a directory of production locations and some bars/taprooms — it is not a bar or cafe inventory and carries no menus, hours, tours or reservations.",
    ]
    return result


def types(services: Services) -> dict[str, Any]:
    return {
        "source": "openbrewerydb",
        "verified_on": VERIFIED_ON,
        "count": len(BREWERY_TYPES),
        "types": [dict(item) for item in BREWERY_TYPES],
        "documented_filter_values": [
            item["value"] for item in BREWERY_TYPES if item["documented"]
        ],
        "extra_observed_values": [
            item["value"] for item in BREWERY_TYPES if not item["documented"]
        ],
        "notes": [
            "Use the value as the `type` argument of brewery_search (sent as by_type).",
            "taproom, cidery and beergarden appear in the live dataset and were accepted by by_type on 2027-01-02, but the docs' by_type list omits them.",
            "large and bar are marked deprecated in the docs.",
            "An unknown type value makes Open Brewery DB redirect to its homepage; the plugin rejects it before calling and reports invalid_type.",
        ],
    }
