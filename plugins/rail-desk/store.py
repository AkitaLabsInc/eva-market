"""TfL Unified API, MTA alerts JSON and Amtraker v3 clients for rail-desk.

Sources verified live on 2027-01-02:
- TfL Unified API (https://api.tfl.gov.uk; keyless): GET
  /Line/Mode/tube,dlr,overground,elizabeth-line/Status?detail=true returned 200
  (19 lines), /Line/victoria/Status and ?detail=true returned 200, and
  /StopPoint/940GZZLUVIC/Arrivals returned 200. Keyless works with modest rate
  limits; an optional free app_key (setting tfl_app_key / TFL_APP_KEY) is appended
  as the app_key query parameter and never echoed.
- MTA service alerts JSON (keyless): GET
  https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/camsys%2Fall-alerts.json
  returned 200 (~1.18 MB, 306 entities) and the subway-only
  ...%2Fsubway-alerts.json returned 200 (~0.96 MB, 194 entities). The feeds are
  the JSON flavor of GTFS-RT alerts with MTA Mercury extensions. api.mta.info is
  an HTML single-page app and https://api.mta.info/GTFS/Alerts returned 403;
  protobuf feeds are not used by this stdlib-only plugin.
- Amtraker v3 (https://api.amtraker.com/v3; keyless, third-party community
  service): GET /trains returned 200 (~1.09 MB). The response is an object keyed
  by train number; each value is a list of train objects with routeName,
  trainNum, trainID, lat, lon, velocity, trainState and updatedAt. Amtraker asks
  for attribution linking back to https://amtraker.com; this is not official
  Amtrak data.
- VIA Rail (https://www.viarail.ca/en/developer-resources) returned 200 and
  publishes only a GTFS schedule download (https://www.viarail.ca/sites/all/files/gtfs/viarail.zip,
  last updated 2026-11-20) under Open Government Licence – Canada v2. No public
  JSON or real-time API was found, so VIA is link-only.
- 511 SF Bay (https://api.511.org/transit) returned HTTP 401 "The API key is not
  provided." without a key; it was skipped because no authenticated response was
  verified.

Production HTTP uses ``urllib_fetch`` only: fixed HTTPS URLs, no redirects,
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
    "EvaRailDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; "
    "Akita Labs; contact@example.invalid)"
)
TFL_BASE = "https://api.tfl.gov.uk"
TFL_MODES = "tube,dlr,overground,elizabeth-line"
TFL_KEY_URL = "https://api-portal.tfl.gov.uk/"
MTA_ALERTS_HOST = "https://api-endpoint.mta.info"
MTA_ALL_ALERTS_URL = (
    "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/camsys%2Fall-alerts.json"
)
MTA_SUBWAY_ALERTS_URL = (
    "https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/camsys%2Fsubway-alerts.json"
)
AMTRAKER_BASE = "https://api.amtraker.com/v3"
AMTRAKER_SITE = "https://amtraker.com"
VIA_DEV_URL = "https://www.viarail.ca/en/developer-resources"
VIA_GTFS_URL = "https://www.viarail.ca/sites/all/files/gtfs/viarail.zip"
SF511_BASE = "https://api.511.org/transit"

DEFAULT_TIMEOUT = 20.0
MIN_TIMEOUT = 5.0
MAX_TIMEOUT = 60.0
MAX_BODY_BYTES = 4 * 1024 * 1024
DEFAULT_ALERTS_LIMIT = 25
MAX_ALERTS_LIMIT = 50
DEFAULT_ARRIVALS_LIMIT = 10
MAX_ARRIVALS_LIMIT = 20
DEFAULT_TRAINS_LIMIT = 10
MAX_TRAINS_LIMIT = 25
VERIFIED_ON = "2027-01-02"

_LINE_RE = re.compile(r"^[A-Za-z0-9-]{1,20}$")
_STOP_RE = re.compile(r"^[A-Za-z0-9_-]{4,40}$")
_TRAIN_NUM_RE = re.compile(r"^[A-Za-z0-9-]{1,12}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_TAG_RE = re.compile(r"<[^>]+>")

_MTA_AGENCY_MODES = {
    "MTASBWY": "subway",
    "MTA NYCT": "bus",
    "MTABC": "bus",
    "MNR": "metro-north",
    "LI": "lirr",
}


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


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in km (haversine)."""
    from math import cos, radians, sin, sqrt, asin

    dlat = radians(lat2 - lat1)
    dlon = radians(lon2 - lon1)
    a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
    return 6371.0 * 2 * asin(sqrt(a))


def _clamp(value: Any, default: int, low: int, high: int) -> int:
    number = _int_or_none(value)
    return default if number is None else max(low, min(number, high))


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _clip(value: Any, limit: int = 400) -> str:
    text = _clean_text(value)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _strip_html(value: Any) -> str:
    text = _TAG_RE.sub(" ", str(value or ""))
    text = html.unescape(text)
    text = _TAG_RE.sub(" ", text)
    return " ".join(text.split())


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
        for key in ("message", "detail", "title", "error", "code"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value, 300)
            if isinstance(value, Mapping):
                for inner in ("message", "detail", "code"):
                    if isinstance(value.get(inner), str) and value.get(inner).strip():
                        return _clip(value[inner], 300)
    return _clip(text, 300)


def _network(value: Any) -> str:
    code = str(value or "tfl").strip().lower()
    if code == "london":
        return "tfl"
    if code not in ("tfl", "mta"):
        raise StoreError(
            "network must be 'tfl' (or alias 'london') or 'mta'",
            reason="invalid_arguments",
        )
    return code


def _line_id(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if _CONTROL_RE.search(text) or not _LINE_RE.fullmatch(text):
        raise StoreError(
            "line must be 1-20 letters, digits or hyphens (e.g. 'victoria' or 'F')",
            reason="invalid_arguments",
        )
    return text


def _stop_id(value: Any) -> str:
    text = str(value or "").strip()
    if not text or _CONTROL_RE.search(text) or not _STOP_RE.fullmatch(text):
        raise StoreError(
            "stop_id must be a TfL NaPTAN stop id such as '940GZZLUVIC'",
            reason="invalid_arguments",
        )
    return text


def _train_filter(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if _CONTROL_RE.search(text) or not _TRAIN_NUM_RE.fullmatch(text):
        raise StoreError(
            "train_num must be 1-12 letters, digits or hyphens",
            reason="invalid_arguments",
        )
    return text


def _iso_epoch(value: Any) -> str | None:
    number = _int_or_none(value)
    if number is None or number <= 0:
        return None
    try:
        return datetime.fromtimestamp(number, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def _validity_period(status: Mapping[str, Any]) -> tuple[str | None, str | None]:
    periods = status.get("validityPeriods")
    if not isinstance(periods, list):
        return None, None
    for entry in periods:
        if isinstance(entry, Mapping):
            start = _clean_text(entry.get("fromDate")) or None
            end = _clean_text(entry.get("toDate")) or None
            return start, end
    return None, None


def _translation(value: Any) -> str:
    """Pick the plain English text from a GTFS-RT translated string block."""
    if isinstance(value, Mapping):
        rows = value.get("translation")
        if isinstance(rows, list):
            plain: list[str] = []
            fallback: list[str] = []
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                text = _strip_html(row.get("text"))
                if not text:
                    continue
                lang = _clean_text(row.get("language")).lower()
                if lang in ("en", "en-us", "en-gb"):
                    plain.append(text)
                else:
                    fallback.append(text)
            if plain:
                return " ".join(plain)
            if fallback:
                return fallback[0]
    if isinstance(value, str):
        return _strip_html(value)
    return ""


def _mta_mode(agencies: list[str]) -> str:
    for agency in agencies:
        mode = _MTA_AGENCY_MODES.get(agency)
        if mode:
            return mode
    return "mta"


def _mta_agency_label(agencies: list[str]) -> str:
    for agency in agencies:
        if agency in ("MTASBWY", "MTA NYCT", "MTABC"):
            return "MTA"
        if agency == "MNR":
            return "Metro-North"
        if agency == "LI":
            return "LIRR"
    return "MTA"


def _sort_train_key(train: Mapping[str, Any]) -> tuple[int, Any, str]:
    number = str(train.get("train_num") or "")
    if number.isdigit():
        return (0, int(number), str(train.get("train_id") or ""))
    return (1, number.casefold(), str(train.get("train_id") or ""))


class RailStore:
    """TfL Unified API, MTA alert JSON and Amtraker v3 client."""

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
        self._tfl_key, self._tfl_source = self._read_tfl_key()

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

    def _read_tfl_key(self) -> tuple[str | None, str | None]:
        """Read the optional TfL app_key (never logged or echoed)."""
        candidates: list[tuple[str, Callable[[], Any]]] = [
            ("settings", lambda: self._setting("tfl_app_key", "")),
            ("env", lambda: os.environ.get("TFL_APP_KEY", "")),
        ]
        secrets = getattr(self._services, "secrets", None)
        if secrets is not None:
            candidates.append(("secrets", lambda: secrets.get("TFL_APP_KEY")))
            candidates.append(("secrets", lambda: secrets.get("tfl_app_key")))
        for source, getter in candidates:
            try:
                value = getter()
            except Exception:  # noqa: BLE001
                continue
            if isinstance(value, str) and value.strip():
                return value.strip(), source
        return None, None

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

    def _tfl_url(self, path: str, params: Mapping[str, str] | None = None) -> str:
        query = dict(params or {})
        if self._tfl_key:
            query["app_key"] = self._tfl_key
        suffix = f"?{urllib.parse.urlencode(query)}" if query else ""
        return f"{TFL_BASE}{path}{suffix}"

    # ── attribution & status ───────────────────────────────────────────────────

    def _attribution(self, source: str | None = None) -> dict[str, Any]:
        data: dict[str, Any] = {
            "tfl": (
                "Transport for London (TfL) Unified API — data powered by TfL; "
                "see https://tfl.gov.uk/terms. TfL branding and roundel are not included."
            ),
            "mta": (
                "Metropolitan Transportation Authority (MTA) service alerts, JSON flavor "
                "of the GTFS-RT alerts feed; see https://www.mta.info/developers."
            ),
            "amtraker": (
                "Amtraker (https://amtraker.com) — third-party community tracker, not "
                "official Amtrak, Brightline or VIA data. Attribution required: link back "
                "to Amtraker.com and direct users to amtraker.com for maps/all-trains views."
            ),
            "via_rail": (
                "VIA Rail Canada developer resources — GTFS schedule download under the "
                "Open Government Licence – Canada version 2."
            ),
            "note": (
                "Live rail data is indicative; verify service changes, platforms and "
                "tickets with the operator before travelling."
            ),
        }
        if source:
            data["source"] = source
        return data

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "rail-desk",
            "version": "0.1.0",
            "sources": {
                "tfl": {
                    "name": "TfL Unified API",
                    "base_url": TFL_BASE,
                    "verified": True,
                    "key_required": False,
                    "optional_key": "tfl_app_key",
                    "configured": bool(self._tfl_key),
                    "key_source": self._tfl_source,
                    "key_url": TFL_KEY_URL,
                    "coverage": (
                        "London Underground, DLR, London Overground and Elizabeth line "
                        "line status/alerts plus NaPTAN stop arrivals"
                    ),
                    "endpoints": {
                        "line_status_all": (
                            f"{TFL_BASE}/Line/Mode/{TFL_MODES}/Status?detail=true"
                        ),
                        "line_status": f"{TFL_BASE}/Line/{{line_id}}/Status?detail=true",
                        "arrivals": f"{TFL_BASE}/StopPoint/{{stop_id}}/Arrivals",
                        "disruption": f"{TFL_BASE}/Line/{{line_id}}/Disruption",
                    },
                    "note": (
                        "Verified live 2027-01-02: mode status returned 200 with 19 lines; "
                        "/Line/victoria/Status and ?detail=true returned 200; "
                        "/StopPoint/940GZZLUVIC/Arrivals returned 200. Keyless calls work "
                        "with modest per-IP rate limits; an optional free app_key from "
                        "api-portal.tfl.gov.uk is appended as app_key and never echoed."
                    ),
                },
                "mta": {
                    "name": "MTA service alerts (JSON flavor of GTFS-RT)",
                    "base_url": MTA_ALERTS_HOST,
                    "verified": True,
                    "key_required": False,
                    "coverage": (
                        "MTA service alerts across subway, bus, LIRR and Metro-North "
                        "(all-alerts feed); subway-only feed is also documented"
                    ),
                    "alerts_url": MTA_ALL_ALERTS_URL,
                    "subway_alerts_url": MTA_SUBWAY_ALERTS_URL,
                    "note": (
                        "Verified live 2027-01-02: all-alerts JSON returned 200 (~1.18 MB, "
                        "306 entities; agencies MTASBWY, MTA NYCT, MTABC, MNR, LI) and "
                        "subway-alerts JSON returned 200 (~0.96 MB, 194 entities). "
                        "api.mta.info is an HTML single-page app; "
                        "api.mta.info/GTFS/Alerts returned 403. Protobuf GTFS-RT feeds "
                        "are not used."
                    ),
                },
                "amtraker": {
                    "name": "Amtraker v3",
                    "base_url": AMTRAKER_BASE,
                    "site": AMTRAKER_SITE,
                    "verified": True,
                    "key_required": False,
                    "coverage": (
                        "Active North American intercity trains tracked by Amtraker "
                        "(Amtrak, Brightline and VIA Rail per Amtraker docs)"
                    ),
                    "note": (
                        "Verified live 2027-01-02: GET /v3/trains returned 200 (~1.09 MB). "
                        "The payload is an object keyed by train number; each value is a "
                        "list of train objects (routeName, trainNum, trainID, lat, lon, "
                        "velocity, trainState, updatedAt). Third-party community data, not "
                        "official Amtrak; attribution to amtraker.com is required."
                    ),
                },
                "via_rail": {
                    "name": "VIA Rail developer resources (link-only)",
                    "developer_url": VIA_DEV_URL,
                    "gtfs_url": VIA_GTFS_URL,
                    "verified": False,
                    "page_verified": True,
                    "api_available": False,
                    "link_only": True,
                    "key_required": False,
                    "coverage": "GTFS schedule download only; no public JSON or real-time API verified",
                    "note": (
                        "Verified live 2027-01-02: the developer-resources page offers only "
                        "a GTFS ZIP (link says last updated 2026-11-20) under Open "
                        "Government Licence – Canada version 2, with dev@viarail.ca as "
                        "contact. No JSON API is documented, so rail-desk does not scrape "
                        "or fabricate VIA real-time data."
                    ),
                },
                "sf511": {
                    "name": "511 SF Bay",
                    "base_url": SF511_BASE,
                    "verified": False,
                    "implemented": False,
                    "skipped": True,
                    "key_required": True,
                    "note": (
                        "Skipped: keyless GET https://api.511.org/transit/ServiceAlerts"
                        "?format=json returned HTTP 401 'The API key is not provided.' "
                        "No authenticated response shape was verified from this host."
                    ),
                },
            },
            "timeout_seconds": self._timeout,
            "limits": {
                "max_alerts_limit": MAX_ALERTS_LIMIT,
                "max_arrivals_limit": MAX_ARRIVALS_LIMIT,
                "max_trains_limit": MAX_TRAINS_LIMIT,
                "max_body_bytes": MAX_BODY_BYTES,
            },
            "attribution": self._attribution(),
            "verified": VERIFIED_ON,
            "verified_notes": [
                "TfL keyless: /Line/Mode/tube,dlr,overground,elizabeth-line/Status?detail=true returned 200 with 19 lines; /Line/victoria/Status and ?detail=true returned 200; /StopPoint/940GZZLUVIC/Arrivals returned 200; /Line/victoria/Disruption returned 200.",
                "MTA keyless: api-endpoint.mta.info all-alerts JSON returned 200 (~1.18 MB, 306 entities) and subway-alerts JSON returned 200 (~0.96 MB, 194 entities); api.mta.info is an HTML app and api.mta.info/GTFS/Alerts returned 403.",
                "Amtraker keyless: GET https://api.amtraker.com/v3/trains returned 200 (~1.09 MB) as a train-number-keyed object of train lists.",
                "VIA Rail developer-resources page returned 200 with only a GTFS ZIP link; no public JSON/real-time API found. 511 SF Bay returned HTTP 401 without a key and was skipped.",
            ],
            "notes": [
                "Read-only HTTPS GET requests with fixed URLs, a descriptive User-Agent, per-request timeout and 4 MB response cap; no redirects, cache, telemetry, subprocesses or extra dependencies.",
                "The optional TfL app_key comes from settings, environment or secrets (tfl_app_key / TFL_APP_KEY), is appended only to TfL requests and is never echoed in status, results or errors.",
                "MTA alerts are parsed from the JSON flavor of GTFS-RT (not protobuf) using only the standard library.",
                "Amtraker is a third-party community service; attribute and link back to amtraker.com, and do not present its positions as official Amtrak/VIA data.",
                "VIA Rail and 511 SF Bay are not implemented as data tools: VIA is link-only (GTFS) and 511 requires a key whose response shape was not verified.",
            ],
        }

    # ── alerts ─────────────────────────────────────────────────────────────────

    def _normalize_tfl_status(
        self, line: Mapping[str, Any], status: Mapping[str, Any]
    ) -> dict[str, Any]:
        line_id = _clean_text(line.get("id"))
        line_name = _clean_text(line.get("name")) or line_id
        mode = _clean_text(line.get("modeName")) or None
        severity = _int_or_none(status.get("statusSeverity"))
        severity_desc = _clean_text(status.get("statusSeverityDescription")) or "Unknown status"
        reason = _clip(_strip_html(status.get("reason")), 600) or None
        valid_from, valid_to = _validity_period(status)
        return {
            "line_id": line_id,
            "line_name": line_name,
            "mode": mode,
            "status_code": str(severity) if severity is not None else None,
            "status_severity": severity_desc,
            "description": severity_desc,
            "reason": reason,
            "valid_from": valid_from,
            "valid_to": valid_to,
            "url": None,
        }

    def _alerts_tfl(
        self, line: Any, include_good_service: bool, limit: int
    ) -> dict[str, Any]:
        line_filter = _line_id(line)
        if line_filter:
            path = f"/Line/{urllib.parse.quote(line_filter.lower(), safe='')}/Status"
        else:
            path = f"/Line/Mode/{TFL_MODES}/Status"
        url = self._tfl_url(path, {"detail": "true"})
        data = self._get_json(url)
        if not isinstance(data, list):
            raise StoreError(
                "TfL returned an unexpected line status response",
                reason="bad_response",
            )
        rows: list[dict[str, Any]] = []
        lines_scanned = 0
        for line in data:
            if not isinstance(line, Mapping):
                continue
            line_id = _clean_text(line.get("id"))
            if line_filter and line_id.casefold() != line_filter.casefold():
                continue
            lines_scanned += 1
            statuses = line.get("lineStatuses")
            if not isinstance(statuses, list):
                continue
            for status in statuses:
                if not isinstance(status, Mapping):
                    continue
                severity = _int_or_none(status.get("statusSeverity"))
                severity_desc = _clean_text(status.get("statusSeverityDescription"))
                reason = _clip(_strip_html(status.get("reason")), 600)
                if not include_good_service and (
                    severity_desc.casefold() == "good service"
                    or (severity == 10 and not reason)
                ):
                    continue
                rows.append(self._normalize_tfl_status(line, status))
                if len(rows) >= limit:
                    break
            if len(rows) >= limit:
                break
        result: dict[str, Any] = {
            "ok": True,
            "network": "tfl",
            "line": line_filter.lower() if line_filter else None,
            "include_good_service": include_good_service,
            "limit": limit,
            "lines_scanned": lines_scanned,
            "count": len(rows),
            "alerts": rows,
            "source": "tfl-unified-api",
            "fetched_at": self._now_iso(),
            "attribution": self._attribution("tfl"),
            "notes": [],
        }
        if not rows and not include_good_service:
            result["notes"].append(
                "No TfL disruptions reported; set include_good_service=true to include "
                "Good Service line statuses."
            )
        elif not rows:
            result["notes"].append("No TfL line statuses matched the request.")
        return result

    def _alerts_mta(self, line: Any, limit: int) -> dict[str, Any]:
        line_filter = _line_id(line)
        data = self._get_json(MTA_ALL_ALERTS_URL)
        if not isinstance(data, Mapping) or not isinstance(data.get("entity"), list):
            raise StoreError(
                "MTA alerts returned an unexpected response", reason="bad_response"
            )
        entities = data["entity"]
        rows: list[dict[str, Any]] = []
        for entity in entities:
            if not isinstance(entity, Mapping):
                continue
            alert = entity.get("alert")
            if not isinstance(alert, Mapping):
                continue
            informed = alert.get("informed_entity")
            routes_set: set[str] = set()
            agencies_set: set[str] = set()
            if isinstance(informed, list):
                for target in informed:
                    if not isinstance(target, Mapping):
                        continue
                    route = _clean_text(target.get("route_id"))
                    agency = _clean_text(target.get("agency_id"))
                    if route:
                        routes_set.add(route)
                    if agency:
                        agencies_set.add(agency)
            routes = sorted(routes_set)
            agencies = sorted(agencies_set)
            if line_filter and not any(
                route.casefold() == line_filter.casefold() for route in routes
            ):
                continue
            header = _translation(alert.get("header_text"))
            description = _translation(alert.get("description_text"))
            title = _clip(header or description or "MTA service alert", 600)
            reason = description if description and description != title else None
            mercury = alert.get("transit_realtime.mercury_alert")
            alert_type = None
            if isinstance(mercury, Mapping):
                alert_type = _clean_text(mercury.get("alert_type")) or None
            valid_from = None
            valid_to = None
            active = alert.get("active_period")
            if isinstance(active, list) and active and isinstance(active[0], Mapping):
                valid_from = _iso_epoch(active[0].get("start"))
                valid_to = _iso_epoch(active[0].get("end"))
            line_id = routes[0] if routes else (agencies[0] if agencies else "system")
            line_name = routes[0] if routes else _mta_agency_label(agencies)
            row: dict[str, Any] = {
                "line_id": line_id,
                "line_name": line_name,
                "mode": _mta_mode(agencies),
                "status_code": alert_type,
                "status_severity": None,
                "description": title,
                "reason": reason,
                "valid_from": valid_from,
                "valid_to": valid_to,
                "url": None,
            }
            alert_id = _clean_text(entity.get("id"))
            if alert_id:
                row["alert_id"] = alert_id
            if routes:
                row["routes"] = routes
            if agencies:
                row["agencies"] = agencies
            rows.append(row)
            if len(rows) >= limit:
                break
        result: dict[str, Any] = {
            "ok": True,
            "network": "mta",
            "line": line_filter,
            "limit": limit,
            "entities_scanned": len(entities),
            "count": len(rows),
            "alerts": rows,
            "source": "mta-alerts-json",
            "fetched_at": self._now_iso(),
            "attribution": self._attribution("mta"),
            "notes": [],
        }
        if not rows:
            result["notes"].append("No MTA alerts matched the request.")
        return result

    def alerts(
        self,
        network: Any = "tfl",
        line: Any = None,
        include_good_service: bool = False,
        limit: Any = DEFAULT_ALERTS_LIMIT,
    ) -> dict[str, Any]:
        net = _network(network)
        lim = _clamp(limit, DEFAULT_ALERTS_LIMIT, 1, MAX_ALERTS_LIMIT)
        if net == "tfl":
            return self._alerts_tfl(line, bool(include_good_service), lim)
        return self._alerts_mta(line, lim)

    # ── arrivals ───────────────────────────────────────────────────────────────

    def arrivals(self, stop_id: Any, line: Any = None, limit: Any = DEFAULT_ARRIVALS_LIMIT) -> dict[str, Any]:
        stop = _stop_id(stop_id)
        line_filter = _line_id(line)
        lim = _clamp(limit, DEFAULT_ARRIVALS_LIMIT, 1, MAX_ARRIVALS_LIMIT)
        url = self._tfl_url(f"/StopPoint/{urllib.parse.quote(stop, safe='')}/Arrivals")
        data = self._get_json(url)
        if not isinstance(data, list):
            raise StoreError(
                "TfL returned an unexpected arrivals response", reason="bad_response"
            )
        rows: list[dict[str, Any]] = []
        for prediction in data:
            if not isinstance(prediction, Mapping):
                continue
            line_id = _clean_text(prediction.get("lineId"))
            line_name = _clean_text(prediction.get("lineName")) or line_id
            if line_filter and line_filter.casefold() not in (
                line_id.casefold(),
                line_name.casefold(),
            ):
                continue
            seconds = _int_or_none(prediction.get("timeToStation"))
            minutes = round(seconds / 60.0, 1) if seconds is not None else None
            rows.append(
                {
                    "line": line_name or None,
                    "towards": _clean_text(prediction.get("towards")) or None,
                    "destination_name": _clean_text(prediction.get("destinationName"))
                    or None,
                    "expected_arrival": _clean_text(prediction.get("expectedArrival"))
                    or None,
                    "time_to_station_min": minutes,
                    "platform": _clean_text(prediction.get("platformName")) or None,
                    "line_id": line_id or None,
                    "station_name": _clean_text(prediction.get("stationName")) or None,
                    "mode": _clean_text(prediction.get("modeName")) or None,
                }
            )
        rows.sort(
            key=lambda row: (
                row["time_to_station_min"] is None,
                row["time_to_station_min"]
                if row["time_to_station_min"] is not None
                else float("inf"),
            )
        )
        rows = rows[:lim]
        result: dict[str, Any] = {
            "ok": True,
            "stop_id": stop,
            "line": line_filter.lower() if line_filter else None,
            "limit": lim,
            "count": len(rows),
            "arrivals": rows,
            "source": "tfl-unified-api",
            "fetched_at": self._now_iso(),
            "attribution": self._attribution("tfl"),
            "notes": [],
        }
        if not rows:
            result["notes"].append(
                "No upcoming arrivals matched; check the NaPTAN stop id and line filter."
            )
        return result

    # ── trains ─────────────────────────────────────────────────────────────────

    def trains(
        self,
        provider: Any = "amtraker",
        train_num: Any = None,
        limit: Any = DEFAULT_TRAINS_LIMIT,
        lat: Any = None,
        lon: Any = None,
        radius_km: Any = None,
    ) -> dict[str, Any]:
        name = str(provider or "amtraker").strip().lower()
        if name != "amtraker":
            raise StoreError(
                "provider must be 'amtraker' (the only implemented train provider)",
                reason="invalid_arguments",
            )
        wanted = _train_filter(train_num)
        lim = _clamp(limit, DEFAULT_TRAINS_LIMIT, 1, MAX_TRAINS_LIMIT)
        near_lat = _float_or_none(lat)
        near_lon = _float_or_none(lon)
        near_radius = _float_or_none(radius_km)
        near = near_lat is not None and near_lon is not None
        if (lat is not None or lon is not None) and not near:
            raise StoreError(
                "lat and lon must be provided together for a near search",
                reason="invalid_arguments",
            )
        if near:
            if not (-90 <= near_lat <= 90 and -180 <= near_lon <= 180):
                raise StoreError(
                    "lat must be in [-90, 90] and lon in [-180, 180]",
                    reason="invalid_arguments",
                )
            if radius_km is not None and near_radius is None:
                raise StoreError(
                    "radius_km must be a number between 1 and 500",
                    reason="invalid_arguments",
                )
            if near_radius is None:
                near_radius = 80.0
            if not (0 < near_radius <= 500):
                raise StoreError(
                    "radius_km must be between 1 and 500",
                    reason="invalid_arguments",
                )
        url = f"{AMTRAKER_BASE}/trains"
        data = self._get_json(url)
        if not isinstance(data, Mapping):
            raise StoreError(
                "Amtraker returned an unexpected trains response", reason="bad_response"
            )
        rows: list[dict[str, Any]] = []
        scanned = 0
        for group_key, group in data.items():
            if not isinstance(group, list):
                continue
            for item in group:
                if not isinstance(item, Mapping):
                    continue
                scanned += 1
                train_num_value = _clean_text(item.get("trainNum") or group_key)
                train_id = _clean_text(item.get("trainID"))
                if wanted and wanted.casefold() not in (
                    train_num_value.casefold(),
                    train_id.casefold(),
                    str(group_key).casefold(),
                    _clean_text(item.get("trainNumRaw")).casefold(),
                ):
                    continue
                lat = _float_or_none(item.get("lat"))
                lon = _float_or_none(item.get("lon"))
                if lat is None or lon is None:
                    continue
                distance_km: float | None = None
                if near:
                    distance_km = _distance_km(near_lat, near_lon, lat, lon)
                    if distance_km > near_radius:
                        continue
                status = (
                    _clean_text(item.get("statusMsg"))
                    or _clean_text(item.get("trainState"))
                    or _clean_text(item.get("trainTimely"))
                    or None
                )
                row: dict[str, Any] = {
                    "train_num": train_num_value,
                    "route_name": _clean_text(item.get("routeName")) or None,
                    "lat": lat,
                    "lon": lon,
                    "speed": _float_or_none(item.get("velocity")),
                    "status": status,
                    "last_updated": _clean_text(item.get("updatedAt"))
                    or _clean_text(item.get("lastValTS"))
                    or None,
                }
                if distance_km is not None:
                    row["distance_km"] = round(distance_km, 1)
                if train_id:
                    row["train_id"] = train_id
                if _clean_text(item.get("provider")):
                    row["provider"] = _clean_text(item.get("provider"))
                origin = _clean_text(item.get("origName") or item.get("origCode"))
                destination = _clean_text(item.get("destName") or item.get("destCode"))
                if origin:
                    row["origin"] = origin
                if destination:
                    row["destination"] = destination
                rows.append(row)
        matched = len(rows)
        if near:
            rows.sort(key=lambda r: (r.get("distance_km") or 0.0, str(r.get("train_num", ""))))
        else:
            rows.sort(key=_sort_train_key)
        rows = rows[:lim]
        result: dict[str, Any] = {
            "ok": True,
            "provider": "amtraker",
            "train_num": wanted,
            "limit": lim,
            "scanned": scanned,
            "matched": matched,
            "count": len(rows),
            "trains": rows,
            "source": "amtraker-v3",
            "attribution": self._attribution("amtraker"),
            "fetched_at": self._now_iso(),
            "notes": [],
        }
        if near:
            result["near"] = {"lat": near_lat, "lon": near_lon, "radius_km": near_radius}
        if not rows:
            result["notes"].append(
                "No Amtraker trains matched; the feed lists active trains only."
            )
        return result
