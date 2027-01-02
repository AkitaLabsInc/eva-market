"""German public-data store for bundes-desk (feiertage-api.de, Autobahn App API, DWD).

Sources verified live on 2027-01-02:
- feiertage-api.de (keyless JSON): ``GET /api/?jahr=YYYY&nur_land=BE`` returns an object
  keyed by holiday name with ``{datum, hinweis}``; ``GET /api/?jahr=YYYY`` also includes a
  ``NATIONAL`` set and all 16 state codes. Community-run, based on Wikipedia's German
  holidays (not an official government API).
- Autobahn App API (keyless JSON): ``GET /o/autobahn/`` lists roads;
  ``GET /o/autobahn/A1/services/roadworks`` returns ``{"roadworks": [...]}``;
  the live API serves warnings/closures/webcams on the SINGULAR service paths
  ``warning`` / ``closure`` / ``webcam`` (plural ``warnings``/``closures``/``webcams``
  returned empty stubs), and parking_lorry / electric_charging_station as named.
- DWD warnings (keyless, JSONP): ``warnings.json`` returns
  ``warnWetter.loadWarnings({...});`` — the plugin strips the JSONP wrapper and parses the
  JSON payload (time, warnings, vorabInformation, copyright).

Production HTTP uses ``urllib_fetch`` only (fixed HTTPS bases, timeout, 4 MB body cap,
no redirects). Tests inject a fake fetcher or monkeypatch ``urllib_fetch``.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable, Mapping

USER_AGENT = "EvaBundesDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
FEIERTAGE_BASE = "https://feiertage-api.de/api/"
AUTOBAHN_BASE = "https://verkehr.autobahn.de/o/autobahn"
DWD_WARNINGS_URL = "https://www.dwd.de/DWD/warnungen/warnapp/json/warnings.json"

DEFAULT_TIMEOUT = 20.0
MAX_BODY_BYTES = 4 * 1024 * 1024
DEFAULT_LIMIT = 10
MAX_LIMIT = 25
MIN_YEAR = 2020
MAX_YEAR = 2035
DESCRIPTION_CHARS = 1000

STATES: dict[str, str] = {
    "BW": "Baden-Württemberg",
    "BY": "Bayern",
    "BE": "Berlin",
    "BB": "Brandenburg",
    "HB": "Bremen",
    "HH": "Hamburg",
    "HE": "Hessen",
    "MV": "Mecklenburg-Vorpommern",
    "NI": "Niedersachsen",
    "NW": "Nordrhein-Westfalen",
    "RP": "Rheinland-Pfalz",
    "SL": "Saarland",
    "SN": "Sachsen",
    "ST": "Sachsen-Anhalt",
    "SH": "Schleswig-Holstein",
    "TH": "Thüringen",
}

# DWD uses different two-letter codes for three states in warnings.json.
DWD_STATE_SHORT: dict[str, str] = {"NI": "NS", "NW": "NRW", "ST": "SA"}
DWD_SHORT_TO_STATE: dict[str, str] = {code: code for code in STATES}
DWD_SHORT_TO_STATE.update({short: code for code, short in DWD_STATE_SHORT.items()})

# Public tool service name -> (live API path segment, expected JSON key).
AUTOBAHN_SERVICES: dict[str, tuple[str, str]] = {
    "roadworks": ("roadworks", "roadworks"),
    "warnings": ("warning", "warning"),
    "closures": ("closure", "closure"),
    "webcams": ("webcam", "webcam"),
    "charging": ("electric_charging_station", "electric_charging_station"),
}
AUTOBAHN_ALT_KEYS: dict[str, tuple[str, ...]] = {
    "roadworks": ("roadworks", "roadwork"),
    "warnings": ("warning", "warnings"),
    "closures": ("closure", "closures"),
    "webcams": ("webcam", "webcams"),
    "charging": ("electric_charging_station", "charging_station"),
}
DWD_LEVEL_LEGEND = {
    "1": "Wetterwarnung (weather warning)",
    "2": "Warnung vor markantem Wetter (warning of significant weather)",
    "3": "Unwetterwarnung (severe weather warning)",
    "4": "Extremes Unwetter (extreme weather warning)",
}

_ROAD_RE = re.compile(r"^A[1-9][0-9]{0,2}$")
_JSONP_RE = re.compile(r"^\s*[A-Za-z_$][\w$]*\.[A-Za-z_$][\w$]*\((.*)\)\s*;?\s*$", flags=re.S)


class StoreError(RuntimeError):
    """An expected failure surfaced to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "unavailable", status: int | None = None) -> None:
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
    """Fetch one fixed HTTPS URL. Raises StoreError on any network/HTTP failure."""
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError:
        raise StoreError("invalid request URL", reason="invalid_url") from None
    if parsed.scheme != "https" or parsed.username or parsed.password or port not in (None, 443):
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
                    "upstream response exceeded the size limit; lower the limit or narrow the request",
                    reason="too_large",
                )
            resp_headers = {str(k).lower(): str(v) for k, v in response.headers.items()}
            return int(response.status), resp_headers, data
    except urllib.error.HTTPError as exc:
        reason = {
            400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
            422: "bad_request", 429: "rate_limit",
        }.get(exc.code, "upstream")
        raise StoreError(f"upstream returned HTTP {exc.code}", reason=reason, status=exc.code) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise StoreError(f"network request failed: {type(exc).__name__}", reason="network") from None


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
        number = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _clamp(value: Any, default: int, low: int, high: int) -> int:
    number = _int_or_none(value)
    return default if number is None else max(low, min(number, high))


def _text(value: Any, limit: int = 400) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _bool_or_none(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes"):
            return True
        if lowered in ("false", "0", "no"):
            return False
    return None


def _iso_from_ms(value: Any) -> str | None:
    number = _int_or_none(value)
    if number is None:
        return None
    try:
        return datetime.fromtimestamp(number / 1000.0, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def _state_code(value: Any) -> str | None:
    if value is None:
        return None
    code = str(value).strip().upper()
    if not code:
        return None
    if code not in STATES:
        raise StoreError(
            f"unknown German state code {code!r}; use one of: {', '.join(sorted(STATES))}",
            reason="invalid_arguments",
        )
    return code


class BundesStore:
    """feiertage-api.de, Autobahn App API and DWD warnings client."""

    def __init__(
        self,
        services: Any = None,
        *,
        fetcher: Callable[..., tuple[int, dict[str, str], bytes]] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._clock = clock or time.time
        self._timeout = self._read_timeout()

    # ── settings ───────────────────────────────────────────────────────────────

    def _setting(self, key: str, default: Any = None) -> Any:
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return default
        try:
            value = settings.get(key)
        except Exception:  # noqa: BLE001
            return default
        return default if value is None else value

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
        return max(1.0, min(value, 60.0))

    # ── transport ──────────────────────────────────────────────────────────────

    def _request(self, url: str) -> tuple[int, dict[str, str], bytes]:
        fetch = self._fetcher or urllib_fetch
        try:
            result = fetch(url, method="GET", headers=None, body=None, timeout=self._timeout)
        except StoreError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise StoreError(f"network request failed: {type(exc).__name__}", reason="network") from None
        try:
            status, resp_headers, raw = result
        except (TypeError, ValueError):
            raise StoreError("fetcher returned an invalid response", reason="bad_response") from None
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        if not isinstance(raw, (bytes, bytearray)):
            raise StoreError("fetcher returned an invalid body", reason="bad_response")
        return int(status), dict(resp_headers or {}), bytes(raw)

    def _get_json(self, url: str, *, jsonp: bool = False) -> Any:
        status, _headers, raw = self._request(url)
        if status >= 300:
            reason = {
                400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
                422: "bad_request", 429: "rate_limit",
            }.get(status, "upstream")
            raise StoreError(f"upstream returned HTTP {status}", reason=reason, status=status)
        if len(raw) > MAX_BODY_BYTES:
            raise StoreError(
                "upstream response exceeded the size limit; lower the limit or narrow the request",
                reason="too_large",
            )
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise StoreError("upstream returned non-UTF-8 content", reason="bad_response") from None
        if jsonp:
            match = _JSONP_RE.match(text)
            if match:
                text = match.group(1)
            elif not text.lstrip().startswith(("{", "[")):
                raise StoreError("upstream returned an unexpected non-JSONP payload", reason="bad_response")
        try:
            return json.loads(text)
        except ValueError:
            raise StoreError("upstream returned invalid JSON", reason="bad_response") from None

    def _now_iso(self) -> str:
        return datetime.fromtimestamp(float(self._clock()), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    # ── status ─────────────────────────────────────────────────────────────────

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "bundes-desk",
            "version": "0.1.0",
            "sources": {
                "feiertage": {
                    "base_url": FEIERTAGE_BASE,
                    "verified": True,
                    "format": "json",
                    "key_required": False,
                    "coverage": "German public holidays by year, nationwide (NATIONAL) or one of 16 states",
                    "note": (
                        "Verified live 2027-01-02: /api/?jahr=2027&nur_land=BE returned 10 Berlin holidays "
                        "keyed by name with {datum, hinweis}; /api/?jahr=2027 returned all 16 state codes "
                        "plus NATIONAL. Community-run and based on Wikipedia's German holiday table — "
                        "not an official government API; an unknown state returns JSON null."
                    ),
                },
                "autobahn": {
                    "base_url": AUTOBAHN_BASE,
                    "verified": True,
                    "format": "json",
                    "key_required": False,
                    "coverage": "Autobahn roadworks, traffic warnings, closures, webcams and EV charging stations",
                    "note": (
                        "Verified live 2027-01-02: GET / (roads), /A1/services/roadworks (181 items), "
                        "/A1/services/warning (5 items), /A1/services/closure (14 items), "
                        "/A1/services/parking_lorry and /A1/services/electric_charging_station returned JSON. "
                        "The live API serves warnings/closures/webcams on SINGULAR paths (warning, closure, "
                        "webcam); plural warnings/closures/webcams returned empty stubs. Webcam lists were "
                        "empty in probes; webcam fields (imageurl/linkurl/operator) follow the bundesAPI OpenAPI model."
                    ),
                },
                "dwd": {
                    "url": DWD_WARNINGS_URL,
                    "verified": True,
                    "format": "jsonp",
                    "key_required": False,
                    "coverage": "Current official DWD weather warnings (WarnWetter warnings.json)",
                    "note": (
                        "Verified live 2027-01-02: HTTP 200 application/json with JSONP wrapper "
                        "warnWetter.loadWarnings({...}); the plugin strips the wrapper and parses the JSON "
                        "payload (time, warnings, vorabInformation, copyright). Not a clean JSON endpoint, "
                        "so the JSONP wrapper is handled explicitly and disclosed."
                    ),
                },
            },
            "coverage": {
                "holidays": True,
                "autobahn": ["roadworks", "warnings", "closures", "webcams", "charging"],
                "warnings": True,
                "notes": [
                    "Only verified endpoints are implemented; everything else is link-only.",
                    "Autobahn webcam image/link URLs are third-party data and are returned as links only.",
                ],
            },
            "tools": ["bundes_status", "bundes_holidays", "bundes_autobahn", "bundes_warnings"],
            "settings": {"timeout_seconds": self._timeout},
            "limits": {
                "max_limit": MAX_LIMIT,
                "holiday_year_min": MIN_YEAR,
                "holiday_year_max": MAX_YEAR,
                "max_body_bytes": MAX_BODY_BYTES,
            },
            "state_codes": {code: name for code, name in STATES.items()},
            "dwd_level_legend": DWD_LEVEL_LEGEND,
            "notes": [
                "feiertage-api.de is a free community service (also for commercial use) built from Wikipedia's German holiday table; treat it as convenient, not authoritative.",
                "Autobahn App API is operated by Autobahn GmbH des Bundes; warning items can carry third-party (e.g. INRIX) traffic data.",
                "DWD warnings are official but informational; timestamps are UTC and warning levels are 1-4.",
            ],
        }

    # ── holidays ───────────────────────────────────────────────────────────────

    def holidays(self, year: Any, state: Any = None) -> dict[str, Any]:
        number = _int_or_none(year)
        if number is None or not MIN_YEAR <= number <= MAX_YEAR:
            raise StoreError(
                f"year must be an integer between {MIN_YEAR} and {MAX_YEAR}",
                reason="invalid_arguments",
            )
        code = _state_code(state)
        params: dict[str, str] = {"jahr": str(number)}
        if code:
            params["nur_land"] = code
        url = f"{FEIERTAGE_BASE}?" + urllib.parse.urlencode(params)
        data = self._get_json(url)
        if data is None:
            raise StoreError(
                f"feiertage-api.de returned no data for state {code}; known codes: {', '.join(sorted(STATES))}",
                reason="not_found",
            )
        if not isinstance(data, Mapping):
            raise StoreError("feiertage-api.de returned an unexpected response", reason="bad_response")
        if code is None:
            raw = data.get("NATIONAL")
            if not isinstance(raw, Mapping):
                raise StoreError("feiertage-api.de response did not include NATIONAL holidays", reason="bad_response")
        else:
            raw = data
        holidays: list[dict[str, Any]] = []
        for name, entry in raw.items():
            if not isinstance(entry, Mapping):
                continue
            date = str(entry.get("datum") or "").strip()
            if not date:
                continue
            item: dict[str, Any] = {"date": date, "name": _text(name, 120), "state": code}
            note = _text(entry.get("hinweis"), 200)
            if note:
                item["note"] = note
            holidays.append(item)
        holidays.sort(key=lambda row: (row["date"], row["name"]))
        notes = [
            "Date is the official holiday date (YYYY-MM-DD); `name` is the German holiday name as published.",
        ]
        if code:
            notes.append(f"{code} ({STATES[code]}) holidays include nationwide holidays and state-specific ones.")
        else:
            notes.append(
                "No state given: only nationwide (NATIONAL) holidays are returned. Pass a two-letter state code "
                "(e.g. BE, BY, NW) for that state's full list."
            )
        if not holidays:
            notes.append("No holidays were returned for this year/state.")
        return {
            "year": number,
            "state": code,
            "state_name": STATES.get(code) if code else None,
            "scope": "state" if code else "national",
            "count": len(holidays),
            "holidays": holidays,
            "source": "feiertage-api.de",
            "source_url": url,
            "fetched_at": self._now_iso(),
            "notes": notes,
        }

    # ── Autobahn ──────────────────────────────────────────────────────────────

    def _norm_autobahn_item(self, item: Mapping[str, Any], road: str, service: str) -> dict[str, Any]:
        coordinate = item.get("coordinate") if isinstance(item.get("coordinate"), Mapping) else {}
        lat = _float_or_none(coordinate.get("lat"))
        lon = _float_or_none(coordinate.get("long"))
        if lon is None:
            lon = _float_or_none(coordinate.get("lon"))
        if lat is None or lon is None:
            point = item.get("point")
            if isinstance(point, str) and "," in point:
                first, second = point.split(",", 1)
                lat = lat if lat is not None else _float_or_none(first)
                lon = lon if lon is not None else _float_or_none(second)
        description = item.get("description")
        if isinstance(description, list):
            description_text = "\n".join(str(part).strip() for part in description if str(part).strip())
        elif isinstance(description, str):
            description_text = description.strip()
        else:
            description_text = ""
        identifier = item.get("identifier")
        row: dict[str, Any] = {
            "id": str(identifier) if identifier is not None else None,
            "road": road,
            "service": service,
            "title": _text(item.get("title"), 300) or None,
            "subtitle": _text(item.get("subtitle"), 200) or None,
            "description": _text(description_text, DESCRIPTION_CHARS) or None,
            "start": _text(item.get("startTimestamp") or item.get("start_timestamp"), 40) or None,
            "end": _text(item.get("endTimestamp") or item.get("end_timestamp"), 40) or None,
            "lat": lat,
            "lon": lon,
            "is_blocked": _bool_or_none(item.get("isBlocked")),
            "future": item.get("future") if isinstance(item.get("future"), bool) else None,
            "display_type": _text(item.get("display_type"), 80) or None,
            "source": "autobahn",
        }
        for source_key, target_key in (
            ("imageurl", "image_url"), ("imageUrl", "image_url"),
            ("linkurl", "link_url"), ("linkUrl", "link_url"),
            ("operator", "operator"),
        ):
            if item.get(source_key) and not row.get(target_key):
                row[target_key] = _text(item.get(source_key), 500)
        if service == "warnings":
            for source_key, target_key in (
                ("abnormalTrafficType", "traffic_type"),
                ("source", "data_source"),
            ):
                if item.get(source_key) is not None:
                    row[target_key] = _text(item.get(source_key), 80)
            if item.get("averageSpeed") is not None:
                row["average_speed"] = _int_or_none(item.get("averageSpeed"))
            if item.get("delayTimeValue") is not None:
                row["delay_minutes"] = _int_or_none(item.get("delayTimeValue"))
        return row

    def autobahn(self, road: Any, service: Any, limit: Any = None) -> dict[str, Any]:
        road_code = str(road or "").strip().upper()
        if not _ROAD_RE.fullmatch(road_code):
            raise StoreError("road must be an Autobahn id such as 'A1', 'A3' or 'A99'", reason="invalid_arguments")
        service_name = str(service or "").strip().lower()
        if service_name not in AUTOBAHN_SERVICES:
            raise StoreError(
                f"service must be one of: {', '.join(AUTOBAHN_SERVICES)}",
                reason="invalid_arguments",
            )
        lim = _clamp(limit, DEFAULT_LIMIT, 1, MAX_LIMIT)

        roads_url = f"{AUTOBAHN_BASE}/"
        roads_data = self._get_json(roads_url)
        roads = roads_data.get("roads") if isinstance(roads_data, Mapping) else None
        if isinstance(roads, list):
            known = {str(item).strip().upper() for item in roads}
            if road_code not in known:
                raise StoreError(
                    f"unknown Autobahn road {road_code}; known examples: A1, A3, A7, A99, A100",
                    reason="not_found",
                )

        path, expected_key = AUTOBAHN_SERVICES[service_name]
        url = f"{AUTOBAHN_BASE}/{road_code}/services/{path}"
        data = self._get_json(url)
        if not isinstance(data, Mapping):
            raise StoreError("Autobahn API returned an unexpected response", reason="bad_response")
        items: Any = data.get(expected_key)
        if items is None:
            for alt in AUTOBAHN_ALT_KEYS[service_name]:
                if isinstance(data.get(alt), list):
                    items = data.get(alt)
                    break
        if not isinstance(items, list):
            raise StoreError(
                f"Autobahn API response did not contain a {expected_key} list",
                reason="bad_response",
            )
        rows = [
            self._norm_autobahn_item(item, road_code, service_name)
            for item in items if isinstance(item, Mapping)
        ]
        total = len(rows)
        selected = rows[:lim]
        notes = [
            "Items are returned in the order supplied by the Autobahn App API; lat/lon come from the "
            "item's coordinate (falling back to `point`).",
        ]
        if service_name in ("warnings", "closures", "webcams"):
            notes.append(
                f"The live API path is singular ('{path}'); this tool uses the verified path. "
                "An empty list is a normal state, not an error."
            )
        if service_name == "webcams":
            notes.append("Webcam image_url/link_url point to third-party sites and are returned as links only.")
        if service_name == "warnings":
            notes.append("Traffic warnings may include third-party data (see data_source, e.g. inrix).")
        if not rows:
            notes.append(f"Autobahn {road_code} currently reports no {service_name} entries.")
        return {
            "road": road_code,
            "service": service_name,
            "service_path": path,
            "count": len(selected),
            "total": total,
            "truncated": total > len(selected),
            "items": selected,
            "source": "Autobahn App API (Autobahn GmbH des Bundes)",
            "source_url": url,
            "fetched_at": self._now_iso(),
            "notes": notes,
        }

    # ── DWD warnings ──────────────────────────────────────────────────────────

    def _dwd_matches_state(self, item: Mapping[str, Any], code: str | None) -> bool:
        if code is None:
            return True
        short = str(item.get("stateShort") or "").strip().upper()
        if short and DWD_SHORT_TO_STATE.get(short, short) == code:
            return True
        state_name = str(item.get("state") or "").strip().casefold()
        return bool(state_name) and state_name == STATES[code].casefold()

    def _norm_warning(self, item: Mapping[str, Any], advance: bool) -> dict[str, Any]:
        short = str(item.get("stateShort") or "").strip().upper()
        state_code = DWD_SHORT_TO_STATE.get(short)
        return {
            "state": _text(item.get("state"), 80) or None,
            "state_short": short or None,
            "state_code": state_code,
            "region": _text(item.get("regionName"), 120) or None,
            "event": _text(item.get("event"), 120) or None,
            "headline": _text(item.get("headline"), 200) or None,
            "description": _text(item.get("description"), 400) or None,
            "instruction": _text(item.get("instruction"), 400) or None,
            "level": _int_or_none(item.get("level")),
            "type": _int_or_none(item.get("type")),
            "start": _iso_from_ms(item.get("start")),
            "end": _iso_from_ms(item.get("end")),
            "advance": advance,
            "altitude_start": _int_or_none(item.get("altitudeStart")),
            "altitude_end": _int_or_none(item.get("altitudeEnd")),
            "source": "dwd",
        }

    def warnings(self, state: Any = None, limit: Any = None) -> dict[str, Any]:
        code = _state_code(state)
        lim = _clamp(limit, DEFAULT_LIMIT, 1, MAX_LIMIT)
        data = self._get_json(DWD_WARNINGS_URL, jsonp=True)
        if not isinstance(data, Mapping) or not isinstance(data.get("warnings"), Mapping):
            raise StoreError("DWD returned an unexpected warnings payload", reason="bad_response")
        entries: list[tuple[Mapping[str, Any], bool]] = []
        for block_name, advance in (("warnings", False), ("vorabInformation", True)):
            block = data.get(block_name)
            if not isinstance(block, Mapping):
                continue
            for region_items in block.values():
                if not isinstance(region_items, list):
                    continue
                for item in region_items:
                    if isinstance(item, Mapping):
                        entries.append((item, advance))
        matched = [
            self._norm_warning(item, advance)
            for item, advance in entries
            if self._dwd_matches_state(item, code)
        ]
        matched.sort(
            key=lambda row: (
                -(row.get("level") or 0),
                row.get("start") or "",
                row.get("state") or "",
                row.get("region") or "",
                row.get("event") or "",
            )
        )
        selected = matched[:lim]
        notes = [
            "Source payload is JSONP (warnWetter.loadWarnings({...})); the wrapper is stripped before JSON parsing.",
            "start/end are converted from DWD epoch milliseconds to UTC ISO-8601; level is DWD's 1-4 warning level.",
            "warnings.json includes advance notices in vorabInformation; those rows have advance=true.",
            "Warnings are official DWD information but not a safety guarantee — check DWD/authorities for decisions.",
        ]
        if code:
            notes.append(
                f"Filtered to state {code} ({STATES[code]}); DWD short codes NS/NRW/SA are mapped to NI/NW/ST."
            )
        if not matched:
            notes.append("No current DWD warnings matched this filter.")
        return {
            "state": code,
            "state_name": STATES.get(code) if code else None,
            "count": len(selected),
            "matched": len(matched),
            "total": len(entries),
            "truncated": len(matched) > len(selected),
            "warnings": selected,
            "issued": _iso_from_ms(data.get("time")),
            "copyright": _text(data.get("copyright"), 120) or None,
            "source": "Deutscher Wetterdienst (DWD) — WarnWetter warnings.json",
            "source_url": DWD_WARNINGS_URL,
            "fetched_at": self._now_iso(),
            "notes": notes,
        }
