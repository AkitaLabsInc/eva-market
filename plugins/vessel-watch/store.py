"""Core service for the vessel-watch plugin.

MarineTraffic AIS Data API over fixed HTTPS endpoints:

- ``GET /api/shipsearch/{api_key}`` — vessel search by ``shipname``, ``mmsi`` or
  ``imo`` (``protocol=jsono``); name searches return up to 100 active vessels with
  exact matches first.
- ``GET /api/exportvessel/{api_key}?v=6&shipid=...&protocol=jsono`` — latest
  position and voyage data for one vessel (the documented AIS API single-vessel
  endpoint; ``mmsi`` or ``imo`` are accepted instead of ``shipid``).
- ``GET /api/exportvessels/{api_key}?v=8&MINLAT=..&MAXLAT=..&MINLON=..&MAXLON=..&
  msgtype=extended&protocol=jsono`` — vessels in a dynamic bounding box (the
  documented legacy endpoint for that query).

The API key comes from the ``marinetraffic_api_key`` plugin setting, the
``MARINETRAFFIC_API_KEY`` environment variable, or the profile's declared secrets;
it is placed in the URL path because MarineTraffic requires it there, and is
never logged, echoed or returned (and is redacted from error text). Only the
standard library is used, with a per-request timeout and response size cap.

Endpoint shapes follow the MarineTraffic AIS Data API Reference
(https://servicedocs.marinetraffic.com/, OpenAPI 3.0.2) checked 2027-01-02.
MarineTraffic is a paid commercial API; live authenticated calls require a key
and plan. Tests are fixture-based.
"""

from __future__ import annotations

import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Mapping

from hermes_sdk import Services

BASE_URL = "https://services.marinetraffic.com/api"
ALLOWED_HOST = "services.marinetraffic.com"
DOCS_URL = "https://servicedocs.marinetraffic.com/"
SPEC_CHECKED = "2027-01-02"
PROVIDER = "MarineTraffic"

DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 60

DEFAULT_MAX_LIMIT = 25
MIN_MAX_LIMIT = 1
MAX_MAX_LIMIT = 50
DEFAULT_LOOKUP_LIMIT = 5
DEFAULT_NEARBY_LIMIT = 25

MIN_TIMESPAN_MINUTES = 1
MAX_TIMESPAN_MINUTES = 2880

DEFAULT_NEARBY_RADIUS_KM = 25.0
MIN_RADIUS_KM = 1.0
MAX_RADIUS_KM = 250.0

MAX_NAME_MATCHES = 100
PROVIDER_MAX_REQUESTS_PER_MINUTE = 100
MAX_BODY_BYTES = 8 * 1024 * 1024
USER_AGENT = "EvaVesselWatch/0.1 (+https://github.com/AkitaLabsInc/eva-market)"

# Documented service versions (OpenAPI spec, checked 2027-01-02).
SHIPSEARCH_VERSION = None  # /shipsearch has no documented version parameter
EXPORTVESSEL_VERSION = 6  # AIS API "Single Vessel Positions" (latest documented)
AREA_EXPORT_VERSION = 8  # legacy "Vessel Positions in a Dynamic Bounding Box"

SHIPSEARCH_PATH = "/shipsearch/{api_key}"
EXPORTVESSEL_PATH = "/exportvessel/{api_key}"
EXPORTVESSELS_PATH = "/exportvessels/{api_key}"

EARTH_RADIUS_KM = 6371.0088

_MMSI_RE = re.compile(r"^\d{9}$")
_IMO_RE = re.compile(r"^\d{7}$")
_LABELLED_RE = re.compile(r"^(imo|mmsi)\s*[:#]?\s*(\d+)$", re.IGNORECASE)
_XML_ERROR_RE = re.compile(r"<ERROR\b[^>]*>", re.IGNORECASE)
_XML_CODE_RE = re.compile(r"""CODE\s*=\s*["']([^"']*)["']""", re.IGNORECASE)
_XML_DESC_RE = re.compile(r"""DESCRIPTION\s*=\s*["']([^"']*)["']""", re.IGNORECASE)

DISCLOSURE = (
    "AIS data as published by MarineTraffic (Kpler). Coverage is not universal: "
    "terrestrial and satellite receiver gaps, stale or missing positions and "
    "misreported identifiers are normal, and an empty result does not prove a "
    "vessel is absent. Not for navigation, search-and-rescue, safety or operational use."
)


class VesselError(RuntimeError):
    """One MarineTraffic operation that could not be answered."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        status: int | None = None,
        code: str | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status
        self.code = code
        self.retry_after = retry_after


# ── settings, secrets and limits ──────────────────────────────────────────────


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


def resolve_api_key(services: Services) -> tuple[str | None, str | None]:
    """Return ``(key, source)``. The setting wins, then env, then profile secrets."""
    setting = _setting_str(services, "marinetraffic_api_key", "")
    if setting:
        return setting, "settings.marinetraffic_api_key"
    env_value = os.environ.get("MARINETRAFFIC_API_KEY", "").strip()
    if env_value:
        return env_value, "env:MARINETRAFFIC_API_KEY"
    secrets = getattr(services, "secrets", None)
    if secrets is not None:
        try:
            value = str(secrets.get("MARINETRAFFIC_API_KEY") or "").strip()
        except Exception:
            value = ""
        if value:
            return value, "secrets:MARINETRAFFIC_API_KEY"
    return None, None


def _require_api_key(services: Services) -> tuple[str, str | None]:
    key, source = resolve_api_key(services)
    if not key:
        raise VesselError(
            "MarineTraffic API key is not configured. Set the marinetraffic_api_key "
            "plugin setting or the MARINETRAFFIC_API_KEY environment variable.",
            reason="missing_api_key",
        )
    return key, source


def _timeout(services: Services) -> int:
    return _setting_int(
        services,
        "request_timeout_seconds",
        DEFAULT_TIMEOUT_SECONDS,
        MIN_TIMEOUT_SECONDS,
        MAX_TIMEOUT_SECONDS,
    )


def _max_limit(services: Services) -> int:
    return _setting_int(
        services, "max_limit", DEFAULT_MAX_LIMIT, MIN_MAX_LIMIT, MAX_MAX_LIMIT
    )


def _effective_limit(services: Services, limit: Any, default: int) -> int:
    if limit is None:
        value = int(default)
    elif isinstance(limit, bool) or not isinstance(limit, int):
        raise VesselError("limit must be an integer.", reason="invalid_arguments")
    else:
        value = limit
    if value < 1 or value > MAX_MAX_LIMIT:
        raise VesselError(
            f"limit must be between 1 and {MAX_MAX_LIMIT}.", reason="invalid_arguments"
        )
    return min(value, _max_limit(services))


def _timespan_value(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise VesselError("timespan_minutes must be an integer.", reason="invalid_arguments")
    if value < MIN_TIMESPAN_MINUTES or value > MAX_TIMESPAN_MINUTES:
        raise VesselError(
            f"timespan_minutes must be between {MIN_TIMESPAN_MINUTES} and "
            f"{MAX_TIMESPAN_MINUTES}.",
            reason="invalid_arguments",
        )
    return value


# ── small helpers ─────────────────────────────────────────────────────────────


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _redact(text: str, secrets: tuple[str, ...]) -> str:
    out = str(text)
    for secret in secrets:
        if secret and secret in out:
            out = out.replace(secret, "[REDACTED]")
    return out


def _as_float(value: Any) -> float | None:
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
    return number


def _field(row: Mapping[str, Any], name: str) -> Any:
    key = name.upper()
    if key in row:
        return row[key]
    for candidate, value in row.items():
        if str(candidate).upper() == key:
            return value
    return None


def _field_text(row: Mapping[str, Any], name: str, limit: int) -> str | None:
    text = _clip(_field(row, name), limit)
    return text or None


def _safe_url(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text or len(text) > 600:
        return None
    if not text.lower().startswith(("http://", "https://")):
        return None
    return text


def _upper_row(row: Mapping[str, Any]) -> dict[str, Any]:
    return {str(key).strip().upper(): value for key, value in row.items()}


def _format_provider_error(code: str | None, detail: str | None) -> str:
    code_text = (code or "").strip()
    detail_text = " ".join(str(detail or "").split())
    if detail_text and code_text:
        return f"{detail_text} (code {code_text})"
    if detail_text:
        return detail_text
    if code_text:
        return f"provider error code {code_text}"
    return "provider error"


def _provider_error(data: Any) -> tuple[str, str] | None:
    """Return ``(detail, code)`` from a MarineTraffic error payload, if any."""
    if not isinstance(data, dict):
        return None
    errors = data.get("errors")
    if isinstance(errors, list) and errors:
        first = errors[0]
        if isinstance(first, dict):
            return (
                str(first.get("detail") or "").strip(),
                str(first.get("code") or "").strip(),
            )
        return (str(first), "")
    if isinstance(errors, dict):
        return (
            str(errors.get("detail") or errors.get("message") or "").strip(),
            str(errors.get("code") or "").strip(),
        )
    error = data.get("error")
    if isinstance(error, dict):
        return (
            str(error.get("detail") or error.get("message") or "").strip(),
            str(error.get("code") or "").strip(),
        )
    if isinstance(error, str) and error.strip():
        return (error.strip(), "")
    return None


def _error_body(raw: bytes) -> tuple[str, str | None]:
    """Extract a readable ``(detail, code)`` from a JSON or XML error body."""
    if not raw:
        return "", None
    text = raw[:4096].decode("utf-8", "replace").strip()
    if not text:
        return "", None
    try:
        data = json.loads(text)
    except Exception:
        data = None
    if data is not None:
        problem = _provider_error(data)
        if problem:
            detail, code = problem
            return detail or code, code or None
        if isinstance(data, dict):
            for key in ("message", "detail", "reason"):
                if data.get(key):
                    return _clip(data.get(key), 300), None
        return _clip(text, 300), None
    tag = _XML_ERROR_RE.search(text)
    if tag:
        code_match = _XML_CODE_RE.search(tag.group(0))
        desc_match = _XML_DESC_RE.search(tag.group(0))
        code = code_match.group(1).strip() if code_match else ""
        desc = desc_match.group(1).strip() if desc_match else ""
        if desc or code:
            return desc or code, code or None
    return _clip(text, 300), None


# ── HTTP ──────────────────────────────────────────────────────────────────────


def fetch_json(
    url: str,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    redact: tuple[str, ...] = (),
) -> Any:
    """Send one HTTPS GET to the MarineTraffic API and return parsed JSON."""
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != ALLOWED_HOST
        or parsed.username
        or parsed.password
    ):
        raise VesselError(
            "Refusing a request that is not HTTPS to the MarineTraffic API host.",
            reason="invalid_url",
        )
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        method="GET",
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
        detail, code = _error_body(error_raw)
        if not detail:
            detail = str(getattr(exc, "reason", "") or "request failed")
        detail = _redact(_clip(detail, 300), redact)
        code = _redact(code or "", redact) or None
        reason = (
            "auth"
            if status == 401
            else (
                "forbidden"
                if status == 403
                else ("rate_limited" if status == 429 else "http_error")
            )
        )
        retry_after: int | None = None
        headers = getattr(exc, "headers", None)
        if headers is not None:
            try:
                raw_retry = headers.get("Retry-After")
                if raw_retry is not None and str(raw_retry).strip().isdigit():
                    retry_after = int(str(raw_retry).strip())
            except Exception:
                retry_after = None
        suffix = f" (code {code})" if code else ""
        raise VesselError(
            f"MarineTraffic request failed (HTTP {status}): {detail}{suffix}",
            reason=reason,
            status=status,
            code=code,
            retry_after=retry_after,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = _redact(
            str(getattr(exc, "reason", exc) or type(exc).__name__), redact
        )
        raise VesselError(
            f"MarineTraffic request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise VesselError(
            "MarineTraffic response exceeded the size cap.", reason="response_too_large"
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VesselError(
            "MarineTraffic returned invalid JSON.", reason="invalid_response"
        ) from exc


def _api_url(path_template: str, key: str, params: Mapping[str, Any]) -> str:
    quoted_key = urllib.parse.quote(key, safe="")
    query = urllib.parse.urlencode({str(k): str(v) for k, v in params.items()})
    return f"{BASE_URL}{path_template.format(api_key=quoted_key)}?{query}"


def _rows_from_payload(
    data: Any, *, context: str, redact: tuple[str, ...] = ()
) -> list[dict[str, Any]]:
    problem = _provider_error(data)
    if problem:
        detail, code = problem
        message = _redact(_format_provider_error(code, detail), redact)
        safe_code = _redact(code or "", redact) or None
        raise VesselError(
            f"MarineTraffic {context} error: {message}",
            reason="provider_error",
            code=safe_code,
        )
    if isinstance(data, list):
        rows: Any = data
    elif isinstance(data, dict):
        rows = data.get("DATA")
        if rows is None:
            rows = data.get("data")
        if rows is None and any(
            str(key).upper() in ("MMSI", "SHIPNAME", "SHIP_ID") for key in data
        ):
            rows = [data]
        if rows is None:
            raise VesselError(
                f"MarineTraffic {context} returned an unexpected response.",
                reason="invalid_response",
            )
    else:
        raise VesselError(
            f"MarineTraffic {context} returned an unexpected response.",
            reason="invalid_response",
        )
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        raise VesselError(
            f"MarineTraffic {context} returned an unexpected response.",
            reason="invalid_response",
        )
    return [_upper_row(row) for row in rows if isinstance(row, dict)]


# ── query parsing ─────────────────────────────────────────────────────────────


def parse_lookup_query(query: Any, kind: Any = "auto") -> tuple[str, str, str]:
    """Validate a lookup query and return ``(kind, value, raw_query)``.

    ``kind`` is ``auto``, ``name``, ``mmsi`` or ``imo``. In auto mode a 7-digit
    number is an IMO, a 9-digit number is an MMSI, and ``IMO 1234567`` /
    ``MMSI 123456789`` labels are honoured; anything else is a vessel name (at
    least 3 characters, matching MarineTraffic's documented minimum).
    """
    text = " ".join(str(query or "").split())
    if not text:
        raise VesselError(
            "query must be a vessel name, 7-digit IMO or 9-digit MMSI.",
            reason="invalid_arguments",
        )
    if len(text) > 80:
        raise VesselError("query must be 80 characters or fewer.", reason="invalid_arguments")
    kind_text = str(kind or "auto").strip().lower()
    if kind_text not in ("auto", "name", "mmsi", "imo"):
        raise VesselError(
            "kind must be one of: auto, name, mmsi, imo.", reason="invalid_arguments"
        )
    label = _LABELLED_RE.match(text)
    labelled_kind = label.group(1).lower() if label else None
    labelled_value = label.group(2) if label else text

    if kind_text == "auto":
        if labelled_kind:
            resolved_kind, value = labelled_kind, labelled_value
        elif text.isdigit():
            if len(text) == 7:
                resolved_kind, value = "imo", text
            elif len(text) == 9:
                resolved_kind, value = "mmsi", text
            else:
                raise VesselError(
                    "Numeric query must be a 7-digit IMO or 9-digit MMSI; pass kind "
                    "explicitly or search by vessel name.",
                    reason="invalid_arguments",
                )
        else:
            resolved_kind, value = "name", text
    elif kind_text == "name":
        if labelled_kind:
            raise VesselError(
                "kind=name conflicts with an IMO/MMSI-labelled query.",
                reason="invalid_arguments",
            )
        resolved_kind, value = "name", text
    else:
        if labelled_kind and labelled_kind != kind_text:
            raise VesselError(
                f"query looks like an {labelled_kind.upper()} but kind={kind_text}.",
                reason="invalid_arguments",
            )
        resolved_kind = kind_text
        value = labelled_value if labelled_kind == kind_text else text

    if resolved_kind == "imo":
        if not _IMO_RE.match(value):
            raise VesselError("IMO must be exactly 7 digits.", reason="invalid_arguments")
    elif resolved_kind == "mmsi":
        if not _MMSI_RE.match(value):
            raise VesselError("MMSI must be exactly 9 digits.", reason="invalid_arguments")
    else:
        if len(value) < 3:
            raise VesselError(
                "vessel name query must be at least 3 characters.",
                reason="invalid_arguments",
            )
    return resolved_kind, value, text


# ── requests ──────────────────────────────────────────────────────────────────


def _search_vessels(
    key: str, kind: str, value: str, timeout: float, redact: tuple[str, ...]
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"protocol": "jsono"}
    if kind == "name":
        params["shipname"] = value
    elif kind == "mmsi":
        params["mmsi"] = value
    else:
        params["imo"] = value
    url = _api_url(SHIPSEARCH_PATH, key, params)
    data = fetch_json(url, timeout=timeout, redact=redact)
    return _rows_from_payload(data, context="shipsearch", redact=redact)


def _position_identity(row: Mapping[str, Any]) -> tuple[str, str] | None:
    ship_id = _field_text(row, "SHIP_ID", 20)
    if ship_id and ship_id != "0":
        return "shipid", ship_id
    mmsi = _field_text(row, "MMSI", 20)
    if mmsi and mmsi != "0":
        return "mmsi", mmsi
    imo = _field_text(row, "IMO", 20)
    if imo and imo != "0":
        return "imo", imo
    return None


def _single_position(
    key: str,
    row: Mapping[str, Any],
    timeout: float,
    timespan_minutes: int | None,
    redact: tuple[str, ...],
) -> dict[str, Any] | None:
    ident = _position_identity(row)
    if ident is None:
        return None
    params: dict[str, Any] = {
        "v": EXPORTVESSEL_VERSION,
        "protocol": "jsono",
    }
    if timespan_minutes is not None:
        params["timespan"] = timespan_minutes
    params[ident[0]] = ident[1]
    url = _api_url(EXPORTVESSEL_PATH, key, params)
    data = fetch_json(url, timeout=timeout, redact=redact)
    rows = _rows_from_payload(data, context="exportvessel", redact=redact)
    return rows[0] if rows else None


def _normalize_vessel(row: Mapping[str, Any]) -> dict[str, Any]:
    imo = _field_text(row, "IMO", 20)
    if imo == "0":
        imo = None
    lat = _as_float(_field(row, "LAT"))
    lon = _as_float(_field(row, "LON"))
    if lat is not None and not (-90.0 <= lat <= 90.0):
        lat = None
    if lon is not None and not (-180.0 <= lon <= 180.0):
        lon = None
    raw_speed = _as_float(_field(row, "SPEED"))
    speed = (
        round(raw_speed / 10.0, 1)
        if raw_speed is not None and raw_speed >= 0
        else None
    )
    raw_course = _as_float(_field(row, "COURSE"))
    course = raw_course if raw_course is not None and 0.0 <= raw_course <= 360.0 else None
    raw_heading = _as_float(_field(row, "HEADING"))
    heading = (
        raw_heading if raw_heading is not None and 0.0 <= raw_heading <= 359.0 else None
    )
    return {
        "mmsi": _field_text(row, "MMSI", 20),
        "imo": imo,
        "name": _field_text(row, "SHIPNAME", 120) or _field_text(row, "NAME", 120),
        "flag": _field_text(row, "FLAG", 8),
        "country": _field_text(row, "COUNTRY", 60)
        or _field_text(row, "SHIP_COUNTRY", 60),
        "type": _field_text(row, "TYPE_NAME", 80)
        or _field_text(row, "VESSEL_TYPE", 80)
        or _field_text(row, "AIS_TYPE_SUMMARY", 80),
        "ship_id": _field_text(row, "SHIP_ID", 20),
        "callsign": _field_text(row, "CALLSIGN", 20),
        "lat": lat,
        "lon": lon,
        "speed": speed,
        "course": course,
        "heading": heading,
        "destination": _field_text(row, "DESTINATION", 120),
        "eta": _field_text(row, "ETA", 40),
        "nav_status": _field_text(row, "STATUS", 8),
        "last_seen": _field_text(row, "TIMESTAMP", 40),
        "position_source": _field_text(row, "DSRC", 8),
        "marinetraffic_url": _safe_url(_field(row, "MT_URL")),
    }


def _merge_rows(
    search_row: Mapping[str, Any], position_row: Mapping[str, Any] | None
) -> dict[str, Any]:
    merged = dict(search_row)
    for key, value in (position_row or {}).items():
        if merged.get(key) in (None, "") and value not in (None, ""):
            merged[key] = value
    return merged


# ── public operations ─────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    """Report configuration, endpoints, limits and honest caveats (never the key)."""
    key, source = resolve_api_key(services)
    configured = bool(key)
    timeout = _timeout(services)
    max_limit = _max_limit(services)
    notes = [
        "MarineTraffic AIS API (Kpler) is a paid commercial service: a valid "
        "40-character hex API key under a plan is required. Plan call frequency is "
        "contract-specific; every key is also capped at 100 total requests/minute "
        "by MarineTraffic.",
        "Name lookups cost one shipsearch request plus one exportvessel position "
        "request per returned vessel (use include_position=false or --no-position "
        "to skip positions).",
        "Area searches use the documented legacy exportvessels v=8 dynamic "
        "bounding-box endpoint; the spec marks it legacy and points to a newer "
        "Kpler endpoint that requires Customer Success Manager access.",
        "Endpoints and response fields were checked against the published "
        "MarineTraffic AIS Data API Reference (OpenAPI 3.0.2) on "
        f"{SPEC_CHECKED}; an invalid-key probe returned HTTP 401. Offline tests use "
        "fixtures, so a live authenticated response was not observed without a key.",
        "AIS coverage is not universal (terrestrial/satellite gaps, stale or "
        "missing positions, misreported identifiers); an empty result does not "
        "prove a vessel is absent. Not for navigation, search-and-rescue, safety "
        "or operational use.",
    ]
    if not configured:
        notes.insert(
            0,
            "No MarineTraffic API key is configured. Set the marinetraffic_api_key "
            "plugin setting or the MARINETRAFFIC_API_KEY environment variable; "
            "vessel_lookup and vessel_nearby return an error until a key is set.",
        )
    return {
        "ok": True,
        "configured": configured,
        "api_key_source": source,
        "provider": PROVIDER,
        "paid_api": True,
        "endpoints": {
            "base_url": BASE_URL,
            "shipsearch": f"{BASE_URL}/shipsearch/{{api_key}}"
            "?shipname=…|mmsi=…|imo=…&protocol=jsono",
            "single_vessel": f"{BASE_URL}/exportvessel/{{api_key}}"
            f"?v={EXPORTVESSEL_VERSION}&shipid=…|mmsi=…|imo=…&protocol=jsono",
            "area_bbox": f"{BASE_URL}/exportvessels/{{api_key}}"
            f"?v={AREA_EXPORT_VERSION}&MINLAT=…&MAXLAT=…&MINLON=…&MAXLON=…"
            "&msgtype=extended&protocol=jsono",
        },
        "limits": {
            "max_limit": max_limit,
            "hard_max_limit": MAX_MAX_LIMIT,
            "default_lookup_limit": min(DEFAULT_LOOKUP_LIMIT, max_limit),
            "default_nearby_limit": min(DEFAULT_NEARBY_LIMIT, max_limit),
            "max_timespan_minutes": MAX_TIMESPAN_MINUTES,
            "max_radius_km": MAX_RADIUS_KM,
            "name_search_max_matches": MAX_NAME_MATCHES,
            "provider_max_requests_per_minute": PROVIDER_MAX_REQUESTS_PER_MINUTE,
        },
        "request_timeout_seconds": timeout,
        "docs_url": DOCS_URL,
        "verified_against": "MarineTraffic AIS Data API Reference "
        f"(OpenAPI 3.0.2, {DOCS_URL}); checked {SPEC_CHECKED}",
        "notes": notes,
    }


def lookup(
    services: Services,
    query: Any = "",
    kind: Any = "auto",
    limit: Any = DEFAULT_LOOKUP_LIMIT,
    timespan_minutes: Any = None,
    include_position: bool = True,
) -> dict[str, Any]:
    """Search vessels by name/IMO/MMSI and attach the latest position per match."""
    key, _source = _require_api_key(services)
    timeout = _timeout(services)
    resolved_kind, value, _raw = parse_lookup_query(query, kind)
    effective_limit = _effective_limit(services, limit, DEFAULT_LOOKUP_LIMIT)
    timespan = _timespan_value(timespan_minutes)
    if not isinstance(include_position, bool):
        raise VesselError("include_position must be a boolean.", reason="invalid_arguments")
    redact = (key,)
    notes: list[str] = []

    rows = _search_vessels(key, resolved_kind, value, timeout, redact)
    matched = len(rows)
    if matched == 0:
        return {
            "ok": True,
            "found": False,
            "query": {"kind": resolved_kind, "value": value},
            "count": 0,
            "matched": 0,
            "truncated": False,
            "limit": effective_limit,
            "include_position": include_position,
            "vessels": [],
            "notes": notes,
            "provider": PROVIDER,
            "disclosure": DISCLOSURE,
        }

    selected = rows[:effective_limit]
    truncated = matched > len(selected)
    if truncated:
        notes.append(
            f"{matched - len(selected)} more search match(es) not shown; raise limit "
            f"(capped at {MAX_MAX_LIMIT}, plugin max_limit {_max_limit(services)})."
        )
    if resolved_kind == "name" and matched >= MAX_NAME_MATCHES:
        notes.append(
            f"MarineTraffic returned the first {MAX_NAME_MATCHES} name matches "
            "(active vessels only, exact matches first)."
        )

    vessels: list[dict[str, Any]] = []
    for row in selected:
        position_row: dict[str, Any] | None = None
        if include_position:
            label = _field_text(row, "MMSI", 20) or _field_text(row, "SHIPNAME", 60) or "vessel"
            if _position_identity(row) is None:
                notes.append(
                    f"no ship id, MMSI or IMO published for {label}; position skipped."
                )
            else:
                try:
                    position_row = _single_position(
                        key, row, timeout, timespan, redact
                    )
                except VesselError as exc:
                    if exc.reason in ("auth", "rate_limited", "network_error"):
                        raise
                    notes.append(f"position unavailable for {label}: {exc}")
                else:
                    if position_row is None:
                        notes.append(
                            f"no recent position returned for {label} "
                            "(try a larger timespan_minutes)."
                        )
        vessels.append(_normalize_vessel(_merge_rows(row, position_row)))

    if include_position and vessels and all(v["lat"] is None for v in vessels):
        notes.append(
            "No matched vessel had a recent position; try a larger timespan_minutes."
        )

    return {
        "ok": True,
        "found": bool(vessels),
        "query": {"kind": resolved_kind, "value": value},
        "count": len(vessels),
        "matched": matched,
        "truncated": truncated,
        "limit": effective_limit,
        "include_position": include_position,
        "vessels": vessels,
        "notes": notes,
        "provider": PROVIDER,
        "disclosure": DISCLOSURE,
    }


def _finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or value is None:
        raise VesselError(f"{name} must be a number.", reason="invalid_arguments")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise VesselError(f"{name} must be a number.", reason="invalid_arguments") from exc
    if not math.isfinite(number):
        raise VesselError(f"{name} must be a finite number.", reason="invalid_arguments")
    return number


def _resolve_area(
    *,
    lat: Any,
    lon: Any,
    radius_km: Any,
    lamin: Any,
    lomin: Any,
    lamax: Any,
    lomax: Any,
) -> tuple[dict[str, Any], tuple[float, float]]:
    bbox_given = [value is not None for value in (lamin, lomin, lamax, lomax)]
    center_given = [value is not None for value in (lat, lon)]
    if any(bbox_given) and not all(bbox_given):
        raise VesselError(
            "lamin, lomin, lamax and lomax must all be provided for a bounding-box query.",
            reason="invalid_arguments",
        )
    if any(center_given) and not all(center_given):
        raise VesselError(
            "lat and lon must both be provided for a radius query.",
            reason="invalid_arguments",
        )
    if all(bbox_given) and all(center_given):
        raise VesselError(
            "Provide either lamin/lomin/lamax/lomax or lat/lon, not both.",
            reason="invalid_arguments",
        )
    if radius_km is not None and not all(center_given):
        raise VesselError(
            "radius_km requires lat and lon.", reason="invalid_arguments"
        )

    if all(bbox_given):
        la1 = _finite_number(lamin, "lamin")
        lo1 = _finite_number(lomin, "lomin")
        la2 = _finite_number(lamax, "lamax")
        lo2 = _finite_number(lomax, "lomax")
        if not (-90.0 <= la1 < la2 <= 90.0):
            raise VesselError(
                "Bounding box latitudes must satisfy -90 <= lamin < lamax <= 90.",
                reason="invalid_arguments",
            )
        if not (-180.0 <= lo1 < lo2 <= 180.0):
            raise VesselError(
                "Bounding box longitudes must satisfy -180 <= lomin < lomax <= 180 "
                "(antimeridian crossing is not supported).",
                reason="invalid_arguments",
            )
        return (
            {
                "mode": "bbox",
                "lamin": la1,
                "lomin": lo1,
                "lamax": la2,
                "lomax": lo2,
            },
            ((la1 + la2) / 2.0, (lo1 + lo2) / 2.0),
        )

    if all(center_given):
        la = _finite_number(lat, "lat")
        lo = _finite_number(lon, "lon")
        if not (-90.0 <= la <= 90.0):
            raise VesselError("lat must be between -90 and 90.", reason="invalid_arguments")
        if not (-180.0 <= lo <= 180.0):
            raise VesselError("lon must be between -180 and 180.", reason="invalid_arguments")
        radius = (
            DEFAULT_NEARBY_RADIUS_KM
            if radius_km is None
            else _finite_number(radius_km, "radius_km")
        )
        if not (MIN_RADIUS_KM <= radius <= MAX_RADIUS_KM):
            raise VesselError(
                f"radius_km must be between {MIN_RADIUS_KM:g} and {MAX_RADIUS_KM:g}.",
                reason="invalid_arguments",
            )
        if abs(la) >= 89.999:
            raise VesselError(
                "radius search at a pole is not supported; pass a bounding box.",
                reason="invalid_arguments",
            )
        dlat = radius / 111.32
        dlon = radius / (111.32 * max(math.cos(math.radians(la)), 1e-6))
        la1 = max(-90.0, la - dlat)
        la2 = min(90.0, la + dlat)
        lo1 = lo - dlon
        lo2 = lo + dlon
        if lo1 < -180.0 or lo2 > 180.0:
            raise VesselError(
                "The radius bounding box crosses the antimeridian; use a smaller "
                "radius_km or pass an explicit bounding box.",
                reason="invalid_arguments",
            )
        return (
            {
                "mode": "radius",
                "lat": la,
                "lon": lo,
                "radius_km": radius,
                "lamin": la1,
                "lomin": lo1,
                "lamax": la2,
                "lomax": lo2,
            },
            (la, lo),
        )

    raise VesselError(
        "Provide lat and lon (with optional radius_km) or lamin/lomin/lamax/lomax.",
        reason="invalid_arguments",
    )


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def nearby(
    services: Services,
    *,
    lamin: Any = None,
    lomin: Any = None,
    lamax: Any = None,
    lomax: Any = None,
    lat: Any = None,
    lon: Any = None,
    radius_km: Any = None,
    limit: Any = DEFAULT_NEARBY_LIMIT,
    timespan_minutes: Any = None,
) -> dict[str, Any]:
    """Fetch vessels in a bounding box (or radius converted to a bounding box)."""
    key, _source = _require_api_key(services)
    timeout = _timeout(services)
    effective_limit = _effective_limit(services, limit, DEFAULT_NEARBY_LIMIT)
    timespan = _timespan_value(timespan_minutes)
    area, center = _resolve_area(
        lat=lat,
        lon=lon,
        radius_km=radius_km,
        lamin=lamin,
        lomin=lomin,
        lamax=lamax,
        lomax=lomax,
    )
    notes: list[str] = []
    if area["mode"] == "radius":
        notes.append(
            "Radius search is a bounding box around the point, not a circle; "
            "distance_km is measured from the centre."
        )
    else:
        notes.append("distance_km is measured from the bounding-box centre.")
    params: dict[str, Any] = {
        "v": AREA_EXPORT_VERSION,
        "protocol": "jsono",
        "msgtype": "extended",
        "MINLAT": f"{area['lamin']:.6f}",
        "MAXLAT": f"{area['lamax']:.6f}",
        "MINLON": f"{area['lomin']:.6f}",
        "MAXLON": f"{area['lomax']:.6f}",
    }
    if timespan is not None:
        params["timespan"] = timespan
    url = _api_url(EXPORTVESSELS_PATH, key, params)
    data = fetch_json(url, timeout=timeout, redact=(key,))
    rows = _rows_from_payload(data, context="exportvessels", redact=(key,))

    vessels: list[dict[str, Any]] = []
    dropped = 0
    for row in rows:
        item = _normalize_vessel(row)
        if item["lat"] is None or item["lon"] is None:
            dropped += 1
            continue
        item["distance_km"] = round(
            _haversine_km(center[0], center[1], item["lat"], item["lon"]), 1
        )
        vessels.append(item)
    vessels.sort(
        key=lambda item: (
            item["distance_km"],
            str(item.get("mmsi") or ""),
            str(item.get("name") or ""),
        )
    )
    matched = len(vessels)
    selected = vessels[:effective_limit]
    truncated = matched > len(selected)
    if dropped:
        notes.append(f"{dropped} returned row(s) had no usable position and were skipped.")
    if truncated:
        notes.append(
            f"{matched - len(selected)} more vessel(s) not shown; raise limit "
            f"(capped at {MAX_MAX_LIMIT}, plugin max_limit {_max_limit(services)})."
        )
    query: dict[str, Any] = dict(area)
    query["timespan_minutes"] = timespan
    query["limit"] = effective_limit
    return {
        "ok": True,
        "query": query,
        "count": len(selected),
        "matched": matched,
        "truncated": truncated,
        "limit": effective_limit,
        "vessels": selected,
        "notes": notes,
        "provider": PROVIDER,
        "disclosure": DISCLOSURE,
    }
