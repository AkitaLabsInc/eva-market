"""Ticketmaster Discovery API v2 event and venue lookup for the event-scout plugin.

Source: Ticketmaster Discovery API v2 (https://app.ticketmaster.com/discovery/v2/). Verified
live 2027-01-02:

- ``GET /discovery/v2/events.json`` without a key, and with an invalid ``apikey``, returns
  HTTP 401 (missing key: ``Failed to resolve API Key variable request.queryparam.apikey``;
  invalid key: ``Invalid ApiKey`` / ``oauth.v2.InvalidApiKey``).
- ``GET /discovery/v2/events/{id}.json`` and ``GET /discovery/v2/venues.json`` likewise
  return HTTP 401 without a valid key.
- The Developer Portal's Discovery API 2.0 pages document ``/discovery/v2/events`` query
  parameters ``keyword``, ``city``, ``stateCode``, ``countryCode``, ``classificationName``,
  ``startDateTime``, ``endDateTime``, ``size``, ``page``, ``sort`` (``date,asc`` is valid)
  and ``dmaId``; detail is ``/discovery/v2/events/{id}``. Venue search documents
  ``keyword``, ``countryCode``, ``stateCode``, ``latlong``/``radius``/``unit``, ``size``,
  ``page`` and ``sort``, but **not** ``city`` in its parameter table (some third-party specs
  include it); this plugin sends ``city`` and additionally filters returned venues by city
  client-side.
- Deep paging: Ticketmaster only supports retrieving the first 1000 items,
  ``size * page < 1000``. Default quota is 5000 calls/day; the Getting Started page says 5
  requests/second while the FAQ says 2 requests/second (both fetched 2027-01-02).
- Ticketmaster General Terms of Use (last updated June 27, 2023): Event Content is owned by
  the organizers and/or Ticketmaster; do not cache or store Event Content except for
  reasonable periods and remove it within 24 hours when the owner asks; do not replicate
  Ticketmaster.com or sell/sublicense API access; comply with Ticketmaster branding and
  attribution. Show Ticketmaster attribution and link to the official ticket page.

Authenticated 200 responses were not live-probed without a key. Field normalization follows
the published Discovery API v2 schema and handles missing fields defensively.

The store accepts an injected ``fetcher(url, headers)`` returning decoded JSON so tests
never touch the network. Production uses stdlib ``urllib`` with a timeout, a descriptive
User-Agent and ``urllib.parse.urlencode``. The API key is sent only to
app.ticketmaster.com as the ``apikey`` query parameter and is redacted from every error
message; results and status output never include it.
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
from datetime import UTC, date, datetime
from typing import Any, Callable

PLUGIN_NAME = "event-scout"
PLUGIN_VERSION = "0.1.0"
TOOLSET = "event-scout"
USER_AGENT = "EvaEventScout/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"

API_BASE = "https://app.ticketmaster.com/discovery/v2"
EVENTS_URL = f"{API_BASE}/events.json"
VENUES_URL = f"{API_BASE}/venues.json"
API_ROOT = f"{API_BASE}/"

KEY_ENV = "TICKETMASTER_API_KEY"
KEY_SETTING = "ticketmaster_api_key"
KEY_SIGNUP_URL = "https://developer-account.ticketmaster.com/user/register"
DOCS_URL = "https://developer.ticketmaster.com/products-and-docs/apis/discovery-api/v2/"
TERMS_URL = "https://developer.ticketmaster.com/support/terms-of-use/"

MAX_BODY_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 120
DEFAULT_LIMIT = 20
MAX_LIMIT = 50
DEFAULT_PAGE = 0
MAX_PAGE = 999
DEEP_PAGING_LIMIT = 1000
MAX_KEYWORD_LENGTH = 120
MAX_CITY_LENGTH = 100
MAX_STATE_LENGTH = 3
MAX_CLASSIFICATION_LENGTH = 80
MAX_ID_LENGTH = 64

DEFAULTS: dict[str, Any] = {
    "ticketmaster_api_key": "",
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
}

ATTRIBUTION = (
    "Event data provided by Ticketmaster (Discovery API v2). Event Content is owned by "
    "the organizers and/or Ticketmaster; display Ticketmaster attribution and link to the "
    "official ticket page."
)
SEARCH_NOTE = (
    "Event data may change or be cancelled; confirm date, time, venue, pricing and "
    "availability on the official venue or ticket link before relying on it."
)
EMPTY_SEARCH_NOTE = (
    "No events matched this search. Try broader dates, a nearby city or fewer filters; "
    "Ticketmaster coverage varies by region and market. " + SEARCH_NOTE
)
DETAIL_NOTE = (
    "Event details may change or be cancelled; confirm date, time, venue, pricing and "
    "ticket availability on the official venue or ticket link before relying on it."
)
VENUES_NOTE = (
    "Venue records come from Ticketmaster and may be incomplete; confirm address, access "
    "and event schedule on the official venue or ticket link."
)
EMPTY_VENUES_NOTE = (
    "No venues matched this search. Try a broader keyword or another city. " + VENUES_NOTE
)
EMPTY_VENUES_CITY_NOTE = (
    "No venues matched this search. The official Ticketmaster venue-search parameter table "
    "(checked 2027-01-02) does not document `city`; this plugin sends it and filters "
    "returned venues by city client-side, so try a keyword or a known city spelling. "
    + VENUES_NOTE
)

# Friendly aliases mapped to Ticketmaster's documented segment names. Any other value is
# passed through as a direct Ticketmaster classificationName.
CLASSIFICATION_ALIASES: dict[str, str] = {
    "music": "Music",
    "sports": "Sports",
    "arts&theatre": "Arts & Theatre",
    "arts & theatre": "Arts & Theatre",
    "arts-theatre": "Arts & Theatre",
    "arts_theatre": "Arts & Theatre",
    "arts/theatre": "Arts & Theatre",
    "arts and theatre": "Arts & Theatre",
    "arts": "Arts & Theatre",
    "theatre": "Arts & Theatre",
    "theater": "Arts & Theatre",
    "family": "Family",
    "film": "Film",
    "miscellaneous": "Miscellaneous",
    "misc": "Miscellaneous",
}

_KEY_QUERY_RE = re.compile(r"([?&]apikey=)[^&\s'\"<>]+", re.IGNORECASE)
_EVENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_COUNTRY_RE = re.compile(r"^[A-Za-z]{2}$")
_STATE_RE = re.compile(r"^[A-Za-z0-9]{2,3}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

Fetcher = Callable[[str, dict[str, str]], Any]


class EventError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def redact(text: Any, key: str = "") -> str:
    """Strip the API key and any apikey= query parameter from user-visible text."""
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


def _bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    lowered = text.lower()
    if not (lowered.startswith("http://") or lowered.startswith("https://")):
        return None
    if any(ord(ch) < 32 for ch in text):
        return None
    return text


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _first_list_dict(value: Any) -> dict[str, Any] | None:
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                return item
    return None


def _latitude(value: Any) -> float | None:
    number = _num(value)
    if number is None or not (-90.0 <= float(number) <= 90.0):
        return None
    return float(number)


def _longitude(value: Any) -> float | None:
    number = _num(value)
    if number is None or not (-180.0 <= float(number) <= 180.0):
        return None
    return float(number)


class EventStore:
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
        raw_value = self._setting(key)
        raw = _num(raw_value)
        if raw is None or isinstance(raw_value, bool) or not float(raw).is_integer():
            value = default
        else:
            value = int(raw)
        return max(low, min(high, value))

    def _timeout_seconds(self) -> float:
        return float(
            self._int_setting(
                "request_timeout_seconds",
                DEFAULT_TIMEOUT_SECONDS,
                MIN_TIMEOUT_SECONDS,
                MAX_TIMEOUT_SECONDS,
            )
        )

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
            raise EventError(
                "Ticketmaster API key not configured (set "
                f"{KEY_SETTING} in plugin settings or {KEY_ENV}; free key: "
                f"{KEY_SIGNUP_URL}).",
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
        if code == 400:
            return f"{source}: HTTP 400 (request rejected; check search filters)"
        return f"{source}: HTTP {code}"

    def _fetch_json(self, source: str, url: str, *, key: str) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                return self._fetcher(url, headers)
            except EventError as exc:
                raise EventError(
                    redact(str(exc), key), reason=exc.reason, status=exc.status
                ) from exc
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise EventError(
                    redact(f"{source}: request failed ({type(exc).__name__})", key),
                    reason="network",
                ) from exc
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_seconds()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise EventError(f"{source}: response too large", reason="too_large")
                return json.loads(body.decode("utf-8", "replace"))
        except EventError:
            raise
        except urllib.error.HTTPError as exc:
            # Never include the request URL: the API key is a query parameter.
            raise EventError(
                redact(self._http_error_message(source, int(exc.code)), key),
                reason="http",
                status=int(exc.code),
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise EventError(
                redact(f"{source}: network error ({type(exc).__name__})", key),
                reason="network",
            ) from exc
        except (ValueError, TypeError) as exc:
            raise EventError(
                redact(f"{source}: response was not valid JSON", key),
                reason="bad_upstream_response",
            ) from exc

    # -- validation -----------------------------------------------------------

    def _text(self, value: Any, name: str, *, max_length: int) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise EventError(
                f"{name} must be text",
                reason="invalid_arguments",
            )
        text = " ".join(value.split())
        if not text:
            return None
        if len(text) > max_length:
            raise EventError(
                f"{name} must be {max_length} characters or fewer",
                reason="invalid_arguments",
            )
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
            raise EventError(
                f"{name} must not contain control characters",
                reason="invalid_arguments",
            )
        return text

    def _country(self, value: Any) -> str | None:
        text = self._text(value, "country", max_length=2)
        if text is None:
            return None
        if not _COUNTRY_RE.fullmatch(text):
            raise EventError(
                "country must be a two-letter ISO 3166-1 code such as US or CA",
                reason="invalid_arguments",
            )
        return text.upper()

    def _state(self, value: Any) -> str | None:
        text = self._text(value, "state", max_length=MAX_STATE_LENGTH)
        if text is None:
            return None
        if not _STATE_RE.fullmatch(text):
            raise EventError(
                "state must be a state/province code such as ON or NY "
                "(2-3 letters or digits)",
                reason="invalid_arguments",
            )
        return text.upper()

    def _classification(self, value: Any) -> str | None:
        text = self._text(
            value, "classification", max_length=MAX_CLASSIFICATION_LENGTH
        )
        if text is None:
            return None
        key = " ".join(text.split()).lower()
        return CLASSIFICATION_ALIASES.get(key, text)

    def _iso_date(self, value: Any, name: str) -> date | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise EventError(
                f"{name} must be an ISO date (YYYY-MM-DD)",
                reason="invalid_arguments",
            )
        text = value.strip()
        if not _DATE_RE.fullmatch(text):
            raise EventError(
                f"{name} must be an ISO date (YYYY-MM-DD)",
                reason="invalid_arguments",
            )
        try:
            return date.fromisoformat(text)
        except ValueError as exc:
            raise EventError(
                f"{name} must be a real calendar date (YYYY-MM-DD)",
                reason="invalid_arguments",
            ) from exc

    def _limit(self, value: Any) -> int:
        if value is None:
            return DEFAULT_LIMIT
        if isinstance(value, bool):
            raw: float | int | None = None
        else:
            raw = _num(value)
        if raw is None or not float(raw).is_integer():
            raise EventError(
                f"limit must be an integer between 1 and {MAX_LIMIT}",
                reason="invalid_arguments",
            )
        count = int(raw)
        if count < 1 or count > MAX_LIMIT:
            raise EventError(
                f"limit must be between 1 and {MAX_LIMIT}",
                reason="invalid_arguments",
            )
        return count

    def _page(self, value: Any) -> int:
        if value is None:
            return DEFAULT_PAGE
        if isinstance(value, bool):
            raw: float | int | None = None
        else:
            raw = _num(value)
        if raw is None or not float(raw).is_integer():
            raise EventError(
                f"page must be an integer between 0 and {MAX_PAGE}",
                reason="invalid_arguments",
            )
        page = int(raw)
        if page < 0 or page > MAX_PAGE:
            raise EventError(
                f"page must be between 0 and {MAX_PAGE}",
                reason="invalid_arguments",
            )
        return page

    def _check_paging(self, limit: int, page: int) -> None:
        if limit * page >= DEEP_PAGING_LIMIT:
            raise EventError(
                f"page {page} with limit {limit} exceeds Ticketmaster's deep-paging "
                "limit (size * page < 1000); use a smaller limit or earlier page",
                reason="invalid_arguments",
            )

    def _event_id(self, value: Any) -> str:
        if not isinstance(value, str):
            raise EventError(
                "id must be a Ticketmaster event id "
                f"(1-{MAX_ID_LENGTH} letters, digits, hyphen or underscore)",
                reason="invalid_arguments",
            )
        text = value.strip()
        if not _EVENT_ID_RE.fullmatch(text):
            raise EventError(
                "id must be a Ticketmaster event id "
                f"(1-{MAX_ID_LENGTH} letters, digits, hyphen or underscore)",
                reason="invalid_arguments",
            )
        return text

    # -- normalization --------------------------------------------------------

    def _classification_name(self, raw: dict[str, Any]) -> str | None:
        items = raw.get("classifications")
        if not isinstance(items, list):
            return None
        primary: dict[str, Any] | None = None
        first: dict[str, Any] | None = None
        for item in items:
            if not isinstance(item, dict):
                continue
            if first is None:
                first = item
            if item.get("primary") is True:
                primary = item
                break
        selected = primary or first
        if selected is None:
            return None
        for key in ("segment", "genre", "subGenre", "type", "subType"):
            level = _dict(selected.get(key))
            name = _clean(level.get("name"))
            if name:
                return name
        return None

    def _classifications_detail(self, raw: dict[str, Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        items = raw.get("classifications")
        if not isinstance(items, list):
            return out

        def level(value: Any) -> dict[str, Any] | None:
            obj = _dict(value)
            if not obj:
                return None
            return {"id": _clean(obj.get("id")), "name": _clean(obj.get("name"))}

        for item in items:
            if not isinstance(item, dict):
                continue
            out.append(
                {
                    "primary": _bool(item.get("primary")),
                    "segment": level(item.get("segment")),
                    "genre": level(item.get("genre")),
                    "sub_genre": level(item.get("subGenre")),
                    "type": level(item.get("type")),
                    "sub_type": level(item.get("subType")),
                }
            )
        return out

    def _attractions_names(self, raw: dict[str, Any]) -> list[str]:
        names: list[str] = []
        embedded = _dict(raw.get("_embedded"))
        items = embedded.get("attractions")
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                name = _clean(item.get("name"))
                if name:
                    names.append(name)
        return names

    def _attractions_detail(self, raw: dict[str, Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        embedded = _dict(raw.get("_embedded"))
        items = embedded.get("attractions")
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                name = _clean(item.get("name"))
                if not name:
                    continue
                out.append(
                    {
                        "id": _clean(item.get("id")),
                        "name": name,
                        "url": _url(item.get("url")),
                        "classification": self._classification_name(item),
                    }
                )
        return out

    def _address(self, value: Any) -> str | None:
        if isinstance(value, str):
            return _clean(value)
        obj = _dict(value)
        parts = [
            _clean(obj.get(key))
            for key in ("line1", "line2", "line3")
        ]
        joined = ", ".join(part for part in parts if part)
        return joined or None

    def _upcoming_events(self, value: Any) -> int | float | None:
        if isinstance(value, dict):
            total = 0.0
            found = False
            for item in value.values():
                number = _num(item)
                if number is None or number < 0:
                    continue
                total += float(number)
                found = True
            if not found:
                return None
            return int(total) if total.is_integer() else total
        number = _num(value)
        if number is None or number < 0:
            return None
        return int(number) if float(number).is_integer() else number

    def _venue_core(self, raw_venue: dict[str, Any]) -> dict[str, Any] | None:
        name = _clean(raw_venue.get("name"))
        venue_id = _clean(raw_venue.get("id"))
        if not name and not venue_id:
            return None
        city = _clean(_dict(raw_venue.get("city")).get("name"))
        state_obj = _dict(raw_venue.get("state"))
        state = _clean(state_obj.get("stateCode")) or _clean(state_obj.get("name"))
        country_obj = _dict(raw_venue.get("country"))
        country = _clean(country_obj.get("countryCode")) or _clean(
            country_obj.get("name")
        )
        location = _dict(raw_venue.get("location"))
        return {
            "name": name,
            "city": city,
            "state": state,
            "country": country,
            "lat": _latitude(location.get("latitude")),
            "lon": _longitude(location.get("longitude")),
        }

    def _venue_full(self, raw_venue: dict[str, Any]) -> dict[str, Any] | None:
        core = self._venue_core(raw_venue)
        if core is None:
            return None
        city_obj = _dict(raw_venue.get("city"))
        state_obj = _dict(raw_venue.get("state"))
        country_obj = _dict(raw_venue.get("country"))
        return {
            "id": _clean(raw_venue.get("id")),
            "name": core["name"],
            "type": _clean(raw_venue.get("type")) or "venue",
            "url": _url(raw_venue.get("url")),
            "address": self._address(raw_venue.get("address")),
            "city": core["city"],
            "state": core["state"],
            "state_name": _clean(state_obj.get("name")),
            "country": core["country"],
            "country_name": _clean(country_obj.get("name")),
            "postal_code": _clean(raw_venue.get("postalCode")),
            "lat": core["lat"],
            "lon": core["lon"],
            "timezone": _clean(raw_venue.get("timezone")),
            "upcoming_events": self._upcoming_events(raw_venue.get("upcomingEvents")),
        }

    def _place_core(self, raw: dict[str, Any]) -> dict[str, Any] | None:
        place = _dict(raw.get("place"))
        if not place:
            return None
        address = _dict(place.get("address"))
        city_obj = _dict(place.get("city"))
        state_obj = _dict(place.get("state"))
        country_obj = _dict(place.get("country"))
        name = _clean(place.get("name")) or _clean(address.get("line1"))
        city = _clean(city_obj.get("name"))
        state = _clean(state_obj.get("stateCode")) or _clean(state_obj.get("name"))
        country = _clean(country_obj.get("countryCode")) or _clean(
            country_obj.get("name")
        )
        if not any((name, city, state, country)):
            return None
        return {
            "name": name,
            "city": city,
            "state": state,
            "country": country,
            "lat": None,
            "lon": None,
        }

    def _place_full(self, raw: dict[str, Any]) -> dict[str, Any] | None:
        core = self._place_core(raw)
        if core is None:
            return None
        place = _dict(raw.get("place"))
        state_obj = _dict(place.get("state"))
        country_obj = _dict(place.get("country"))
        return {
            "id": None,
            "name": core["name"],
            "type": "place",
            "url": None,
            "address": self._address(place.get("address")),
            "city": core["city"],
            "state": core["state"],
            "state_name": _clean(state_obj.get("name")),
            "country": core["country"],
            "country_name": _clean(country_obj.get("name")),
            "postal_code": _clean(place.get("postalCode")),
            "lat": None,
            "lon": None,
            "timezone": _clean(place.get("timezone")),
            "upcoming_events": None,
        }

    def _event_venue_core(self, raw: dict[str, Any]) -> dict[str, Any] | None:
        embedded = _dict(raw.get("_embedded"))
        venue = self._venue_core(_first_list_dict(embedded.get("venues")) or {})
        if venue is not None:
            return venue
        return self._place_core(raw)

    def _event_venue_full(self, raw: dict[str, Any]) -> dict[str, Any] | None:
        embedded = _dict(raw.get("_embedded"))
        venue = self._venue_full(_first_list_dict(embedded.get("venues")) or {})
        if venue is not None:
            return venue
        return self._place_full(raw)

    def _price_range(self, item: dict[str, Any]) -> dict[str, Any] | None:
        minimum = _num(item.get("min"))
        maximum = _num(item.get("max"))
        if minimum is None and maximum is None:
            return None
        return {
            "min": minimum,
            "max": maximum,
            "currency": _clean(item.get("currency")),
            "type": _clean(item.get("type")),
        }

    def _price_ranges(self, raw: dict[str, Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        items = raw.get("priceRanges")
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                price = self._price_range(item)
                if price is not None:
                    out.append(price)
        return out

    def _images(self, raw: dict[str, Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        items = raw.get("images")
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                url = _url(item.get("url"))
                if not url:
                    continue
                out.append(
                    {
                        "url": url,
                        "ratio": _clean(item.get("ratio")),
                        "width": _int(item.get("width")),
                        "height": _int(item.get("height")),
                        "fallback": _bool(item.get("fallback")),
                        "attribution": _clean(item.get("attribution")),
                    }
                )
        return out

    def _best_image(self, images: list[dict[str, Any]]) -> str | None:
        if not images:
            return None
        candidates = [image for image in images if image.get("fallback") is not True]
        if not candidates:
            candidates = images
        preferred = [
            image for image in candidates if image.get("ratio") == "16_9"
        ] or candidates
        best = max(
            preferred,
            key=lambda image: (
                image.get("width") or 0,
                image.get("height") or 0,
            ),
        )
        return str(best.get("url"))

    def _date_part(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        if not any(
            key in value
            for key in (
                "localDate",
                "localTime",
                "dateTime",
                "dateTBD",
                "dateTBA",
                "timeTBA",
                "noSpecificTime",
            )
        ):
            return None
        return {
            "local_date": _clean(value.get("localDate")),
            "local_time": _clean(value.get("localTime")),
            "date_time": _clean(value.get("dateTime")),
            "date_tbd": _bool(value.get("dateTBD")),
            "date_tba": _bool(value.get("dateTBA")),
            "time_tba": _bool(value.get("timeTBA")),
            "no_specific_time": _bool(value.get("noSpecificTime")),
        }

    def _dates_detail(self, raw: dict[str, Any]) -> dict[str, Any]:
        dates = _dict(raw.get("dates"))
        status = _clean(_dict(dates.get("status")).get("code"))
        return {
            "start": self._date_part(dates.get("start")),
            "end": self._date_part(dates.get("end")),
            "timezone": _clean(dates.get("timezone")),
            "status": status.lower() if status else None,
            "span_multiple_days": _bool(dates.get("spanMultipleDays")),
        }

    def _normalize_event(
        self, raw: dict[str, Any], *, detail: bool = False
    ) -> dict[str, Any] | None:
        event_id = _clean(raw.get("id"))
        name = _clean(raw.get("name"))
        if not event_id or not name:
            return None
        dates = _dict(raw.get("dates"))
        start = _dict(dates.get("start"))
        status = _clean(_dict(dates.get("status")).get("code"))
        price_ranges = self._price_ranges(raw)
        images = self._images(raw)
        image = self._best_image(images)
        venue_core = self._event_venue_core(raw)
        classification = self._classification_name(raw)
        event: dict[str, Any] = {
            "id": event_id,
            "name": name,
            "type": _clean(raw.get("type")) or "event",
            "classification": classification,
            "date_local": _clean(start.get("localDate")),
            "time_local": _clean(start.get("localTime")),
            "date_utc": _clean(start.get("dateTime")),
            "timezone": _clean(dates.get("timezone")),
            "status": status.lower() if status else None,
            "venue": venue_core,
            "attractions": self._attractions_names(raw),
            "price_range": price_ranges[0] if price_ranges else None,
            "url": _url(raw.get("url")),
            "image": image,
        }
        if not detail:
            return event
        event.update(
            {
                "description": _clean(raw.get("description")),
                "info": _clean(raw.get("info")),
                "please_note": _clean(raw.get("pleaseNote")),
                "dates": self._dates_detail(raw),
                "venue": self._event_venue_full(raw),
                "attractions": self._attractions_detail(raw),
                "price_ranges": price_ranges,
                "images": images,
                "classifications": self._classifications_detail(raw),
            }
        )
        return event

    def _page_info(self, payload: dict[str, Any]) -> dict[str, int | None]:
        page = _dict(payload.get("page"))
        return {
            "size": _int(page.get("size")),
            "total_elements": _int(page.get("totalElements")),
            "total_pages": _int(page.get("totalPages")),
            "number": _int(page.get("number")),
        }

    def _list_from_payload(
        self, payload: Any, key: str, source: str
    ) -> list[Any]:
        if not isinstance(payload, dict):
            raise EventError(
                f"{source}: unexpected response format (expected a JSON object)",
                reason="bad_upstream_response",
            )
        if isinstance(payload.get("fault"), dict):
            raise EventError(
                f"{source}: API rejected the request (check the API key or filters).",
                reason="http",
            )
        embedded = payload.get("_embedded")
        if embedded is None:
            return []
        if not isinstance(embedded, dict):
            raise EventError(
                f"{source}: unexpected response format (malformed _embedded)",
                reason="bad_upstream_response",
            )
        items = embedded.get(key)
        if items is None:
            return []
        if not isinstance(items, list):
            raise EventError(
                f"{source}: unexpected response format (expected a list of {key})",
                reason="bad_upstream_response",
            )
        return items

    # -- tools ----------------------------------------------------------------

    def search(
        self,
        *,
        keyword: Any = None,
        city: Any = None,
        state: Any = None,
        country: Any = None,
        classification: Any = None,
        start_date: Any = None,
        end_date: Any = None,
        limit: Any = None,
        page: Any = None,
    ) -> dict[str, Any]:
        keyword_text = self._text(
            keyword, "keyword", max_length=MAX_KEYWORD_LENGTH
        )
        city_text = self._text(city, "city", max_length=MAX_CITY_LENGTH)
        state_code = self._state(state)
        country_code = self._country(country)
        classification_name = self._classification(classification)
        start = self._iso_date(start_date, "start_date")
        end = self._iso_date(end_date, "end_date")
        if start is not None and end is not None and end < start:
            raise EventError(
                "end_date must be on or after start_date",
                reason="invalid_arguments",
            )
        count = self._limit(limit)
        page_number = self._page(page)
        self._check_paging(count, page_number)
        key = self._require_key()

        params: list[tuple[str, str]] = [("apikey", key)]
        if keyword_text:
            params.append(("keyword", keyword_text))
        if city_text:
            params.append(("city", city_text))
        if state_code:
            params.append(("stateCode", state_code))
        if country_code:
            params.append(("countryCode", country_code))
        if classification_name:
            params.append(("classificationName", classification_name))
        start_datetime: str | None = None
        end_datetime: str | None = None
        if start is not None:
            start_datetime = f"{start.isoformat()}T00:00:00Z"
            params.append(("startDateTime", start_datetime))
        if end is not None:
            end_datetime = f"{end.isoformat()}T23:59:59Z"
            params.append(("endDateTime", end_datetime))
        params.extend(
            [
                ("size", str(count)),
                ("page", str(page_number)),
                ("sort", "date,asc"),
            ]
        )
        url = f"{EVENTS_URL}?{urllib.parse.urlencode(params)}"

        payload = self._fetch_json("ticketmaster", url, key=key)
        raw_items = self._list_from_payload(payload, "events", "ticketmaster")
        events: list[dict[str, Any]] = []
        skipped = 0
        for item in raw_items:
            if not isinstance(item, dict):
                skipped += 1
                continue
            event = self._normalize_event(item, detail=False)
            if event is None:
                skipped += 1
                continue
            events.append(event)

        if events:
            note = SEARCH_NOTE
        elif skipped:
            note = (
                f"No usable events were returned for this search; {skipped} malformed "
                "upstream item(s) were skipped. Try broader dates, a nearby city or fewer "
                "filters. " + SEARCH_NOTE
            )
        else:
            note = EMPTY_SEARCH_NOTE
        return {
            "ok": True,
            "source": "ticketmaster",
            "api_version": "v2",
            "query": {
                "keyword": keyword_text,
                "city": city_text,
                "state": state_code,
                "country": country_code,
                "classification": classification_name,
                "start_date": start.isoformat() if start else None,
                "end_date": end.isoformat() if end else None,
                "start_date_time": start_datetime,
                "end_date_time": end_datetime,
                "limit": count,
                "page": page_number,
                "sort": "date,asc",
            },
            "count": len(events),
            "returned_by_api": len(raw_items),
            "skipped": skipped,
            "events": events,
            "page": self._page_info(payload),
            "fetched_at": iso_utc(self._clock()),
            "attribution": ATTRIBUTION,
            "terms_url": TERMS_URL,
            "note": note,
        }

    def detail(self, event_id: Any) -> dict[str, Any]:
        eid = self._event_id(event_id)
        key = self._require_key()
        quoted = urllib.parse.quote(eid, safe="")
        url = (
            f"{API_BASE}/events/{quoted}.json?"
            f"{urllib.parse.urlencode([('apikey', key)])}"
        )
        try:
            payload = self._fetch_json("ticketmaster", url, key=key)
        except EventError as exc:
            if exc.status == 404:
                raise EventError(
                    f"Ticketmaster has no event with id {eid}.",
                    reason="not_found",
                ) from exc
            raise
        if not isinstance(payload, dict):
            raise EventError(
                "ticketmaster: unexpected response format (expected a JSON object)",
                reason="bad_upstream_response",
            )
        if isinstance(payload.get("fault"), dict):
            raise EventError(
                "ticketmaster: API rejected the request (check the API key and event id).",
                reason="http",
            )
        event = self._normalize_event(payload, detail=True)
        if event is None:
            raise EventError(
                "ticketmaster: unexpected response format (event without id or name)",
                reason="bad_upstream_response",
            )
        return {
            "ok": True,
            "source": "ticketmaster",
            "api_version": "v2",
            "event": event,
            "fetched_at": iso_utc(self._clock()),
            "attribution": ATTRIBUTION,
            "terms_url": TERMS_URL,
            "note": DETAIL_NOTE,
        }

    def venues(
        self,
        *,
        keyword: Any = None,
        city: Any = None,
        limit: Any = None,
        page: Any = None,
    ) -> dict[str, Any]:
        keyword_text = self._text(
            keyword, "keyword", max_length=MAX_KEYWORD_LENGTH
        )
        city_text = self._text(city, "city", max_length=MAX_CITY_LENGTH)
        if not keyword_text and not city_text:
            raise EventError(
                "provide keyword or city for venue search",
                reason="invalid_arguments",
            )
        count = self._limit(limit)
        page_number = self._page(page)
        self._check_paging(count, page_number)
        key = self._require_key()

        params: list[tuple[str, str]] = [("apikey", key)]
        if keyword_text:
            params.append(("keyword", keyword_text))
        if city_text:
            params.append(("city", city_text))
        params.extend([("size", str(count)), ("page", str(page_number))])
        url = f"{VENUES_URL}?{urllib.parse.urlencode(params)}"

        payload = self._fetch_json("ticketmaster", url, key=key)
        raw_items = self._list_from_payload(payload, "venues", "ticketmaster")
        venues: list[dict[str, Any]] = []
        skipped = 0
        for item in raw_items:
            if not isinstance(item, dict):
                skipped += 1
                continue
            venue = self._venue_full(item)
            if venue is None or not venue.get("id") or not venue.get("name"):
                skipped += 1
                continue
            venues.append(venue)

        filtered_out = 0
        city_filter = city_text.casefold() if city_text else None
        if city_filter is not None:
            kept: list[dict[str, Any]] = []
            for venue in venues:
                venue_city = venue.get("city")
                if venue_city and venue_city.casefold() == city_filter:
                    kept.append(venue)
                else:
                    filtered_out += 1
            venues = kept

        if venues:
            note = VENUES_NOTE
        elif city_filter is not None:
            note = EMPTY_VENUES_CITY_NOTE
        else:
            note = EMPTY_VENUES_NOTE
        return {
            "ok": True,
            "source": "ticketmaster",
            "api_version": "v2",
            "query": {
                "keyword": keyword_text,
                "city": city_text,
                "limit": count,
                "page": page_number,
            },
            "count": len(venues),
            "returned_by_api": len(raw_items),
            "filtered_out": filtered_out,
            "skipped": skipped,
            "venues": venues,
            "page": self._page_info(payload),
            "fetched_at": iso_utc(self._clock()),
            "attribution": ATTRIBUTION,
            "terms_url": TERMS_URL,
            "note": note,
        }

    def status(self) -> dict[str, Any]:
        key, source = self._api_key_info()
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": PLUGIN_VERSION,
            "toolset": TOOLSET,
            "tools": [
                "event_status",
                "event_search",
                "event_detail",
                "event_venues",
            ],
            "provider": "ticketmaster",
            "api_name": "Ticketmaster Discovery API",
            "api_version": "v2",
            "base_url": API_ROOT,
            "endpoints": {
                "event_search": EVENTS_URL,
                "event_detail": f"{API_BASE}/events/{{id}}.json",
                "event_venues": VENUES_URL,
            },
            "key_configured": bool(key),
            "key_source": source,
            "requires_key": True,
            "key_setting": KEY_SETTING,
            "key_env_var": KEY_ENV,
            "key_signup_url": KEY_SIGNUP_URL,
            "docs_url": DOCS_URL,
            "terms_url": TERMS_URL,
            "settings": {
                "request_timeout_seconds": self._int_setting(
                    "request_timeout_seconds",
                    DEFAULT_TIMEOUT_SECONDS,
                    MIN_TIMEOUT_SECONDS,
                    MAX_TIMEOUT_SECONDS,
                ),
            },
            "limits": {
                "search_limit_default": DEFAULT_LIMIT,
                "search_limit_max": MAX_LIMIT,
                "venues_limit_default": DEFAULT_LIMIT,
                "venues_limit_max": MAX_LIMIT,
                "page_max": MAX_PAGE,
                "deep_paging_max_items": DEEP_PAGING_LIMIT,
                "deep_paging_rule": "limit * page < 1000",
                "keyword_max_chars": MAX_KEYWORD_LENGTH,
                "city_max_chars": MAX_CITY_LENGTH,
                "classification_max_chars": MAX_CLASSIFICATION_LENGTH,
                "event_id_max_chars": MAX_ID_LENGTH,
                "request_timeout_seconds_min": MIN_TIMEOUT_SECONDS,
                "request_timeout_seconds_max": MAX_TIMEOUT_SECONDS,
            },
            "attribution": ATTRIBUTION,
            "notes": [
                "A free Ticketmaster Discovery API key is required. Verified live "
                "2027-01-02: requests without a key, or with an invalid key, return HTTP 401 "
                "(missing key: Failed to resolve API Key variable; invalid key: Invalid "
                f"ApiKey). Register at {KEY_SIGNUP_URL}.",
                f"The key is read from the {KEY_SETTING} setting or the {KEY_ENV} "
                "environment variable, sent only as the apikey query parameter to "
                "app.ticketmaster.com and never included in results, status output or "
                "errors.",
                "Verified against the Discovery API 2.0 documentation on 2027-01-02: "
                "GET /discovery/v2/events.json accepts keyword, city, stateCode, "
                "countryCode, classificationName, startDateTime, endDateTime, size, page, "
                "sort (date,asc) and dmaId; event detail is GET /discovery/v2/events/{id}; "
                "venue search is GET /discovery/v2/venues.json with keyword, countryCode, "
                "stateCode, size and page.",
                "Venue search: the official Developer Portal parameter table checked "
                "2027-01-02 does not document `city` (third-party specs and examples use "
                "it). This plugin sends `city` and also filters returned venues by city "
                "client-side.",
                f"Plugin limit is 1-{MAX_LIMIT} (default {DEFAULT_LIMIT}). Ticketmaster "
                "deep paging only supports retrieving the first 1000 items "
                "(size * page < 1000). Rate limits: the Getting Started page says 5000 "
                "calls/day and 5 requests/second while the FAQ says 5000/day and 2 "
                "requests/second (both fetched 2027-01-02).",
                "Ticketmaster General Terms of Use (last updated June 27, 2023, "
                f"{TERMS_URL}): Event Content is owned by the organizers and/or "
                "Ticketmaster; do not cache or store Event Content except for reasonable "
                "periods and remove it within 24 hours when the owner asks; do not "
                "replicate Ticketmaster.com or sell/sublicense API access; comply with "
                "Ticketmaster branding. Show Ticketmaster attribution and link to the "
                "official ticket page.",
                "No cache, files, cookies, telemetry, subprocesses or background polling "
                "are used; each call fetches live. The plugin stores no personal data and "
                "sends only the search filters or event id plus the API key over HTTPS to "
                "app.ticketmaster.com. Event data may change or be cancelled; confirm "
                "with the official venue or ticket link.",
                "Authenticated 200 responses were not live-probed without a key; "
                "normalization follows the published Discovery API v2 schema and handles "
                "missing fields defensively.",
            ],
        }
