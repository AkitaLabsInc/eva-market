"""Timezone, meeting conversion and meeting-overlap planning for time-desk.

Sources
-------

* **Open-Meteo Geocoding API** (keyless):
  ``https://geocoding-api.open-meteo.com/v1/search``.
  Live probes on 2027-01-02: ``?name=Toronto&count=2&language=en&format=json``
  returned HTTP 200 with ``{"results": [{name, latitude, longitude, country,
  country_code, admin1?, timezone, population, ...}]}``; an unknown name (and a
  single-character name) returned ``{"generationtime_ms": ...}`` with no
  ``results`` key; ``count=0`` returned HTTP 400
  ``{"error": true, "reason": "Parameter count must be between 1 and 100."}``.
  Docs: https://open-meteo.com/en/docs/geocoding-api. Location data is based on
  GeoNames; the hosted API is free for non-commercial use.
* **Python zoneinfo + host IANA tz database** for all time math. Live check on
  this host (2027-01-02): 598 zones available including America/Toronto, UTC,
  Europe/London and Asia/Tokyo. No DST rules are invented here: offsets,
  abbreviations and transitions come from ZoneInfo (the host's tzdata). The
  host's ``TZDATA_VERSION`` file is reported when present.

Production transport is stdlib ``urllib`` only: HTTPS, per-request timeout, a
descriptive User-Agent and a response size cap. Tests inject a
``fetcher(url, headers)`` returning decoded JSON or monkeypatch
``urllib.request.urlopen`` so no test touches the network.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import zoneinfo
from datetime import date as date_cls
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "Eva Time Desk/0.1 (contact@example.invalid)"

GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
DOCS_URL = "https://open-meteo.com/en/docs/geocoding-api"

MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_PLACE_CHARS = 120

LOOKUP_DEFAULT_LIMIT = 5
LOOKUP_MAX_LIMIT = 10

CONVERT_MAX_ZONES = 8
OVERLAP_MIN_ZONES = 2
OVERLAP_MAX_ZONES = 6
BUSINESS_START_HOUR = 9
BUSINESS_END_HOUR = 17
BUSINESS_HOURS_LABEL = "09:00-17:00"

GEO_ATTRIBUTION = (
    "Geocoding: Open-Meteo Geocoding API (https://open-meteo.com) — location "
    "data based on GeoNames (https://www.geonames.org)."
)
TZ_ATTRIBUTION = "Timezone rules: IANA tz database via Python zoneinfo."
ATTRIBUTION = f"{GEO_ATTRIBUTION} {TZ_ATTRIBUTION}"

WEEKDAYS = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 15,
    "default_lookup_limit": LOOKUP_DEFAULT_LIMIT,
    "language": "en",
}

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

Fetcher = Callable[[str, dict[str, str]], Any]


class TimeError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


# -- small helpers -----------------------------------------------------------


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


def _offset_str(delta: timedelta | None) -> str:
    if delta is None:
        return "+00:00"
    total = int(delta.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    hours, rem = divmod(total, 3600)
    minutes = rem // 60
    return f"{sign}{hours:02d}:{minutes:02d}"


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _weekday(dt: datetime) -> str:
    return WEEKDAYS[dt.weekday()]


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def validate_zone(value: Any) -> tuple[str, zoneinfo.ZoneInfo]:
    """Validate an IANA timezone name and return (name, ZoneInfo)."""
    if not isinstance(value, str):
        raise TimeError(
            "Timezone must be an IANA name such as 'America/Toronto' or 'UTC'.",
            reason="invalid_zone",
        )
    name = value.strip()
    if (
        not name
        or len(name) > 64
        or name.startswith("/")
        or ".." in name
        or "\\" in name
    ):
        raise TimeError(
            f"Unknown IANA timezone {value!r}. Use names like 'America/Toronto' or 'UTC'.",
            reason="invalid_zone",
        )
    try:
        zone = zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise TimeError(
            f"Unknown IANA timezone {name!r}. Use names like 'America/Toronto' or 'UTC'.",
            reason="invalid_zone",
        ) from exc
    return name, zone


def parse_when(value: Any) -> datetime:
    """Parse an ISO 8601 datetime; date-only strings are rejected."""
    if not isinstance(value, str):
        raise TimeError(
            "when must be an ISO 8601 datetime string.", reason="invalid_datetime"
        )
    text = value.strip()
    if not text or len(text) > 64:
        raise TimeError(
            "when must be an ISO 8601 datetime, e.g. 2027-01-02T09:00 or 2027-01-02T14:00:00Z.",
            reason="invalid_datetime",
        )
    if "T" not in text and "t" not in text and " " not in text:
        raise TimeError(
            "when must include a time (ISO 8601 datetime, e.g. 2027-01-02T09:00); "
            "date-only values are not accepted because they are ambiguous across zones.",
            reason="invalid_datetime",
        )
    candidate = text
    if candidate.endswith(("Z", "z")):
        candidate = candidate[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise TimeError(
            f"Could not parse when={text!r} as an ISO 8601 datetime "
            "(example: 2027-01-02T09:00 or 2027-01-02T14:00:00Z).",
            reason="invalid_datetime",
        ) from exc
    if parsed.tzinfo is not None and parsed.utcoffset() is None:
        raise TimeError(
            f"when={text!r} has an unusable UTC offset.", reason="invalid_datetime"
        )
    return parsed


def resolve_local(
    naive: datetime, zone_name: str, zone: zoneinfo.ZoneInfo
) -> tuple[datetime, bool]:
    """Attach a zone to a naive local time, rejecting DST gaps.

    Returns (aware_local, ambiguous). Ambiguous fall-back times use fold=0
    (the earlier occurrence) and are flagged; spring-forward gap times do not
    exist and raise invalid_local_time.
    """
    base = naive.replace(tzinfo=zone, fold=0)
    alternate = naive.replace(tzinfo=zone, fold=1)
    ambiguous = base.utcoffset() != alternate.utcoffset()
    roundtrip = base.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)
    if roundtrip != naive:
        raise TimeError(
            f"{naive.isoformat()} does not exist in {zone_name}: it falls in a "
            "daylight-saving spring-forward gap. Pick a time outside the gap.",
            reason="nonexistent_local_time",
        )
    return base, ambiguous


def normalize_place(raw: Any) -> dict[str, Any]:
    """Normalize one Open-Meteo geocoding result."""
    if not isinstance(raw, dict):
        raise TimeError(
            "Unexpected geocoding result shape from Open-Meteo.",
            reason="bad_upstream_response",
        )
    name = _clean(raw.get("name"))
    if name is None:
        raise TimeError(
            "Open-Meteo geocoding result is missing a place name.",
            reason="bad_upstream_response",
        )
    return {
        "name": name,
        "admin1": _clean(raw.get("admin1")),
        "country": _clean(raw.get("country")),
        "country_code": _clean(raw.get("country_code")),
        "lat": _num(raw.get("latitude")),
        "lon": _num(raw.get("longitude")),
        "timezone": _clean(raw.get("timezone")),
        "population": _int_or_none(raw.get("population")),
    }


def tzdb_info() -> dict[str, Any]:
    """Report the host's IANA timezone database as exposed by zoneinfo."""
    try:
        zones = zoneinfo.available_timezones()
    except Exception:  # noqa: BLE001 - status must not fail on a broken tzdb
        zones = set()
    version = None
    for base in zoneinfo.TZPATH:
        for file_name in ("TZDATA_VERSION", "+VERSION"):
            path = os.path.join(base, file_name)
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as handle:
                    first = handle.readline().strip()
            except OSError:
                continue
            if first:
                version = first
                break
        if version:
            break
    return {
        "backend": "zoneinfo.ZoneInfo",
        "available": bool(zones) and "UTC" in zones and "America/Toronto" in zones,
        "zone_count": len(zones),
        "tzpath": list(zoneinfo.TZPATH),
        "tzdb_version": version,
    }


class TimeDesk:
    """Keyless geocoding lookup plus local zoneinfo time planning."""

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
        raw = _int_or_none(self._settings.get(key))
        if raw is None:
            return default
        return max(low, min(high, raw))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 15, 5, 120))

    def _default_lookup_limit(self) -> int:
        return self._int_setting(
            "default_lookup_limit", LOOKUP_DEFAULT_LIMIT, 1, LOOKUP_MAX_LIMIT
        )

    def _language(self) -> str:
        raw = _clean(self._settings.get("language")) or "en"
        if len(raw) > 8 or not raw.replace("-", "").isalnum():
            return "en"
        return raw

    # -- HTTP -----------------------------------------------------------------

    def _fetch_json(self, source: str, url: str) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                return self._fetcher(url, dict(headers))
            except TimeError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise TimeError(
                    f"{source}: request failed ({type(exc).__name__}).",
                    reason="network_error",
                ) from exc
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise TimeError(
                        f"{source}: response too large (over {MAX_BODY_BYTES} bytes).",
                        reason="response_too_large",
                    )
                return self._decode(body)
        except TimeError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            detail = self._http_error_detail(exc)
            if code == 400:
                suffix = f" ({detail})" if detail else ""
                raise TimeError(
                    f"{source}: Open-Meteo rejected the request (HTTP 400){suffix}.",
                    reason="invalid_request",
                ) from exc
            if code == 404:
                raise TimeError(
                    f"{source}: HTTP 404 (not found).", reason="not_found"
                ) from exc
            if code == 429:
                raise TimeError(
                    f"{source}: HTTP 429 (rate limited by Open-Meteo).",
                    reason="rate_limited",
                ) from exc
            if code >= 500:
                raise TimeError(
                    f"{source}: Open-Meteo is unavailable (HTTP {code}).",
                    reason="upstream_unavailable",
                ) from exc
            raise TimeError(f"{source}: HTTP {code}.", reason="http_error") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise TimeError(
                f"{source}: network error ({type(exc).__name__}).",
                reason="network_error",
            ) from exc

    @staticmethod
    def _http_error_detail(exc: urllib.error.HTTPError) -> str | None:
        try:
            raw = exc.read(MAX_BODY_BYTES + 1)
        except Exception:  # noqa: BLE001 - best-effort error body
            return None
        try:
            payload = json.loads(raw.decode("utf-8", "replace"))
        except (ValueError, TypeError):
            return None
        if isinstance(payload, dict):
            return _clean(payload.get("reason")) or _clean(payload.get("message"))
        return None

    @staticmethod
    def _decode(body: bytes) -> Any:
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise TimeError(
                "Open-Meteo returned a response that was not valid JSON.",
                reason="bad_upstream_response",
            ) from exc

    # -- validation helpers ---------------------------------------------------

    @staticmethod
    def _resolve_limit(value: Any, *, default: int) -> int:
        if value is None:
            return default
        number = _int_or_none(value)
        if number is None or not 1 <= number <= LOOKUP_MAX_LIMIT:
            raise TimeError(
                f"limit must be between 1 and {LOOKUP_MAX_LIMIT}"
                + (f" (got {value!r})." if number is None else f" (got {number})."),
                reason="invalid_limit",
            )
        return number

    @staticmethod
    def _zone_list(value: Any, *, label: str = "zones") -> list[str]:
        if isinstance(value, str):
            items: list[Any] = [part for part in value.split(",")]
        elif isinstance(value, (list, tuple)):
            items = list(value)
        elif value is None:
            items = []
        else:
            raise TimeError(
                f"{label} must be a list of IANA timezone names.", reason="invalid_zones"
            )
        return [item for item in items if item is not None]

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        timeout = self._timeout()
        default_limit = self._default_lookup_limit()
        language = self._language()
        zones = tzdb_info()
        return {
            "ok": True,
            "plugin": "time-desk",
            "version": VERSION,
            "keyless": True,
            "sources": {
                "geocoding": {
                    "name": "Open-Meteo Geocoding API",
                    "endpoint": GEO_URL,
                    "docs": DOCS_URL,
                    "method": "GET",
                    "params": ["name", "count", "language", "format"],
                    "response_fields": [
                        "name",
                        "admin1",
                        "country",
                        "country_code",
                        "latitude",
                        "longitude",
                        "timezone",
                        "population",
                    ],
                    "attribution": GEO_ATTRIBUTION,
                },
                "timezones": {
                    "name": "Python zoneinfo + host IANA tz database",
                    "backend": zones["backend"],
                    "available": zones["available"],
                    "zone_count": zones["zone_count"],
                    "tzpath": zones["tzpath"],
                    "tzdb_version": zones["tzdb_version"],
                    "conversions": "local — no network request",
                },
            },
            "limits": {
                "lookup_default_limit": default_limit,
                "lookup_max_limit": LOOKUP_MAX_LIMIT,
                "place_max_chars": MAX_PLACE_CHARS,
                "convert_max_zones": CONVERT_MAX_ZONES,
                "overlap_min_zones": OVERLAP_MIN_ZONES,
                "overlap_max_zones": OVERLAP_MAX_ZONES,
                "business_hours_local": BUSINESS_HOURS_LABEL,
                "business_days_local": "Mon-Fri",
                "overlap_date_basis": "UTC calendar date",
            },
            "settings": {
                "request_timeout_seconds": timeout,
                "default_lookup_limit": default_limit,
                "language": language,
            },
            "timeout_seconds": timeout,
            "response_bytes_max": MAX_BODY_BYTES,
            "attribution": ATTRIBUTION,
            "geocoding_live_probe": (
                "2027-01-02: GET /v1/search?name=Toronto&count=2&language=en&format=json "
                "answered HTTP 200 with a results list; unknown and single-character "
                "names returned no results key; count=0 answered HTTP 400."
            ),
            "caveats": [
                "Timezone offsets, abbreviations and DST transitions come only from the host's IANA tz database via Python zoneinfo; the plugin does not invent DST rules. Political or boundary changes appear only after the host's tzdata is updated.",
                "IANA zones are representative areas, not points: a city or region can span multiple zones, and a geocoded place timezone is an approximation near boundaries. Verify legal-, travel- or safety-critical times against an authoritative source.",
                "Open-Meteo geocoding data is based on GeoNames; the hosted API is free for non-commercial use (commercial use requires an Open-Meteo subscription/API key).",
                "Open-Meteo matches two-character names exactly and three or more characters by normalized prefix; single-character searches return no results. Append a country or region after a comma to disambiguate.",
                "time_convert rejects local times inside a DST spring-forward gap (they do not exist) and uses the earlier occurrence (fold=0) for ambiguous fall-back times, flagged in the result.",
                "time_overlap checks 09:00-17:00 local time on Mon-Fri only, uses the requested UTC calendar date, and knows nothing about public holidays or one-off closures.",
                "The plugin is read-only: at most one HTTPS GET to geocoding-api.open-meteo.com per lookup; time_now, time_convert and time_overlap make no network requests. No API key, no telemetry, no subprocesses, nothing written to disk.",
            ],
            "live_verified": "2027-01-02",
            "notes": [
                "Use time_lookup to resolve a city name to an IANA timezone, then time_now, time_convert or time_overlap for meeting planning.",
                "All conversions are exact integer-minute offsets from the tz database; no floating-point date math or locale-dependent names are used.",
            ],
        }

    # -- lookup ---------------------------------------------------------------

    def lookup(self, place: Any, limit: Any = None) -> dict[str, Any]:
        if not isinstance(place, str):
            raise TimeError(
                "place must be a place name or postal code.", reason="invalid_place"
            )
        name = " ".join(place.split())
        if not name:
            raise TimeError(
                "place is required (a city, town or postal code).", reason="invalid_place"
            )
        if len(name) > MAX_PLACE_CHARS:
            raise TimeError(
                f"place is too long (max {MAX_PLACE_CHARS} characters).",
                reason="invalid_place",
            )
        if len(name) < 2:
            raise TimeError(
                "place must be at least 2 characters (Open-Meteo returns no results "
                "for single-character searches).",
                reason="invalid_place",
            )
        resolved = self._resolve_limit(limit, default=self._default_lookup_limit())
        params = urllib.parse.urlencode(
            {
                "name": name,
                "count": resolved,
                "language": self._language(),
                "format": "json",
            }
        )
        url = f"{GEO_URL}?{params}"
        data = self._fetch_json("geocoding", url)
        if isinstance(data, dict) and data.get("error"):
            detail = _clean(data.get("reason")) or "unknown error"
            raise TimeError(
                f"Open-Meteo geocoding error: {detail}.", reason="upstream_error"
            )
        if not isinstance(data, dict):
            raise TimeError(
                "Unexpected geocoding response shape from Open-Meteo.",
                reason="bad_upstream_response",
            )
        raw_results = data.get("results", [])
        if not isinstance(raw_results, list):
            raise TimeError(
                "Unexpected geocoding results shape from Open-Meteo.",
                reason="bad_upstream_response",
            )
        results = [normalize_place(item) for item in raw_results[:resolved]]
        return {
            "ok": True,
            "provider": "Open-Meteo Geocoding API",
            "place": name,
            "limit": resolved,
            "count": len(results),
            "results": results,
            "source_url": url,
            "attribution": GEO_ATTRIBUTION,
            "note": (
                "Geocoding matches are candidates, not authoritative assignments; "
                "`timezone` is the IANA zone Open-Meteo lists for the place."
            ),
        }

    # -- now ------------------------------------------------------------------

    def now(self, zone: Any, *, now: datetime | None = None) -> dict[str, Any]:
        name, zi = validate_zone(zone)
        current = _as_utc(now) if now is not None else datetime.now(timezone.utc)
        local = current.astimezone(zi)
        offset = local.utcoffset()
        return {
            "ok": True,
            "zone": name,
            "local_time": _iso(local),
            "utc_time": _iso(current),
            "utc_offset": _offset_str(offset),
            "offset_minutes": int(offset.total_seconds() // 60) if offset else 0,
            "abbreviation": local.tzname() or "",
            "date": local.date().isoformat(),
            "weekday": _weekday(local),
        }

    # -- convert --------------------------------------------------------------

    def convert(
        self,
        when: Any,
        from_zone: Any,
        to_zone: Any = None,
        to_zones: Any = None,
    ) -> dict[str, Any]:
        from_name, from_zi = validate_zone(from_zone)
        parsed = parse_when(when)
        ambiguous_from = False
        if parsed.tzinfo is None:
            from_local, ambiguous_from = resolve_local(parsed, from_name, from_zi)
            instant = from_local.astimezone(timezone.utc)
        else:
            instant = parsed.astimezone(timezone.utc)
            from_local = instant.astimezone(from_zi)

        raw_targets: list[Any] = []
        if to_zone is not None:
            raw_targets.append(to_zone)
        if to_zones is not None:
            raw_targets.extend(self._zone_list(to_zones, label="to_zones"))
        if not raw_targets:
            raise TimeError(
                "Provide at least one target timezone (to_zone or to_zones).",
                reason="invalid_zones",
            )
        if len(raw_targets) > CONVERT_MAX_ZONES:
            raise TimeError(
                f"At most {CONVERT_MAX_ZONES} target timezones are allowed "
                f"(got {len(raw_targets)}).",
                reason="invalid_zones",
            )

        targets: list[tuple[str, zoneinfo.ZoneInfo]] = []
        seen: set[str] = set()
        for value in raw_targets:
            name, zi = validate_zone(value)
            if name in seen:
                continue
            seen.add(name)
            targets.append((name, zi))

        from_offset = from_local.utcoffset()
        targets_out: list[dict[str, Any]] = []
        for name, zi in targets:
            local = instant.astimezone(zi)
            targets_out.append(
                {
                    "zone": name,
                    "local_time": _iso(local),
                    "utc": _iso(instant),
                    "utc_offset": _offset_str(local.utcoffset()),
                    "offset_minutes": (
                        int(local.utcoffset().total_seconds() // 60)
                        if local.utcoffset()
                        else 0
                    ),
                    "abbreviation": local.tzname() or "",
                    "date": local.date().isoformat(),
                    "weekday": _weekday(local),
                    "day_shift": (local.date() - from_local.date()).days,
                }
            )

        notes: list[str] = []
        if ambiguous_from:
            notes.append(
                f"{parsed.replace(tzinfo=None).isoformat()} is ambiguous in "
                f"{from_name} (daylight-saving fall-back); the earlier occurrence "
                "(fold=0) was used."
            )
        if parsed.tzinfo is not None:
            notes.append(
                "when carried an explicit offset or Z, so it was treated as an "
                "absolute instant and `from` shows that instant in from_zone."
            )
        return {
            "ok": True,
            "from": {
                "zone": from_name,
                "local_time": _iso(from_local),
                "utc": _iso(instant),
                "utc_offset": _offset_str(from_offset),
                "offset_minutes": (
                    int(from_offset.total_seconds() // 60) if from_offset else 0
                ),
                "abbreviation": from_local.tzname() or "",
                "date": from_local.date().isoformat(),
                "weekday": _weekday(from_local),
                "ambiguous": ambiguous_from,
            },
            "to": targets_out,
            "count": len(targets_out),
            "notes": notes,
        }

    # -- overlap --------------------------------------------------------------

    def overlap(
        self,
        zones: Any,
        date: Any = None,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        raw_zones = self._zone_list(zones, label="zones")
        if len(raw_zones) < OVERLAP_MIN_ZONES:
            raise TimeError(
                f"At least {OVERLAP_MIN_ZONES} timezones are required "
                f"(got {len(raw_zones)}).",
                reason="invalid_zones",
            )
        if len(raw_zones) > OVERLAP_MAX_ZONES:
            raise TimeError(
                f"At most {OVERLAP_MAX_ZONES} timezones are allowed "
                f"(got {len(raw_zones)}).",
                reason="invalid_zones",
            )
        validated: list[tuple[str, zoneinfo.ZoneInfo]] = []
        seen: set[str] = set()
        for value in raw_zones:
            name, zi = validate_zone(value)
            if name in seen:
                continue
            seen.add(name)
            validated.append((name, zi))
        if len(validated) < OVERLAP_MIN_ZONES:
            raise TimeError(
                f"At least {OVERLAP_MIN_ZONES} distinct timezones are required "
                f"(got {len(validated)}).",
                reason="invalid_zones",
            )

        defaulted = date is None
        if defaulted:
            base = _as_utc(now) if now is not None else datetime.now(timezone.utc)
            utc_date = base.date()
        else:
            if not isinstance(date, str) or not DATE_RE.fullmatch(date.strip()):
                raise TimeError(
                    "date must be a UTC calendar date in YYYY-MM-DD form "
                    "(e.g. 2027-01-04).",
                    reason="invalid_date",
                )
            try:
                utc_date = date_cls.fromisoformat(date.strip())
            except ValueError as exc:
                raise TimeError(
                    f"date={date!r} is not a valid calendar date (use YYYY-MM-DD).",
                    reason="invalid_date",
                ) from exc

        day_start = datetime(
            utc_date.year, utc_date.month, utc_date.day, tzinfo=timezone.utc
        )
        day_end = day_start + timedelta(days=1)

        per_zone: list[list[tuple[datetime, datetime]]] = []
        for _name, zi in validated:
            windows: list[tuple[datetime, datetime]] = []
            for delta in (-1, 0, 1):
                local_date = utc_date + timedelta(days=delta)
                if local_date.weekday() >= 5:
                    continue
                naive_start = datetime(
                    local_date.year,
                    local_date.month,
                    local_date.day,
                    BUSINESS_START_HOUR,
                )
                naive_end = datetime(
                    local_date.year,
                    local_date.month,
                    local_date.day,
                    BUSINESS_END_HOUR,
                )
                local_start = naive_start.replace(tzinfo=zi, fold=0)
                local_end = naive_end.replace(tzinfo=zi, fold=0)
                # Skip a local business window that does not exist (rare DST jump).
                if (
                    local_start.astimezone(timezone.utc)
                    .astimezone(zi)
                    .replace(tzinfo=None)
                    != naive_start
                ):
                    continue
                if (
                    local_end.astimezone(timezone.utc)
                    .astimezone(zi)
                    .replace(tzinfo=None)
                    != naive_end
                ):
                    continue
                start_utc = max(local_start.astimezone(timezone.utc), day_start)
                end_utc = min(local_end.astimezone(timezone.utc), day_end)
                if start_utc < end_utc:
                    windows.append((start_utc, end_utc))
            per_zone.append(_merge_windows(windows))

        common: list[tuple[datetime, datetime]] | None = None
        for windows in per_zone:
            if common is None:
                common = list(windows)
            else:
                common = _intersect_windows(common, windows)
            if not common:
                break
        if common is None:
            common = []

        overlap_hours: list[dict[str, Any]] = []
        for start_utc, end_utc in common:
            local_times = {
                name: start_utc.astimezone(zi).strftime("%H:%M")
                for name, zi in validated
            }
            overlap_hours.append(
                {
                    "start_utc": _iso(start_utc),
                    "end_utc": _iso(end_utc),
                    "duration_minutes": int(
                        (end_utc - start_utc).total_seconds() // 60
                    ),
                    "local_times": local_times,
                }
            )

        noon_utc = day_start + timedelta(hours=12)
        zones_info = [
            {
                "zone": name,
                "local_9_17": BUSINESS_HOURS_LABEL,
                "offset": _offset_str(noon_utc.astimezone(zi).utcoffset()),
            }
            for name, zi in validated
        ]
        none = not overlap_hours
        return {
            "ok": True,
            "date": utc_date.isoformat(),
            "date_basis": "UTC calendar date",
            "date_defaulted": defaulted,
            "business_hours": {
                "local_start": "09:00",
                "local_end": "17:00",
                "days": "Mon-Fri",
            },
            "zones": zones_info,
            "overlap_hours": overlap_hours,
            "none": none,
            "note": (
                "No common weekday 09:00-17:00 local window exists within this UTC "
                "date for these zones."
                if none
                else "overlap_hours are UTC intervals; local_times are each zone's "
                "local clock at start_utc (HH:MM)."
            ),
            "attribution": TZ_ATTRIBUTION,
        }


def _merge_windows(
    windows: list[tuple[datetime, datetime]]
) -> list[tuple[datetime, datetime]]:
    if not windows:
        return []
    ordered = sorted(windows)
    merged = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _intersect_windows(
    left: list[tuple[datetime, datetime]], right: list[tuple[datetime, datetime]]
) -> list[tuple[datetime, datetime]]:
    out: list[tuple[datetime, datetime]] = []
    for start_a, end_a in left:
        for start_b, end_b in right:
            start = max(start_a, start_b)
            end = min(end_a, end_b)
            if start < end:
                out.append((start, end))
    return _merge_windows(out)
