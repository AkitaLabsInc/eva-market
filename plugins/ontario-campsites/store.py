"""Read-only Ontario Parks campsite availability for the ontario-campsites plugin.

Source: the Ontario Parks reservation site (Camis5 / GoingToCamp-compatible JSON API) at
https://reservations.ontarioparks.ca (the host linked from the official Reserve Online page at
https://www.ontarioparks.ca/reservations).

Live checks on 2027-01-02 from this host:

- ``GET https://www.ontarioparks.ca/reservations/rules`` returned HTTP 200; the reservation rules
  page is parsed live by :meth:`OntarioCampsitesStore.rules`.
- The reservation site (both ``reservations.ontarioparks.ca`` and
  ``reservations.ontarioparks.com``) answered the homepage, ``/api/maps/root``,
  ``/api/availability/map`` and ``/api/maps/mapdatabyid`` with HTTP 403 Azure WAF captcha HTML.
  No JSON payload could be live-verified from this host.

Endpoint paths and payload shapes therefore follow public references rather than a 2027-01-02
200 response:

- ontariocamps.app ``lib/ingest/camis-client.ts`` (comment: verified against the live API,
  2026-05): ``GET /api/maps/root``, ``GET /api/availability/map`` with ``mapId``,
  ``resourceLocationId``, ``bookingCategoryId``, ``equipmentCategoryId``,
  ``subEquipmentCategoryId``, ``startDate``, ``endDate``, ``partySize``, ``numAdults``,
  ``numChildren``; response ``mapId``, ``mapAvailabilities``, ``mapLinkAvailabilities``,
  ``resourceAvailabilities``.
- apiclay public route notes for the same site (seen 2026-11-22): ``/api/maps/root`` returns the
  top-level map tree (All Parks root, five region maps with park ``mapLinks``, park overview
  maps), about 104 KB; a park map answers with its sections in ``mapLinkAvailabilities`` and a
  section map answers with every site in ``resourceAvailabilities`` as daily
  ``{availability, remainingQuota}`` rows.
- camply's GoingToCamp provider and Parks Canada Camis findings describe the same
  ``/api/availability/map`` contract (``availability == 0`` means available; children are
  reached through ``mapLinkAvailabilities``).
- The 2021 gist used the older ``POST /api/maps/mapdatabyid`` endpoint; this plugin uses the
  current GET endpoints instead.

Availability is read-only: no cart, hold, account, payment or booking route is ever called.
Only the Python standard library is used for HTTP (HTTPS + ``urllib``, timeouts, User-Agent
``Eva Ontario Campsites/0.1``). The map tree is cached atomically under the plugin data
directory for ``cache_ttl_hours`` (default 24 h).
"""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from datetime import UTC, date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

PLUGIN_NAME = "ontario-campsites"
PLUGIN_VERSION = "0.1.0"
TOOLSET = "campsites"

USER_AGENT = "Eva Ontario Campsites/0.1"

HOST = "reservations.ontarioparks.ca"
BASE_URL = f"https://{HOST}"
BOOKING_URL = f"{BASE_URL}/"
BOOKING_RESULTS_URL = f"{BASE_URL}/create-booking/results"
RULES_URL = "https://www.ontarioparks.ca/reservations/rules"
PHONE = "1-888-668-PARK (7275)"
PHONE_TEL = "1-888-668-7275"

MAP_TREE_URL = f"{BASE_URL}/api/maps/root"
MAPS_URL = f"{BASE_URL}/api/maps"
AVAILABILITY_URL = f"{BASE_URL}/api/availability/map"

CACHE_FILE = "ontario-parks-map-tree.json"
HOST_HEADER = f"https://{HOST}"

DEFAULT_CACHE_TTL_HOURS = 24
MIN_CACHE_TTL_HOURS = 0
MAX_CACHE_TTL_HOURS = 168
DEFAULT_TIMEOUT_SECONDS = 18
MIN_TIMEOUT_SECONDS = 15
MAX_TIMEOUT_SECONDS = 20
DEFAULT_MAX_NIGHTS = 14
HARD_MAX_NIGHTS = 23
MIN_NIGHTS = 1
MIN_PARTY_SIZE = 1
MAX_PARTY_SIZE = 6
DEFAULT_PARTY_SIZE = 2
DEFAULT_PARKS_LIMIT = 50
MAX_PARKS_LIMIT = 100
MAX_KEYWORD_LENGTH = 100
MAX_SITES = 200
MAX_MAPS_PER_QUERY = 10
MAX_CHILD_DEPTH = 2
REQUEST_SPACING_SECONDS = 0.6
MAX_JSON_BYTES = 6 * 1024 * 1024
MAX_TEXT_BYTES = 2 * 1024 * 1024

DEFAULTS: dict[str, Any] = {
    "cache_ttl_hours": DEFAULT_CACHE_TTL_HOURS,
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
    "max_nights": DEFAULT_MAX_NIGHTS,
}

# Availability codes used by the Camis / GoingToCamp platform. 0 = available; 7 = partially
# available (seen on the older map endpoint); 5 and 6 are policy/category codes that are not
# counted as bookable. Codes 1-4 and anything unknown are treated as unavailable.
AVAILABILITY_LABELS: dict[int, str] = {
    0: "Available",
    1: "Unavailable",
    2: "Unavailable",
    3: "Unavailable",
    4: "Unavailable",
    5: "Restricted — may not match selected equipment",
    6: "Not available for selected booking category",
    7: "Partially available",
}
AVAILABLE_CODE = 0
PARTIAL_CODE = 7

REGION_ALIASES: dict[str, str] = {
    "algonquin": "algonquin",
    "north": "northern parks",
    "northern": "northern parks",
    "northern parks": "northern parks",
    "near north": "near north parks",
    "nearnorth": "near north parks",
    "southwest": "southwest and central parks",
    "south west": "southwest and central parks",
    "southwest and central": "southwest and central parks",
    "southwest central": "southwest and central parks",
    "central": "southwest and central parks",
    "southeast": "southeast parks",
    "south east": "southeast parks",
    "southeast parks": "southeast parks",
}

NOTE_BASE = (
    "Unofficial, read-only availability lookup for Ontario Parks. It never books or holds a site "
    "and never handles accounts or payment. Availability can change at any minute — confirm the "
    "dates, price and rules yourself on the official site before travelling. Complete any "
    f"reservation yourself at {BOOKING_URL} or by phone at {PHONE}."
)

# Concise stored summary of https://www.ontarioparks.ca/reservations/rules (checked 2027-01-02).
# Each entry carries lowercase keyword fragments that must all appear on the official page for
# the rule to be marked verified=true when the page is fetched live.
RULES: list[dict[str, Any]] = [
    {
        "id": "booking_window",
        "topic": "Booking window",
        "rule": (
            "Reservations are accepted up to five months in advance of the arrival date "
            "(for example, on January 15 you can book a June 15 arrival)."
        ),
        "keywords": ["five months in advance"],
    },
    {
        "id": "july_29_31",
        "topic": "July 29–31 arrivals",
        "rule": (
            "Reservations with an arrival date of July 29, 30 or 31 first become available on "
            "March 1 at 7:00am ET. In a leap year, arrivals on July 29 can first be made on "
            "February 29 at 7:00am ET."
        ),
        "keywords": ["july 29", "march 1 at 7:00am", "february 29"],
    },
    {
        "id": "reservation_fee",
        "topic": "Reservation fee",
        "rule": (
            "A non-refundable reservation fee is required for all reservations and is charged "
            "at the time of reservation."
        ),
        "keywords": ["non-refundable", "reservation fee"],
    },
    {
        "id": "arrival_day_booking",
        "topic": "Arrival-day booking",
        "rule": "Reservations can be made up to 9:00 pm on the day of arrival.",
        "keywords": ["9:00 pm on your day of arrival"],
    },
    {
        "id": "check_in_out",
        "topic": "Check-in and check-out",
        "rule": "Check-in time is after 2:00 pm and check-out time is before 2:00 pm.",
        "keywords": ["check-in time is after 2:00 pm", "check-out time is before 2:00 pm"],
    },
    {
        "id": "occupancy",
        "topic": "Campsite occupancy",
        "rule": (
            "No more than six people can occupy a campsite unless they are a single family of "
            "parents and their children."
        ),
        "keywords": ["six people"],
    },
    {
        "id": "permit_holder",
        "topic": "Permit holder age",
        "rule": (
            "The campsite permit holder must be sixteen years of age or older (roofed "
            "accommodation permit holders must be twenty-one or older)."
        ),
        "keywords": ["sixteen years of age or older"],
    },
    {
        "id": "payment",
        "topic": "Payment",
        "rule": "Full payment of camping fees is required at the time the reservation is made.",
        "keywords": ["full payment of camping fees is required"],
    },
    {
        "id": "changes_cancellations",
        "topic": "Changes and cancellations",
        "rule": (
            "Reservations cannot be changed or cancelled more than four months in advance of "
            "the arrival day; a reservation penalty or administration fee may apply."
        ),
        "keywords": ["four months in advance", "penalty"],
    },
    {
        "id": "length_of_stay",
        "topic": "Length of stay",
        "rule": (
            "Car camping: maximum 7 or 14 nights between July 1 and the Saturday of the Labour "
            "Day long weekend at select parks; 23 consecutive nights at all other parks and "
            "during the off-season. Backcountry: maximum 16 consecutive nights on one site "
            "(exceptions apply) and 23 nights in total. Rustic cabins and cottages: 14 nights."
        ),
        "keywords": ["twenty-three consecutive nights", "seven or fourteen nights"],
    },
    {
        "id": "phone",
        "topic": "Phone and account changes",
        "rule": (
            "Call 1-888-668-PARK (7275) for reservations; reservation account changes are made "
            "at reservations.ontarioparks.ca."
        ),
        "keywords": ["1-888-668-park (7275)"],
    },
]

Fetcher = Callable[[str, dict[str, str]], Any]
TextFetcher = Callable[[str, dict[str, str]], str]


class OntarioError(RuntimeError):
    """An expected failure surfaced to the model as a ToolError (never raised past tools)."""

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


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _normalize_name(value: Any) -> str:
    text = str(value or "").casefold()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def _localized(values: Any, keys: tuple[str, ...] = ("title", "name", "displayName")) -> str | None:
    """Pick the English entry (en-CA preferred, then en-US, then first) from a localized list."""
    if not isinstance(values, list):
        return None
    dicts = [item for item in values if isinstance(item, dict)]
    if not dicts:
        return None
    chosen = None
    for item in dicts:
        culture = str(item.get("cultureName") or "").lower()
        if culture in ("en-ca", "en-us", "en"):
            chosen = item
            break
    if chosen is None:
        chosen = dicts[0]
    for key in keys:
        text = _clean(chosen.get(key))
        if text:
            return text
    return None


def _today_toronto(ts: float) -> date:
    try:
        return datetime.fromtimestamp(float(ts), tz=ZoneInfo("America/Toronto")).date()
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return datetime.fromtimestamp(float(ts), tz=UTC).date()


def booking_url_for(map_id: int | None = None, resource_location_id: int | None = None) -> str:
    if map_id is None:
        return BOOKING_URL
    params: list[tuple[str, Any]] = [("mapId", map_id)]
    if resource_location_id is not None:
        params.append(("resourceLocationId", resource_location_id))
    params.append(("bookingCategoryId", 0))
    return f"{BOOKING_RESULTS_URL}?{urllib.parse.urlencode(params)}"


def _parse_date(value: Any, name: str = "start_date") -> date:
    if not isinstance(value, str):
        raise OntarioError(f"{name} must be an ISO date (YYYY-MM-DD)", reason="invalid_arguments")
    text = value.strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise OntarioError(f"{name} must be an ISO date (YYYY-MM-DD)", reason="invalid_arguments")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise OntarioError(
            f"{name} must be a real calendar date (YYYY-MM-DD)", reason="invalid_arguments"
        ) from exc


def _code_series(value: Any) -> list[int]:
    """Normalize a list of daily availability entries to integer codes."""
    if value is None:
        return []
    if isinstance(value, dict):
        value = [value]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return [int(value)]
    if not isinstance(value, list):
        return []
    codes: list[int] = []
    for item in value:
        if isinstance(item, dict):
            code = _int(item.get("availability"))
        else:
            code = _int(item)
        if code is not None:
            codes.append(code)
    return codes


def _extract_resources(payload: dict[str, Any]) -> dict[str, list[int]]:
    """Return {site_id: [codes]} from either the current or legacy response key."""
    raw = payload.get("resourceAvailabilities")
    if not isinstance(raw, dict) or not raw:
        raw = payload.get("resourceAvailabilityMap")
    out: dict[str, list[int]] = {}
    if not isinstance(raw, dict):
        return out
    for site_id, entries in raw.items():
        codes = _code_series(entries)
        if codes:
            out[str(site_id)] = codes
    return out


def _extract_links(payload: dict[str, Any]) -> dict[int, list[int]]:
    """Return {child_map_id: [codes]} from mapLinkAvailabilities (or legacy mapLink*)."""
    raw = payload.get("mapLinkAvailabilities")
    if not isinstance(raw, dict) or not raw:
        raw = payload.get("mapLinkAvailabilitiesMap")
    out: dict[int, list[int]] = {}
    if not isinstance(raw, dict):
        return out
    for child_id, entries in raw.items():
        cid = _int(child_id)
        if cid is None:
            continue
        codes = _code_series(entries)
        out[cid] = codes
    return out


def _stay_codes(codes: list[int], nights: int) -> list[int]:
    """Keep exactly the requested nights from a daily series.

    Camis returns one code per day. Depending on the deployment, endDate is either the checkout
    day (len == nights) or the last night (len == nights + 1); a single value is an aggregate
    for the whole stay. Slicing/replicating makes all three cases safe.
    """
    if not codes:
        return []
    if len(codes) == 1 and nights > 1:
        return codes * nights
    if len(codes) > nights:
        return codes[:nights]
    return list(codes)


def _classify_codes(codes: list[int], nights: int) -> dict[str, Any]:
    """Map one site's daily codes to a label, availability flag and nights-available count."""
    window = _stay_codes(codes, nights)
    if not window:
        return {
            "availability_label": "Unknown (no availability data)",
            "available": False,
            "partial": False,
            "nights_available": 0,
        }
    total = nights
    zeros = sum(1 for code in window if code == AVAILABLE_CODE)
    if zeros == total and all(code == AVAILABLE_CODE for code in window):
        return {
            "availability_label": AVAILABILITY_LABELS[AVAILABLE_CODE],
            "available": True,
            "partial": False,
            "nights_available": total,
        }
    if zeros > 0:
        return {
            "availability_label": f"Partially available ({zeros}/{total} nights)",
            "available": False,
            "partial": True,
            "nights_available": zeros,
        }
    if any(code == PARTIAL_CODE for code in window):
        return {
            "availability_label": AVAILABILITY_LABELS[PARTIAL_CODE],
            "available": False,
            "partial": True,
            "nights_available": 0,
        }
    first = window[0]
    label = AVAILABILITY_LABELS.get(first, "Unavailable")
    if any(code != first for code in window):
        label = "Unavailable"
    return {
        "availability_label": label,
        "available": False,
        "partial": False,
        "nights_available": 0,
    }


class _TextExtractor(HTMLParser):
    """Collect visible text, skipping script/style/noscript content."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript") and self._skip > 0:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if self._skip == 0:
            self.parts.append(data)


def html_to_text(raw_html: str) -> str:
    parser = _TextExtractor()
    try:
        parser.feed(raw_html)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed HTML must not break rules lookup
        return " ".join(raw_html.split())
    return " ".join(" ".join(parser.parts).split())


class OntarioCampsitesStore:
    """Map tree cache, availability queries and rules lookup for one services object."""

    def __init__(
        self,
        services: Any,
        *,
        fetcher: Fetcher | None = None,
        text_fetcher: TextFetcher | None = None,
        clock: Callable[[], float] = time.time,
        sleeper: Callable[[float], Any] | None = None,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._text_fetcher = text_fetcher
        self._clock = clock
        self._sleeper = sleeper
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
            except Exception:  # noqa: BLE001 - defensive settings read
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

    def _cache_ttl_hours(self) -> int:
        return self._int_setting(
            "cache_ttl_hours", DEFAULT_CACHE_TTL_HOURS, MIN_CACHE_TTL_HOURS, MAX_CACHE_TTL_HOURS
        )

    def _max_nights(self) -> int:
        return self._int_setting("max_nights", DEFAULT_MAX_NIGHTS, MIN_NIGHTS, HARD_MAX_NIGHTS)

    # -- HTTP -----------------------------------------------------------------

    def _headers(self, accept: str = "application/json") -> dict[str, str]:
        return {
            "User-Agent": USER_AGENT,
            "Accept": accept,
            "Accept-Language": "en-CA,en;q=0.9",
        }

    def _http_error(self, source: str, code: int) -> OntarioError:
        if code == 403:
            return OntarioError(
                f"{source}: HTTP 403 — Ontario Parks' Azure WAF blocked or challenged the request "
                f"(automated access is not guaranteed). Try again later or check availability on "
                f"the official site {BOOKING_URL}.",
                reason="blocked",
                status=code,
            )
        if code == 404:
            return OntarioError(
                f"{source}: HTTP 404 — the unofficial endpoint may have changed. Check the "
                f"official site {BOOKING_URL} for current availability.",
                reason="not_found",
                status=code,
            )
        if code == 429:
            return OntarioError(
                f"{source}: HTTP 429 (rate limited; wait a minute and try again).",
                reason="rate_limited",
                status=code,
            )
        if 500 <= code <= 599:
            return OntarioError(
                f"{source}: HTTP {code} (Ontario Parks upstream error; try again later).",
                reason="http",
                status=code,
            )
        return OntarioError(f"{source}: HTTP {code}.", reason="http", status=code)

    def _fetch_json(self, source: str, url: str) -> Any:
        headers = self._headers()
        if self._fetcher is not None:
            try:
                return self._fetcher(url, headers)
            except OntarioError:
                raise
            except urllib.error.HTTPError as exc:
                raise self._http_error(source, int(exc.code)) from exc
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                raise OntarioError(
                    f"{source}: network error ({type(exc).__name__})", reason="network"
                ) from exc
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise OntarioError(
                    f"{source}: request failed ({type(exc).__name__})", reason="network"
                ) from exc
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_seconds()) as response:
                status = getattr(response, "status", 200)
                if isinstance(status, int) and status >= 400:
                    raise self._http_error(source, status)
                body = response.read(MAX_JSON_BYTES + 1)
                if len(body) > MAX_JSON_BYTES:
                    raise OntarioError(
                        f"{source}: response was too large (over {MAX_JSON_BYTES} bytes).",
                        reason="too_large",
                    )
                return json.loads(bytes(body).decode("utf-8", "replace"))
        except OntarioError:
            raise
        except urllib.error.HTTPError as exc:
            raise self._http_error(source, int(exc.code)) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise OntarioError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise OntarioError(
                f"{source}: response was not valid JSON (the official site may be showing a WAF "
                "or maintenance page).",
                reason="bad_upstream_response",
            ) from exc

    def _fetch_text(self, source: str, url: str) -> str:
        headers = self._headers("text/html,application/xhtml+xml;q=0.9,*/*;q=0.8")
        if self._text_fetcher is not None:
            try:
                text = self._text_fetcher(url, headers)
            except OntarioError:
                raise
            except urllib.error.HTTPError as exc:
                raise self._http_error(source, int(exc.code)) from exc
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                raise OntarioError(
                    f"{source}: network error ({type(exc).__name__})", reason="network"
                ) from exc
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise OntarioError(
                    f"{source}: request failed ({type(exc).__name__})", reason="network"
                ) from exc
            if not isinstance(text, str):
                raise OntarioError(
                    f"{source}: unexpected response type (expected text).",
                    reason="bad_upstream_response",
                )
            return text
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_seconds()) as response:
                status = getattr(response, "status", 200)
                if isinstance(status, int) and status >= 400:
                    raise self._http_error(source, status)
                body = response.read(MAX_TEXT_BYTES + 1)
                if len(body) > MAX_TEXT_BYTES:
                    raise OntarioError(
                        f"{source}: page was too large (over {MAX_TEXT_BYTES} bytes).",
                        reason="too_large",
                    )
                return bytes(body).decode("utf-8", "replace")
        except OntarioError:
            raise
        except urllib.error.HTTPError as exc:
            raise self._http_error(source, int(exc.code)) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise OntarioError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc

    # -- map tree cache -------------------------------------------------------

    def _cache_path(self) -> Path:
        return Path(self._services.data_dir) / CACHE_FILE

    def _read_cache(self) -> dict[str, Any] | None:
        path = self._cache_path()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - missing or corrupt cache reads as empty
            return None
        if not isinstance(raw, dict):
            return None
        if raw.get("host") != HOST_HEADER:
            return None
        maps = raw.get("maps")
        if not isinstance(maps, list):
            return None
        fetched_ts = _num(raw.get("fetched_ts"))
        if fetched_ts is None:
            return None
        return {
            "maps": maps,
            "fetched_ts": float(fetched_ts),
            "fetched_at": _clean(raw.get("fetched_at")) or iso_utc(float(fetched_ts)),
        }

    def _write_cache(self, maps: list[Any]) -> None:
        now = float(self._clock())
        payload = {
            "host": HOST_HEADER,
            "fetched_ts": now,
            "fetched_at": iso_utc(now),
            "maps": maps,
        }
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        path = self._cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".map-tree-", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def _maps_from_payload(self, payload: Any) -> list[Any] | None:
        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict):
            if isinstance(payload.get("maps"), list):
                return payload["maps"]
            if payload.get("mapId") is not None:
                return [payload]
        return None

    def _fetch_raw_maps(self) -> tuple[list[Any], str]:
        url = MAP_TREE_URL
        try:
            payload = self._fetch_json("ontario-parks map tree", url)
        except OntarioError as exc:
            if exc.status == 404:
                url = MAPS_URL
                payload = self._fetch_json("ontario-parks map tree", url)
            else:
                raise
        maps = self._maps_from_payload(payload)
        if maps is None:
            raise OntarioError(
                "ontario-parks map tree: unexpected response format (expected a JSON list of maps).",
                reason="bad_upstream_response",
            )
        maps = [item for item in maps if isinstance(item, dict)]
        if not maps:
            raise OntarioError(
                "ontario-parks map tree: response contained no maps.",
                reason="bad_upstream_response",
            )
        return maps, url

    def _cache_info(
        self,
        source: str,
        *,
        stale: bool,
        age_seconds: float | None,
        fetched_at: str | None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ttl_hours = self._cache_ttl_hours()
        age_hours = None
        if age_seconds is not None:
            age_hours = round(max(0.0, float(age_seconds)) / 3600.0, 2)
        info: dict[str, Any] = {
            "source": source,
            "stale": stale,
            "age_hours": age_hours,
            "ttl_hours": ttl_hours,
            "fetched_at": fetched_at,
        }
        if extra:
            info.update(extra)
        return info

    def _get_tree(self) -> tuple[dict[str, Any], dict[str, Any]]:
        now = float(self._clock())
        ttl_hours = self._cache_ttl_hours()
        ttl_seconds = ttl_hours * 3600
        cached = self._read_cache()
        age = (now - cached["fetched_ts"]) if cached is not None else None
        if cached is not None and ttl_seconds > 0 and age is not None and 0 <= age < ttl_seconds:
            tree = self._build_tree(cached["maps"])
            info = self._cache_info(
                "cache",
                stale=False,
                age_seconds=age,
                fetched_at=cached["fetched_at"],
                extra={"endpoint": MAP_TREE_URL},
            )
            return tree, info

        try:
            maps, endpoint = self._fetch_raw_maps()
        except OntarioError as exc:
            if cached is not None:
                tree = self._build_tree(cached["maps"])
                info = self._cache_info(
                    "stale_cache",
                    stale=True,
                    age_seconds=age,
                    fetched_at=cached["fetched_at"],
                    extra={"refresh_error": str(exc), "refresh_reason": exc.reason},
                )
                return tree, info
            raise

        cache_error: str | None = None
        try:
            self._write_cache(maps)
        except Exception as exc:  # noqa: BLE001 - a cache write failure must not fail the lookup
            cache_error = type(exc).__name__
        tree = self._build_tree(maps)
        extra: dict[str, Any] = {"endpoint": endpoint}
        if cache_error:
            extra["cache_error"] = cache_error
        info = self._cache_info(
            "live", stale=False, age_seconds=0.0, fetched_at=iso_utc(now), extra=extra
        )
        return tree, info

    # -- map tree normalization ----------------------------------------------

    def _build_tree(self, raw_maps: list[Any]) -> dict[str, Any]:
        entries: list[dict[str, Any]] = []
        for raw in raw_maps:
            if not isinstance(raw, dict):
                continue
            map_id = _int(raw.get("mapId"))
            if map_id is None:
                continue
            parent = raw.get("parentMap") if isinstance(raw.get("parentMap"), dict) else {}
            entries.append(
                {
                    "map_id": map_id,
                    "map_type": _int(raw.get("mapType")),
                    "is_root": raw.get("isOrganizationRoot") is True,
                    "parent_map_id": _int(parent.get("mapId")),
                    "resource_location_id": _int(raw.get("resourceLocationId")),
                    "name": _localized(raw.get("localizedValues")),
                    "raw": raw,
                }
            )

        root_ids = {entry["map_id"] for entry in entries if entry["is_root"]}
        maps_by_id: dict[int, dict[str, Any]] = {}
        for entry in entries:
            maps_by_id[entry["map_id"]] = {
                "map_id": entry["map_id"],
                "name": entry["name"],
                "map_type": entry["map_type"],
                "is_root": entry["is_root"],
                "parent_map_id": entry["parent_map_id"],
                "resource_location_id": entry["resource_location_id"],
            }

        regions: list[dict[str, Any]] = []
        region_ids: set[int] = set()
        for entry in entries:
            if entry["is_root"] or entry["map_type"] != 1:
                continue
            region_name = entry["name"] or f"Region {entry['map_id']}"
            regions.append(
                {"name": region_name, "map_id": entry["map_id"], "parent_map_id": entry["parent_map_id"]}
            )
            region_ids.add(entry["map_id"])

        # Region maps list every park / campground area that takes reservations in their
        # mapLinks. Save a map_id that is also a top-level map only once.
        parks: list[dict[str, Any]] = []
        seen_maps: set[int] = set()
        for entry in entries:
            if entry["is_root"] or entry["map_id"] not in region_ids:
                continue
            region_name = entry["name"] or f"Region {entry['map_id']}"
            raw = entry["raw"]
            links = raw.get("mapLinks") if isinstance(raw.get("mapLinks"), list) else []
            for link in links:
                if not isinstance(link, dict):
                    continue
                child_id = _int(link.get("childMapId"))
                if child_id is None or child_id == entry["map_id"] or child_id in seen_maps:
                    continue
                link_rl = _int(link.get("resourceLocationId"))
                name = _localized(link.get("localizations")) or _localized(
                    link.get("localizedValues")
                ) or f"Map {child_id}"
                parks.append(
                    {
                        "name": name,
                        "map_id": child_id,
                        "region": region_name,
                        "parent_map_id": entry["map_id"],
                        "resource_location_id": link_rl,
                        "url": booking_url_for(child_id, link_rl),
                    }
                )
                seen_maps.add(child_id)

        # Park overview maps (mapType 2) are top-level park maps of their own; add them when a
        # region link did not already list the same map id.
        for entry in entries:
            map_id = entry["map_id"]
            if map_id in seen_maps or map_id in root_ids or map_id in region_ids:
                continue
            name = entry["name"]
            if not name:
                continue
            parent = maps_by_id.get(entry["parent_map_id"]) if entry["parent_map_id"] is not None else None
            region_name = parent["name"] if entry["parent_map_id"] in region_ids and parent else None
            parks.append(
                {
                    "name": name,
                    "map_id": map_id,
                    "region": region_name,
                    "parent_map_id": entry["parent_map_id"],
                    "resource_location_id": entry["resource_location_id"],
                    "url": booking_url_for(map_id, entry["resource_location_id"]),
                }
            )
            seen_maps.add(map_id)

        region_order = {region["map_id"]: index for index, region in enumerate(regions)}
        parks.sort(
            key=lambda park: (
                region_order.get(park["parent_map_id"], len(region_order)),
                _normalize_name(park["name"]),
            )
        )

        return {
            "root_map_ids": root_ids,
            "region_ids": region_ids,
            "regions": regions,
            "parks": parks,
            "maps_by_id": maps_by_id,
        }

    # -- parks ----------------------------------------------------------------

    def _region_matches(self, filter_text: str, region_name: str) -> bool:
        wanted = _normalize_name(filter_text)
        name = _normalize_name(region_name)
        if not wanted:
            return True
        alias = REGION_ALIASES.get(wanted)
        if alias == name:
            return True
        if alias and alias in name:
            return True
        return wanted in name or name in wanted

    def _filter_parks(
        self,
        tree: dict[str, Any],
        region: Any = None,
        query: Any = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None]:
        region_text = None
        if region is not None:
            if not isinstance(region, str):
                raise OntarioError("region must be text", reason="invalid_arguments")
            region_text = _clean(region)
            if region_text and len(region_text) > 60:
                raise OntarioError(
                    "region must be 60 characters or fewer", reason="invalid_arguments"
                )

        matched_regions = [
            item for item in tree["regions"] if self._region_matches(region_text or "", item["name"])
        ]
        if region_text and not matched_regions:
            names = ", ".join(item["name"] for item in tree["regions"]) or "none"
            raise OntarioError(
                f"Unknown region '{region_text}'. Available regions: {names}.",
                reason="invalid_arguments",
            )
        matched_region_ids = {item["map_id"] for item in matched_regions}
        matched_region_names = {item["name"] for item in matched_regions}

        parks = list(tree["parks"])
        if region_text:
            parks = [
                park
                for park in parks
                if park["parent_map_id"] in matched_region_ids
                or (park["region"] is not None and park["region"] in matched_region_names)
            ]

        query_text = None
        if query is not None:
            if not isinstance(query, str):
                raise OntarioError("query must be text", reason="invalid_arguments")
            query_text = _clean(query)
            if query_text and len(query_text) > MAX_KEYWORD_LENGTH:
                raise OntarioError(
                    f"query must be {MAX_KEYWORD_LENGTH} characters or fewer",
                    reason="invalid_arguments",
                )
        if query_text:
            wanted = _normalize_name(query_text)
            tokens = wanted.split()
            parks = [
                park
                for park in parks
                if wanted in _normalize_name(park["name"])
                or (tokens and all(token in _normalize_name(park["name"]).split() for token in tokens))
            ]
        return parks, matched_regions, region_text

    def parks(
        self,
        *,
        region: Any = None,
        query: Any = None,
        limit: Any = None,
    ) -> dict[str, Any]:
        if limit is None:
            count = DEFAULT_PARKS_LIMIT
        else:
            raw = _num(limit)
            if raw is None or isinstance(limit, bool) or not float(raw).is_integer():
                raise OntarioError(
                    f"limit must be an integer between 1 and {MAX_PARKS_LIMIT}",
                    reason="invalid_arguments",
                )
            count = int(raw)
            if count < 1 or count > MAX_PARKS_LIMIT:
                raise OntarioError(
                    f"limit must be between 1 and {MAX_PARKS_LIMIT}",
                    reason="invalid_arguments",
                )

        tree, cache_info = self._get_tree()
        matched_parks, matched_regions, region_text = self._filter_parks(
            tree, region=region, query=query
        )
        total = len(matched_parks)
        selected = matched_parks[:count]
        regions = [
            {
                "name": item["name"],
                "map_id": item["map_id"],
                "parent_map_id": item["parent_map_id"],
                "park_count": sum(
                    1
                    for park in tree["parks"]
                    if park["parent_map_id"] == item["map_id"]
                    or (park["region"] is not None and park["region"] == item["name"])
                ),
            }
            for item in tree["regions"]
        ]
        note = NOTE_BASE
        if total > len(selected):
            note = (
                f"Showing {len(selected)} of {total} matching parks (raise limit up to "
                f"{MAX_PARKS_LIMIT} or narrow the query). " + NOTE_BASE
            )
        if cache_info.get("stale"):
            note = (
                "Live map-tree refresh failed; showing the cached map tree"
                + (f" ({cache_info.get('refresh_error')})" if cache_info.get("refresh_error") else "")
                + ". "
                + note
            )
        return {
            "ok": True,
            "count": len(selected),
            "total_parks_in_tree": len(tree["parks"]),
            "total_matched": total,
            "truncated": total > len(selected),
            "region_filter": region_text,
            "query": _clean(query) if isinstance(query, str) else None,
            "regions": regions,
            "parks": selected,
            "booking_url": BOOKING_URL,
            "cache": cache_info,
            "fetched_at": iso_utc(self._clock()),
            "note": note,
        }

    # -- availability ---------------------------------------------------------

    def _availability_url(
        self,
        map_id: int,
        resource_location_id: int | None,
        start: date,
        end: date,
        party_size: int,
    ) -> str:
        params: list[tuple[str, Any]] = [("mapId", map_id)]
        if resource_location_id is not None:
            params.append(("resourceLocationId", resource_location_id))
        params.extend(
            [
                ("bookingCategoryId", 0),
                ("equipmentCategoryId", -32768),
                ("subEquipmentCategoryId", -32768),
                ("startDate", start.isoformat()),
                ("endDate", end.isoformat()),
                ("partySize", party_size),
                ("numAdults", party_size),
                ("numChildren", 0),
                ("isReserving", "true"),
                ("getDailyAvailability", "true"),
                ("numEquipment", 1),
                ("filterData", "[]"),
            ]
        )
        return f"{AVAILABILITY_URL}?{urllib.parse.urlencode(params)}"

    def _fetch_availability(
        self,
        map_id: int,
        resource_location_id: int | None,
        start: date,
        end: date,
        party_size: int,
    ) -> tuple[dict[str, Any], str]:
        url = self._availability_url(map_id, resource_location_id, start, end, party_size)
        payload = self._fetch_json("ontario-parks availability", url)
        if not isinstance(payload, dict):
            raise OntarioError(
                "ontario-parks availability: unexpected response format (expected a JSON object).",
                reason="bad_upstream_response",
            )
        return payload, url

    def _throttle(self) -> None:
        if self._sleeper is not None:
            self._sleeper(REQUEST_SPACING_SECONDS)

    def _resolve_park(
        self,
        tree: dict[str, Any],
        park: Any,
        map_id: Any,
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]] | None]:
        """Return (park_entry, None) or (None, matches) when the name is ambiguous."""
        if map_id is not None:
            if isinstance(map_id, bool) or not isinstance(map_id, int):
                raise OntarioError(
                    "map_id must be an integer park map id (negative, from campsites_parks)",
                    reason="invalid_arguments",
                )
            if map_id >= 0:
                raise OntarioError(
                    "map_id must be a negative Ontario Parks map id (see campsites_parks)",
                    reason="invalid_arguments",
                )
            for item in tree["parks"]:
                if item["map_id"] == map_id:
                    return item, None
            meta = tree["maps_by_id"].get(map_id)
            if meta is not None:
                if meta["is_root"] or meta["map_id"] in tree["root_map_ids"]:
                    raise OntarioError(
                        f"map_id {map_id} is the All Parks root map, not a park. Use campsites_parks "
                        "to pick a park map_id.",
                        reason="invalid_arguments",
                    )
                return (
                    {
                        "name": meta.get("name") or f"Map {map_id}",
                        "map_id": map_id,
                        "region": None,
                        "parent_map_id": meta.get("parent_map_id"),
                        "resource_location_id": meta.get("resource_location_id"),
                        "url": BOOKING_URL if meta["map_id"] in tree["region_ids"] else booking_url_for(map_id, meta.get("resource_location_id")),
                    },
                    None,
                )
            # Not in the cached tree (e.g. a section map id): query it directly without a
            # resourceLocationId; the availability endpoint accepts mapId on its own.
            return (
                {
                    "name": f"Map {map_id}",
                    "map_id": map_id,
                    "region": None,
                    "parent_map_id": None,
                    "resource_location_id": None,
                    "url": booking_url_for(map_id, None),
                    "unlisted": True,
                },
                None,
            )

        if park is None:
            raise OntarioError(
                "provide park (a park/campground name from campsites_parks) or map_id.",
                reason="invalid_arguments",
            )
        if not isinstance(park, str):
            raise OntarioError("park must be text", reason="invalid_arguments")
        park_text = _clean(park)
        if not park_text:
            raise OntarioError(
                "provide park (a park/campground name from campsites_parks) or map_id.",
                reason="invalid_arguments",
            )
        if len(park_text) > 120:
            raise OntarioError("park must be 120 characters or fewer", reason="invalid_arguments")
        wanted = _normalize_name(park_text)
        tokens = wanted.split()
        exact: list[dict[str, Any]] = []
        partial: list[dict[str, Any]] = []
        for item in tree["parks"]:
            name = _normalize_name(item["name"])
            if name == wanted:
                exact.append(item)
            elif wanted in name or (tokens and all(token in name.split() for token in tokens)):
                partial.append(item)
        matches = exact or partial
        if not matches:
            raise OntarioError(
                f"No Ontario Parks park or campground matched '{park_text}'. Use campsites_parks "
                "(with query=...) to list valid park maps.",
                reason="not_found",
            )
        if len(matches) > 1:
            return None, matches
        return matches[0], None

    def availability(
        self,
        *,
        park: Any = None,
        map_id: Any = None,
        start_date: Any = None,
        nights: Any = 1,
        party_size: Any = DEFAULT_PARTY_SIZE,
        include_sites: Any = False,
    ) -> dict[str, Any]:
        start = _parse_date(start_date)
        if park is None and map_id is None:
            raise OntarioError(
                "provide park (a park/campground name from campsites_parks) or map_id.",
                reason="invalid_arguments",
            )
        today = _today_toronto(self._clock())
        if start < today:
            raise OntarioError(
                f"start_date {start.isoformat()} is in the past; use {today.isoformat()} or later.",
                reason="invalid_arguments",
            )

        nights_raw = _num(nights)
        if isinstance(nights, bool) or nights_raw is None or not float(nights_raw).is_integer():
            raise OntarioError(
                f"nights must be an integer between {MIN_NIGHTS} and {HARD_MAX_NIGHTS}",
                reason="invalid_arguments",
            )
        nights_count = int(nights_raw)
        if nights_count < MIN_NIGHTS or nights_count > HARD_MAX_NIGHTS:
            raise OntarioError(
                f"nights must be between {MIN_NIGHTS} and {HARD_MAX_NIGHTS}",
                reason="invalid_arguments",
            )
        max_nights = self._max_nights()
        if nights_count > max_nights:
            raise OntarioError(
                f"nights {nights_count} exceeds the configured max_nights of {max_nights}. "
                "Ontario Parks car camping allows 7, 14 or 23 nights depending on park and "
                "season; raise max_nights (up to 23) in plugin settings if you need a longer stay.",
                reason="invalid_arguments",
            )

        party_raw = _num(party_size)
        if isinstance(party_size, bool) or party_raw is None or not float(party_raw).is_integer():
            raise OntarioError(
                f"party_size must be an integer between {MIN_PARTY_SIZE} and {MAX_PARTY_SIZE}",
                reason="invalid_arguments",
            )
        party_count = int(party_raw)
        if party_count < MIN_PARTY_SIZE or party_count > MAX_PARTY_SIZE:
            raise OntarioError(
                f"party_size must be between {MIN_PARTY_SIZE} and {MAX_PARTY_SIZE}",
                reason="invalid_arguments",
            )

        tree, cache_info = self._get_tree()

        end = start + timedelta(days=nights_count)
        entry, matches = self._resolve_park(tree, park, map_id)
        now_iso = iso_utc(self._clock())

        if matches is not None:
            capped = matches[:25]
            return {
                "ok": True,
                "ambiguous": True,
                "query": _clean(park),
                "count": len(capped),
                "total_matches": len(matches),
                "matches_truncated": len(matches) > len(capped),
                "matches": capped,
                "booking_url": BOOKING_URL,
                "note": (
                    f"Multiple Ontario Parks maps match '{_clean(park)}'. Call campsites_availability "
                    "again with map_id set to one of the matches (or use a fuller park name). "
                    + NOTE_BASE
                ),
                "fetched_at": now_iso,
            }

        assert entry is not None
        target_map_id = int(entry["map_id"])
        target_rl = entry.get("resource_location_id")
        is_region = target_map_id in tree["region_ids"]
        is_root = target_map_id in tree["root_map_ids"]

        fetched_maps = 0
        discovered: dict[int, dict[str, Any]] = {}
        queue: deque[tuple[int, int | None, int]] = deque()
        first_url: str | None = None

        def _fetch_one(mid: int, rl: int | None) -> dict[str, Any]:
            nonlocal fetched_maps, first_url
            if fetched_maps > 0:
                self._throttle()
            payload, url = self._fetch_availability(mid, rl, start, end, party_count)
            if first_url is None:
                first_url = url
            fetched_maps += 1
            return payload

        target_payload = _fetch_one(target_map_id, target_rl)
        target_links = _extract_links(target_payload)
        for child_id, codes in target_links.items():
            child_verdict = _classify_codes(codes, nights_count)
            discovered[child_id] = {
                "map_id": child_id,
                "daily_codes": _stay_codes(codes, nights_count),
                "label": child_verdict["availability_label"],
                "available": child_verdict["available"],
                "partial": child_verdict["partial"],
                "fetched": False,
            }
        if not is_region and not is_root:
            for child_id in target_links:
                queue.append((child_id, target_rl, 1))

        site_results: list[dict[str, Any]] = []
        code_counter: dict[str, int] = {}

        def _collect(map_id_for_sites: int, payload: dict[str, Any]) -> None:
            resources = _extract_resources(payload)
            for site_id, codes in resources.items():
                window = _stay_codes(codes, nights_count)
                for code in window:
                    code_counter[str(code)] = code_counter.get(str(code), 0) + 1
                verdict = _classify_codes(codes, nights_count)
                site_results.append(
                    {
                        "site": site_id,
                        "map_id": map_id_for_sites,
                        "availability_label": verdict["availability_label"],
                        "available": verdict["available"],
                        "partial": verdict["partial"],
                        "nights_available": verdict["nights_available"],
                        "nights": nights_count,
                    }
                )

        _collect(target_map_id, target_payload)
        maps_truncated = False
        visited = {target_map_id}
        while queue and fetched_maps < MAX_MAPS_PER_QUERY:
            child_id, child_rl, depth = queue.popleft()
            if child_id in visited:
                continue
            visited.add(child_id)
            child_payload = _fetch_one(child_id, child_rl)
            _collect(child_id, child_payload)
            child_links = _extract_links(child_payload)
            entry_summary = discovered.get(child_id)
            resources = _extract_resources(child_payload)
            verdicts = [_classify_codes(codes, nights_count) for codes in resources.values()]
            if entry_summary is None:
                entry_summary = {"map_id": child_id, "daily_codes": [], "label": None}
                discovered[child_id] = entry_summary
            entry_summary.update(
                {
                    "fetched": True,
                    "total_sites": len(verdicts),
                    "available_sites": sum(1 for item in verdicts if item["available"]),
                    "partial_sites": sum(
                        1 for item in verdicts if item["partial"] and not item["available"]
                    ),
                    "unavailable_sites": sum(
                        1
                        for item in verdicts
                        if not item["available"] and not item["partial"]
                    ),
                }
            )
            if verdicts:
                # Prefer the section's own site counts over the parent's coarse map-level code.
                entry_summary["label"] = (
                    "Available"
                    if entry_summary["available_sites"]
                    else ("Partially available" if entry_summary["partial_sites"] else "Unavailable")
                )
                entry_summary["available"] = entry_summary["available_sites"] > 0
                entry_summary["partial"] = (
                    entry_summary["partial_sites"] > 0 and entry_summary["available_sites"] == 0
                )
            if child_links and depth < MAX_CHILD_DEPTH:
                for grandchild_id, grandchild_codes in child_links.items():
                    if grandchild_id in visited:
                        continue
                    grandchild_verdict = _classify_codes(grandchild_codes, nights_count)
                    discovered.setdefault(
                        grandchild_id,
                        {
                            "map_id": grandchild_id,
                            "daily_codes": _stay_codes(grandchild_codes, nights_count),
                            "label": grandchild_verdict["availability_label"],
                            "available": grandchild_verdict["available"],
                            "partial": grandchild_verdict["partial"],
                            "fetched": False,
                        },
                    )
                    queue.append((grandchild_id, child_rl, depth + 1))
        if queue:
            maps_truncated = True

        # Merge duplicate site ids across maps (keep the first).
        unique_sites: dict[str, dict[str, Any]] = {}
        for item in site_results:
            unique_sites.setdefault(str(item["site"]), item)
        all_sites = list(unique_sites.values())

        available_count = sum(1 for item in all_sites if item["available"])
        partial_count = sum(1 for item in all_sites if item["partial"] and not item["available"])
        unavailable_count = len(all_sites) - available_count - partial_count
        total_sites = len(all_sites)

        result: dict[str, Any] = {
            "ok": True,
            "park": entry.get("name"),
            "map_id": target_map_id,
            "region": entry.get("region"),
            "resource_location_id": target_rl,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "nights": nights_count,
            "party_size": party_count,
            "available_sites": available_count,
            "partial_sites": partial_count,
            "unavailable_sites": unavailable_count,
            "total_sites": total_sites,
            "availability_counts": {
                "available": available_count,
                "partial": partial_count,
                "unavailable": unavailable_count,
            },
            "code_counts": dict(sorted(code_counter.items(), key=lambda kv: int(kv[0]))),
            "source_url": first_url,
            "booking_url": entry.get("url") or booking_url_for(target_map_id, target_rl),
            "fetched_at": iso_utc(self._clock()),
            "cache": cache_info,
            "note": NOTE_BASE,
        }
        if entry.get("unlisted"):
            result["note"] = (
                f"map_id {target_map_id} was not in the cached park list; it was queried directly. "
                + NOTE_BASE
            )
        if is_region:
            result["note"] = (
                f"map_id {target_map_id} is a region map ({entry.get('name')}), not a single park; "
                "site counts cover the region map itself. Pick a park map_id from campsites_parks "
                "to check individual campgrounds. " + NOTE_BASE
            )
        if discovered:
            result["maps"] = list(discovered.values())
            result["maps_truncated"] = maps_truncated
            if maps_truncated:
                result["note"] = (
                    f"Only {fetched_maps} maps were queried (politeness cap per request); "
                    "totals cover the fetched maps only. Re-run with a section map_id for exact "
                    "counts. " + result["note"]
                )

        if include_sites:
            capped_sites = all_sites[:MAX_SITES]
            result["sites"] = capped_sites
            result["sites_truncated"] = total_sites > len(capped_sites)
            if result["sites_truncated"]:
                result["note"] = (
                    f"Per-site list capped at {MAX_SITES} of {total_sites} sites. " + result["note"]
                )
        return result

    # -- rules ----------------------------------------------------------------

    def rules(self) -> dict[str, Any]:
        now = float(self._clock())
        page_text: str | None = None
        fallback_reason: str | None = None
        try:
            raw_html = self._fetch_text("ontario-parks rules", RULES_URL)
            text = html_to_text(raw_html)
            lowered = text.casefold()
            if "five months in advance" in lowered and "rules and regulations" in lowered:
                page_text = text
            else:
                fallback_reason = (
                    "the official rules page was fetched but did not contain the expected rule "
                    "text (it may have changed or returned an interstitial page)"
                )
        except OntarioError as exc:
            fallback_reason = str(exc)

        rules: list[dict[str, Any]] = []
        lowered_page = page_text.casefold() if page_text is not None else None
        for item in RULES:
            verified: bool | None = None
            if lowered_page is not None:
                verified = all(keyword.casefold() in lowered_page for keyword in item["keywords"])
            rules.append(
                {
                    "id": item["id"],
                    "topic": item["topic"],
                    "rule": item["rule"],
                    "verified": verified,
                }
            )

        source = "live" if page_text is not None else "stored"
        notes = [
            "Rules come from the official Ontario Parks Rules and Regulations page; the page can "
            "change and park-specific exceptions exist.",
            "This lookup is read-only and never books, holds, carts or pays for a site.",
        ]
        note = (
            "Parsed live from the official Ontario Parks rules page; verified flags show whether "
            "each rule's key phrases appeared on the page."
            if source == "live"
            else (
                "Could not verify the official rules page live"
                + (f" ({fallback_reason})" if fallback_reason else "")
                + f"; returning the stored concise summary. Confirm at {RULES_URL}."
            )
        )
        return {
            "ok": True,
            "source": source,
            "source_url": RULES_URL,
            "fetched_at": iso_utc(now),
            "rules": rules,
            "fallback_reason": fallback_reason,
            "phone": PHONE,
            "booking_url": BOOKING_URL,
            "notes": notes,
            "note": note,
        }

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        now = float(self._clock())
        ttl_hours = self._cache_ttl_hours()
        cached = self._read_cache()
        cache_path = self._cache_path()
        age_seconds = (now - cached["fetched_ts"]) if cached is not None else None
        fresh = (
            cached is not None
            and ttl_hours > 0
            and age_seconds is not None
            and 0 <= age_seconds < ttl_hours * 3600
        )
        tree = self._build_tree(cached["maps"]) if cached is not None else None
        cache_info: dict[str, Any] = {
            "path": str(cache_path),
            "exists": cache_path.exists(),
            "valid": cached is not None,
            "age_hours": round(max(0.0, age_seconds) / 3600.0, 2) if age_seconds is not None else None,
            "ttl_hours": ttl_hours,
            "fresh": fresh,
            "fetched_at": cached["fetched_at"] if cached is not None else None,
            "map_count": len(cached["maps"]) if cached is not None else 0,
            "park_count": len(tree["parks"]) if tree is not None else 0,
        }
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": PLUGIN_VERSION,
            "toolset": TOOLSET,
            "tools": [
                "campsites_status",
                "campsites_parks",
                "campsites_availability",
                "campsites_rules",
            ],
            "provider": "Ontario Parks (Camis5 / GoingToCamp-compatible reservation API)",
            "host": HOST,
            "base_url": BASE_URL,
            "booking_url": BOOKING_URL,
            "phone": PHONE,
            "rules_url": RULES_URL,
            "api": {
                "read_only": True,
                "endpoints": {
                    "map_tree": MAP_TREE_URL,
                    "availability": AVAILABILITY_URL,
                    "rules": RULES_URL,
                    "booking": BOOKING_RESULTS_URL,
                },
                "live_verified": False,
                "verification_checked": "2027-01-02",
                "verification_note": (
                    "Live probes on 2027-01-02 from this host got HTTP 403 Azure WAF captcha HTML "
                    "from the reservation homepage and API paths on reservations.ontarioparks.ca "
                    "and reservations.ontarioparks.com; no JSON payload could be verified live. "
                    "The official rules page returned HTTP 200 and is parsed live. Endpoint paths "
                    "and response shapes follow public 2026 references (ontariocamps.app Camis5 "
                    "client, apiclay route notes, camply GoingToCamp/Camis findings)."
                ),
            },
            "cache": cache_info,
            "settings": {
                "cache_ttl_hours": ttl_hours,
                "request_timeout_seconds": self._int_setting(
                    "request_timeout_seconds",
                    DEFAULT_TIMEOUT_SECONDS,
                    MIN_TIMEOUT_SECONDS,
                    MAX_TIMEOUT_SECONDS,
                ),
                "max_nights": self._max_nights(),
            },
            "limits": {
                "nights_hard_max": HARD_MAX_NIGHTS,
                "party_size_min": MIN_PARTY_SIZE,
                "party_size_max": MAX_PARTY_SIZE,
                "parks_limit_default": DEFAULT_PARKS_LIMIT,
                "parks_limit_max": MAX_PARKS_LIMIT,
                "sites_cap": MAX_SITES,
                "maps_per_query_cap": MAX_MAPS_PER_QUERY,
            },
            "safety": {
                "read_only": True,
                "books_or_holds_sites": False,
                "handles_accounts": False,
                "handles_payment": False,
                "note": (
                    "This plugin only reads public availability. It never books, holds, carts or "
                    "pays for a site and never asks for reservation-account credentials. Complete "
                    f"any booking yourself at {BOOKING_URL} or {PHONE}."
                ),
            },
            "rules_notes": [
                "Bookings open up to five months before arrival; July 29–31 arrivals open March 1 "
                "at 7:00am ET (February 29 at 7:00am ET for July 29 in a leap year).",
                "A non-refundable reservation fee is charged at booking; full camping fees are due "
                "at the time of reservation.",
                "Arrival-day reservations can be made until 9:00pm; check-in is after 2:00pm and "
                "check-out before 2:00pm.",
                "Campsites hold at most 6 people (unless one family of parents and children); the "
                "permit holder must be 16+ (21+ for roofed accommodation).",
                "Maximum stay is 7 or 14 nights at select parks between July 1 and Labour Day, "
                "otherwise 23 nights (backcountry 16 nights per site).",
            ],
            "notes": [
                "Unofficial endpoint: Ontario Parks does not publish this API; it can change "
                "without notice. When it does, tools return a clear ToolError instead of guessing.",
                "The reservation site is fronted by Azure WAF; HTTP 403 captcha challenges are "
                "reported as reason='blocked' and are not retried in a loop.",
                "The map tree is cached under the plugin data directory (atomic replace) for "
                "cache_ttl_hours; set 0 to always refresh.",
                "No credentials, cookies, telemetry, subprocesses or third-party services are used. "
                "Only Python stdlib HTTPS requests to Ontario Parks are made.",
            ],
            "fetched_at": iso_utc(now),
        }
