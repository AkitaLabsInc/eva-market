"""Core service for the nasa-sky plugin.

NASA Open APIs over fixed HTTPS endpoints: Astronomy Picture of the Day (APOD),
Near Earth Object Web Service (NeoWs) and Mars Rover Photos. Uses the standard
library only, with a per-request timeout and a response size cap. The API key
comes from the plugin setting ``api_key`` (default ``DEMO_KEY``), the
``NASA_API_KEY`` environment variable when the setting is left at DEMO_KEY, or
the profile's declared secrets; it is never logged or returned.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from typing import Any, Mapping

from hermes_sdk import Services

DEFAULT_API_KEY = "DEMO_KEY"
DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 8 * 1024 * 1024
USER_AGENT = "EvaNasaSky/0.1 (+https://github.com/AkitaLabsInc/eva-market)"

NASA_BASE_URL = "https://api.nasa.gov"
APOD_URL = f"{NASA_BASE_URL}/planetary/apod"
NEOWS_URL = f"{NASA_BASE_URL}/neo/rest/v1/feed"
MARS_URL = f"{NASA_BASE_URL}/mars-photos/api/v1/rovers"

ROVERS = ("curiosity", "opportunity", "spirit", "perseverance")
DEFAULT_ROVER = "curiosity"
MAX_SOL = 100000
DEFAULT_MARS_LIMIT = 10
MIN_MARS_LIMIT = 1
MAX_MARS_LIMIT = 25

APOD_MIN_DATE = date(1995, 6, 16)
NEOWS_MAX_RANGE_DAYS = 7
MAX_NEO_OBJECTS = 50
MAX_TEXT_CHARS = 4000

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class NasaError(RuntimeError):
    """One NASA Open API request that could not be answered."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# ── settings and secrets ───────────────────────────────────────────────────────


def _setting(services: Services, key: str, default: Any = None) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _setting_str(services: Services, key: str, default: str = "") -> str:
    value = _setting(services, key, default)
    return str(value).strip() if value is not None else str(default).strip()


def _setting_int(services: Services, key: str, default: int, low: int, high: int) -> int:
    raw = _setting(services, key, default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = int(default)
    return max(low, min(high, value))


def resolve_api_key(services: Services) -> tuple[str, str]:
    """Return ``(key, source)``. An explicit non-demo setting wins; otherwise env/secrets."""
    setting = _setting_str(services, "api_key", DEFAULT_API_KEY) or DEFAULT_API_KEY
    if setting != DEFAULT_API_KEY:
        return setting, "settings.api_key"
    env_value = os.environ.get("NASA_API_KEY", "").strip()
    if env_value:
        return env_value, "env:NASA_API_KEY"
    secrets = getattr(services, "secrets", None)
    if secrets is not None:
        try:
            value = str(secrets.get("NASA_API_KEY") or "").strip()
        except Exception:
            value = ""
        if value:
            return value, "secrets:NASA_API_KEY"
    return DEFAULT_API_KEY, "default:DEMO_KEY"


# ── helpers ────────────────────────────────────────────────────────────────────


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _redact(text: str, secrets: tuple[str, ...]) -> str:
    out = str(text)
    for secret in secrets:
        if secret and secret != DEFAULT_API_KEY and secret in out:
            out = out.replace(secret, "[REDACTED]")
    return out


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _safe_url(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text or len(text) > 600:
        return None
    if not text.lower().startswith(("http://", "https://")):
        return None
    return text


def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


def _error_message(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    try:
        data = json.loads(text)
    except Exception:
        return _clip(text, 300)
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("code")
            if msg:
                return _clip(msg, 300)
        if isinstance(err, str) and err.strip():
            return _clip(err, 300)
        for key in ("msg", "message", "detail", "reason"):
            if data.get(key):
                return _clip(str(data.get(key)), 300)
    return _clip(text, 300)


# ── HTTP ───────────────────────────────────────────────────────────────────────


def fetch_json(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    redact: tuple[str, ...] = (),
) -> Any:
    """Send one HTTPS request and return parsed JSON, or raise :class:`NasaError`."""
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise NasaError("Refusing a request that is not HTTPS", reason="invalid_url")
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
    request = urllib.request.Request(
        url, data=body, headers=request_headers, method=method.upper()
    )
    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        try:
            error_raw = exc.read(4096)
        except Exception:
            error_raw = b""
        status = int(exc.code)
        detail = _error_message(error_raw) or str(
            getattr(exc, "reason", "") or "request failed"
        )
        detail = _redact(detail, redact)
        reason = (
            "rate_limited"
            if status == 429
            else ("auth" if status in (401, 403) else "http_error")
        )
        raise NasaError(
            f"NASA request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = _redact(
            str(getattr(exc, "reason", exc) or type(exc).__name__), redact
        )
        raise NasaError(
            f"NASA request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise NasaError(
            "NASA response exceeded the size cap", reason="response_too_large"
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NasaError(
            "NASA returned invalid JSON", reason="invalid_response"
        ) from exc


# ── validation ─────────────────────────────────────────────────────────────────


def _parse_date(value: str, field: str) -> date:
    text = str(value or "").strip()
    if not _DATE_RE.match(text):
        raise NasaError(f"{field} must be YYYY-MM-DD.", reason="invalid_date")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise NasaError(f"{field} is not a valid calendar date.", reason="invalid_date") from exc


def _validate_sol(sol: Any) -> int | None:
    if sol is None:
        return None
    if isinstance(sol, bool):
        raise NasaError("sol must be an integer.", reason="invalid_sol")
    if isinstance(sol, float):
        if not sol.is_integer():
            raise NasaError("sol must be an integer.", reason="invalid_sol")
        value = int(sol)
    else:
        try:
            value = int(sol)
        except (TypeError, ValueError) as exc:
            raise NasaError("sol must be an integer.", reason="invalid_sol") from exc
    if value < 0 or value > MAX_SOL:
        raise NasaError(
            f"sol must be between 0 and {MAX_SOL}.", reason="invalid_sol"
        )
    return value


def _validate_mars_limit(limit: Any) -> int:
    if isinstance(limit, bool):
        raise NasaError(
            f"limit must be between {MIN_MARS_LIMIT} and {MAX_MARS_LIMIT}.",
            reason="invalid_limit",
        )
    try:
        value = int(limit)
    except (TypeError, ValueError) as exc:
        raise NasaError(
            f"limit must be between {MIN_MARS_LIMIT} and {MAX_MARS_LIMIT}.",
            reason="invalid_limit",
        ) from exc
    if value < MIN_MARS_LIMIT or value > MAX_MARS_LIMIT:
        raise NasaError(
            f"limit must be between {MIN_MARS_LIMIT} and {MAX_MARS_LIMIT}.",
            reason="invalid_limit",
        )
    return value


def _validate_rover(rover: Any) -> str:
    value = str(rover or DEFAULT_ROVER).strip().lower()
    if value not in ROVERS:
        raise NasaError(
            f"rover must be one of: {', '.join(ROVERS)}.", reason="invalid_rover"
        )
    return value


def _response_error(data: dict[str, Any]) -> str | None:
    error = data.get("error")
    if isinstance(error, dict):
        return _clip(error.get("message") or error.get("code") or "request failed", 300)
    if isinstance(error, str) and error.strip():
        return _clip(error, 300)
    if data.get("code") is not None and data.get("msg"):
        return _clip(data.get("msg"), 300)
    return None


# ── status ─────────────────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    key, source = resolve_api_key(services)
    demo = key == DEFAULT_API_KEY
    return {
        "ok": True,
        "configured": True,
        "api_key_source": source,
        "demo_key": demo,
        "services": {
            "apod": APOD_URL,
            "neos": NEOWS_URL,
            "mars": MARS_URL + "/{rover}/photos",
        },
        "rovers": list(ROVERS),
        "default_rover": DEFAULT_ROVER,
        "request_timeout_seconds": _setting_int(
            services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS,
            MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS,
        ),
        "notes": (
            "DEMO_KEY is a shared, rate-limited NASA key; set api_key or NASA_API_KEY "
            "for regular use. Data is as published by NASA Open APIs."
        ),
    }


# ── APOD ───────────────────────────────────────────────────────────────────────


def apod(services: Services, day: str | None = None) -> dict[str, Any]:
    """Fetch one Astronomy Picture of the Day entry."""
    parsed_day: date | None = None
    if day is not None:
        text = str(day).strip()
        if text:
            parsed_day = _parse_date(text, "date")
            if parsed_day < APOD_MIN_DATE:
                raise NasaError(
                    f"date must be on or after {APOD_MIN_DATE.isoformat()}.",
                    reason="invalid_date",
                )
            if parsed_day > _utc_today():
                raise NasaError(
                    "date cannot be in the future (UTC).", reason="invalid_date"
                )
    key, _source = resolve_api_key(services)
    params: dict[str, str] = {"api_key": key}
    if parsed_day is not None:
        params["date"] = parsed_day.isoformat()
    url = APOD_URL + "?" + urllib.parse.urlencode(params)
    timeout = _setting_int(
        services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS,
        MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS,
    )
    data = fetch_json("GET", url, timeout=timeout, redact=(key,))
    if not isinstance(data, dict):
        raise NasaError("NASA APOD returned an unexpected response", reason="invalid_response")
    problem = _response_error(data)
    if problem:
        raise NasaError(f"NASA APOD error: {problem}", reason="provider_error")
    raw_explanation = " ".join(str(data.get("explanation") or "").split())
    explanation = _clip(raw_explanation, MAX_TEXT_CHARS)
    return {
        "ok": True,
        "service": "apod",
        "date": _clip(data.get("date") or (parsed_day.isoformat() if parsed_day else ""), 40) or None,
        "title": _clip(data.get("title"), 300),
        "media_type": _clip(data.get("media_type"), 40) or None,
        "url": _safe_url(data.get("url")),
        "hdurl": _safe_url(data.get("hdurl")),
        "thumbnail_url": _safe_url(data.get("thumbnail_url")),
        "copyright": _clip(data.get("copyright"), 300) or None,
        "explanation": explanation,
        "explanation_truncated": len(raw_explanation) > MAX_TEXT_CHARS,
        "service_version": _clip(data.get("service_version"), 40) or None,
        "provider": "NASA APOD",
    }


# ── NeoWs ──────────────────────────────────────────────────────────────────────


def _normalize_neo(obj: dict[str, Any], fallback_date: str) -> dict[str, Any]:
    approach: dict[str, Any] = {}
    approaches = obj.get("close_approach_data")
    if isinstance(approaches, list):
        for item in approaches:
            if isinstance(item, dict):
                approach = item
                break
    estimated = obj.get("estimated_diameter")
    diameter: dict[str, Any] = {}
    if isinstance(estimated, dict) and isinstance(estimated.get("kilometers"), dict):
        diameter = estimated["kilometers"]
    miss = approach.get("miss_distance") if isinstance(approach.get("miss_distance"), dict) else {}
    velocity = (
        approach.get("relative_velocity")
        if isinstance(approach.get("relative_velocity"), dict)
        else {}
    )
    return {
        "id": str(obj.get("id") or ""),
        "name": _clip(obj.get("name"), 200),
        "hazardous": bool(obj.get("is_potentially_hazardous_asteroid")),
        "diameter_min_km": _as_float(diameter.get("estimated_diameter_min")),
        "diameter_max_km": _as_float(diameter.get("estimated_diameter_max")),
        "close_approach_date": _clip(
            approach.get("close_approach_date") or fallback_date, 40
        ) or None,
        "close_approach_epoch": _as_int(approach.get("epoch_date_close_approach")),
        "miss_distance_km": _as_float(miss.get("kilometers")),
        "miss_distance_lunar": _as_float(miss.get("lunar")),
        "relative_velocity_kph": _as_float(velocity.get("kilometers_per_hour")),
        "orbiting_body": _clip(approach.get("orbiting_body"), 60) or None,
        "nasa_url": _safe_url(obj.get("nasa_jpl_url")),
    }


def neos(
    services: Services,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """Fetch near-Earth objects for a date range of at most 7 days."""
    today = _utc_today()
    parsed_start: date | None = None
    parsed_end: date | None = None
    if start_date is not None and str(start_date).strip():
        parsed_start = _parse_date(start_date, "start_date")
    if end_date is not None and str(end_date).strip():
        parsed_end = _parse_date(end_date, "end_date")
    if parsed_start is None and parsed_end is None:
        parsed_start = parsed_end = today
    elif parsed_start is not None and parsed_end is None:
        parsed_end = parsed_start
    elif parsed_end is not None and parsed_start is None:
        parsed_start = parsed_end
    assert parsed_start is not None and parsed_end is not None
    if parsed_start > parsed_end:
        raise NasaError("start_date must be on or before end_date.", reason="invalid_date")
    if (parsed_end - parsed_start).days > NEOWS_MAX_RANGE_DAYS:
        raise NasaError(
            f"Date range must be {NEOWS_MAX_RANGE_DAYS} days or fewer.", reason="invalid_date"
        )
    start_text = parsed_start.isoformat()
    end_text = parsed_end.isoformat()
    key, _source = resolve_api_key(services)
    url = NEOWS_URL + "?" + urllib.parse.urlencode(
        {"start_date": start_text, "end_date": end_text, "api_key": key}
    )
    timeout = _setting_int(
        services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS,
        MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS,
    )
    data = fetch_json("GET", url, timeout=timeout, redact=(key,))
    if not isinstance(data, dict):
        raise NasaError("NASA NeoWs returned an unexpected response", reason="invalid_response")
    problem = _response_error(data)
    if problem:
        raise NasaError(f"NASA NeoWs error: {problem}", reason="provider_error")
    near = data.get("near_earth_objects")
    if not isinstance(near, dict):
        raise NasaError(
            "NASA NeoWs response did not include near_earth_objects",
            reason="invalid_response",
        )
    objects: list[dict[str, Any]] = []
    dates: dict[str, int] = {}
    for day_key in sorted(str(k) for k in near.keys()):
        rows = near.get(day_key)
        if not isinstance(rows, list):
            continue
        dates[day_key[:20]] = len(rows)
        for row in rows:
            if isinstance(row, dict):
                objects.append(_normalize_neo(row, day_key[:40]))

    def _sort_key(item: dict[str, Any]) -> tuple[int, int, str, str]:
        epoch = item.get("close_approach_epoch")
        return (
            0 if epoch is not None else 1,
            epoch if epoch is not None else 0,
            str(item.get("close_approach_date") or ""),
            str(item.get("name") or ""),
        )

    objects.sort(key=_sort_key)
    cap = MAX_NEO_OBJECTS
    returned = objects[:cap]
    element_count = _as_int(data.get("element_count"))
    total = max(element_count if element_count is not None else 0, len(objects))
    return {
        "ok": True,
        "service": "neos",
        "start_date": start_text,
        "end_date": end_text,
        "element_count": total,
        "returned": len(returned),
        "truncated": len(objects) > len(returned),
        "dates": dates,
        "objects": returned,
        "provider": "NASA NeoWs",
    }


# ── Mars rover photos ──────────────────────────────────────────────────────────


def mars(
    services: Services,
    rover: str = DEFAULT_ROVER,
    sol: int | None = None,
    limit: int = DEFAULT_MARS_LIMIT,
) -> dict[str, Any]:
    """Fetch Mars rover photos for one rover and optional sol."""
    rover_id = _validate_rover(rover)
    sol_value = _validate_sol(sol)
    count = _validate_mars_limit(limit)
    key, _source = resolve_api_key(services)
    params: dict[str, str | int] = {}
    if sol_value is not None:
        params["sol"] = sol_value
    params["api_key"] = key
    url = f"{MARS_URL}/{rover_id}/photos?" + urllib.parse.urlencode(params)
    timeout = _setting_int(
        services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS,
        MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS,
    )
    data = fetch_json("GET", url, timeout=timeout, redact=(key,))
    if not isinstance(data, dict):
        raise NasaError("NASA Mars Photos returned an unexpected response", reason="invalid_response")
    problem = _response_error(data)
    if problem:
        raise NasaError(f"NASA Mars Photos error: {problem}", reason="provider_error")
    photos_raw = data.get("photos")
    if not isinstance(photos_raw, list):
        raise NasaError(
            "NASA Mars Photos response did not include photos",
            reason="invalid_response",
        )
    photos: list[dict[str, Any]] = []
    for photo in photos_raw[:count]:
        if not isinstance(photo, dict):
            continue
        camera = photo.get("camera") if isinstance(photo.get("camera"), dict) else {}
        rover_info = photo.get("rover") if isinstance(photo.get("rover"), dict) else {}
        photos.append(
            {
                "id": _as_int(photo.get("id")),
                "sol": _as_int(photo.get("sol")),
                "earth_date": _clip(photo.get("earth_date"), 40) or None,
                "camera": _clip(camera.get("name"), 60) or None,
                "camera_full_name": _clip(camera.get("full_name"), 200) or None,
                "img_src": _safe_url(photo.get("img_src")),
                "rover": _clip(rover_info.get("name") or rover_id, 60),
            }
        )
    return {
        "ok": True,
        "service": "mars",
        "rover": rover_id,
        "sol": sol_value,
        "limit": count,
        "count": len(photos),
        "photos": photos,
        "provider": "NASA Mars Rover Photos",
    }
