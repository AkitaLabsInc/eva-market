"""Restaurant health inspection store for dining-inspections (NYC + Chicago Socrata).

Production HTTP uses ``urllib_fetch`` (fixed HTTPS hosts, timeout, 8 MB body cap, no
redirects, no credentials). Tests inject a fake fetcher or monkeypatch ``urllib_fetch``.

Verified live 2027-01-02:
- NYC DOHMH Restaurant Inspection Results, Socrata 43nn-pn8j: HTTP 200. Rows carry
  inspection_date as an ISO timestamp, one row per cited violation, grade codes A/B/C
  plus N/Z/P pending codes, and optional latitude/longitude. ``upper(building || ' ' ||
  street) LIKE`` works in SoQL.
- Chicago Food Inspections, Socrata 4ijn-s7e5: HTTP 200. One row per inspection; the
  ``violations`` field is a `` | ``-separated numbered text blob. ``license_`` is numeric
  in Socrata; a few rows have no license.
"""

from __future__ import annotations

import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable, Mapping

USER_AGENT = "EvaDiningInspections/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
DEFAULT_TIMEOUT = 20.0
MAX_BODY_BYTES = 8 * 1024 * 1024
DEFAULT_LIMIT = 10
MAX_LIMIT = 25
DEFAULT_DETAIL_LIMIT = 5
MAX_DETAIL_LIMIT = 20
MAX_QUERY_CHARS = 80
MAX_VIOLATIONS_PER_INSPECTION = 50
MAX_VIOLATION_DESCRIPTION = 800
VERIFIED_ON = "2027-01-02"

ORDER_LATEST = "inspection_date DESC"
ALLOWED_ORDERS = frozenset({ORDER_LATEST})

NYC_BASE = "https://data.cityofnewyork.us/resource/43nn-pn8j.json"
NYC_PAGE = (
    "https://data.cityofnewyork.us/Health/"
    "DOHMH-New-York-City-Restaurant-Inspection-Results/43nn-pn8j"
)
CHICAGO_BASE = "https://data.cityofchicago.org/resource/4ijn-s7e5.json"
CHICAGO_PAGE = "https://data.cityofchicago.org/Health-Human-Services/Food-Inspections/4ijn-s7e5"

CITY_CONFIG: dict[str, dict[str, Any]] = {
    "nyc": {
        "label": "New York City",
        "agency": "NYC Department of Health and Mental Hygiene (DOHMH)",
        "dataset": "DOHMH New York City Restaurant Inspection Results",
        "dataset_id": "43nn-pn8j",
        "base_url": NYC_BASE,
        "page_url": NYC_PAGE,
        "verified_on": VERIFIED_ON,
        "verified_live": True,
        "latest_inspection_date_observed": "2026-12-30",
        "fields": [
            "camis", "dba", "boro", "building", "street", "zipcode",
            "cuisine_description", "inspection_date", "action", "violation_code",
            "violation_description", "critical_flag", "score", "grade", "grade_date",
            "record_date", "inspection_type",
        ],
        "update_lag": (
            "Records appear after the visit (sample: inspection 2026-12-30, record_date "
            "2027-01-01); grades can be assigned or changed later (grade_date), and the "
            "dataset keeps roughly three years of inspections for active restaurants."
        ),
        "notes": [
            "One row per cited violation; an inspection with N violations spans N rows, "
            "plus a single row with no violation code when nothing was cited.",
            "Grade codes: A/B/C letter grades, N = Not Yet Graded, Z = Grade Pending, "
            "P = Grade Pending issued on re-opening after a closure; grade may be null.",
            "critical_flag is Critical / Not Critical / Not Applicable.",
        ],
    },
    "chicago": {
        "label": "Chicago",
        "agency": "Chicago Department of Public Health (CDPH)",
        "dataset": "Food Inspections",
        "dataset_id": "4ijn-s7e5",
        "base_url": CHICAGO_BASE,
        "page_url": CHICAGO_PAGE,
        "verified_on": VERIFIED_ON,
        "verified_live": True,
        "latest_inspection_date_observed": "2026-12-31",
        "fields": [
            "dba_name", "aka_name", "license_", "facility_type", "risk",
            "inspection_date", "results", "violations", "latitude", "longitude",
            "address", "zip", "city", "state",
        ],
        "update_lag": (
            "Records appear after the visit (latest observed 2026-12-31 on 2027-01-02); "
            "records may be revised later and include non-outcome results such as No Entry, "
            "Not Ready, Out of Business and Business Not Located."
        ),
        "notes": [
            "One row per inspection; violations is a ' | '-separated text blob of numbered "
            "items ('10. DESCRIPTION - Comments: ...'), with no structured critical flag. "
            "Severity is inferred from PRIORITY VIOLATION (critical), PRIORITY FOUNDATION "
            "VIOLATION and CORE VIOLATION markers when present; older records may omit them.",
            "results values include Pass, Pass w/ Conditions, Fail, No Entry, Not Ready, "
            "Out of Business and Business Not Located.",
            "license_ is numeric in Socrata and is the establishment id; a few rows have no license.",
        ],
    },
}

CAVEATS = [
    "Inspection results are historical snapshots of a single visit, not a live food-safety rating or guarantee.",
    "Violations may be corrected, re-inspected or adjudicated later; grades and scores can change and pending grades are not final outcomes.",
    "Only supported cities are covered (nyc and chicago); no data is available here for other jurisdictions.",
    "Non-outcome inspection results (for example No Entry or Not Ready in Chicago) do not indicate food-safety problems.",
    "Chicago has no structured critical flag; severity labels are inferred from violation text and may be missing on older records.",
]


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
                raise StoreError("upstream response exceeded the size limit", reason="too_large")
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


def _clip(value: Any, limit: int = 400) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _clean(value: Any) -> str | None:
    text = " ".join(str(value or "").split())
    return text or None


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _float_or_none(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _date_only(value: Any) -> str | None:
    text = str(value or "").strip()
    match = re.match(r"^(\d{4}-\d{2}-\d{2})", text)
    return match.group(1) if match else None


def _city(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text not in CITY_CONFIG:
        raise StoreError("unsupported city; city must be 'nyc' or 'chicago'", reason="invalid_arguments")
    return text


def _validated_order(value: Any) -> str:
    order = str(value or "").strip()
    if order not in ALLOWED_ORDERS:
        raise StoreError("unsupported sort order", reason="invalid_arguments")
    return order


def _limit(value: Any, default: int, maximum: int, name: str = "limit") -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise StoreError(f"{name} must be an integer", reason="invalid_arguments")
    if isinstance(value, int):
        number = value
    else:
        text = str(value).strip()
        if not re.fullmatch(r"[0-9]+", text):
            raise StoreError(f"{name} must be an integer", reason="invalid_arguments")
        number = int(text)
    if number < 1 or number > maximum:
        raise StoreError(f"{name} must be between 1 and {maximum}", reason="invalid_arguments")
    return number


def _normalize_query(raw: Any) -> str:
    if raw is None:
        raise StoreError("query must not be empty", reason="invalid_arguments")
    text = " ".join(str(raw).split())
    if not text:
        raise StoreError("query must not be empty", reason="invalid_arguments")
    if len(text) > MAX_QUERY_CHARS:
        raise StoreError(f"query is too long (max {MAX_QUERY_CHARS} characters)", reason="invalid_arguments")
    if any(ord(ch) < 32 or ch in "%_\\" for ch in text):
        raise StoreError("query may not contain control characters or %, _ or \\ wildcards", reason="invalid_arguments")
    return text


def _soql_literal(text: str) -> str:
    """Escape a value for a single-quoted SoQL string literal."""
    return text.replace("'", "''")


def _nyc_id(value: Any) -> str:
    text = str(value or "").strip()
    if not re.fullmatch(r"[0-9]{1,12}", text):
        raise StoreError("NYC id must be the numeric CAMIS id (digits only)", reason="invalid_arguments")
    return text


def _chicago_id(value: Any) -> str:
    text = str(value or "").strip()
    if not re.fullmatch(r"[0-9]{1,12}", text):
        raise StoreError("Chicago id must be the numeric license number (digits only)", reason="invalid_arguments")
    return text


def _nyc_address(row: Mapping[str, Any]) -> str | None:
    head = " ".join(part for part in (_clean(row.get("building")) or "", _clean(row.get("street")) or "") if part)
    borough = _clean(row.get("boro"))
    state_zip = " ".join(part for part in ("NY", _clean(row.get("zipcode")) or "") if part)
    tail = ", ".join(part for part in (borough, state_zip) if part)
    return ", ".join(part for part in (head, tail) if part) or None


def _chicago_address(row: Mapping[str, Any]) -> str | None:
    street = _clean(row.get("address"))
    city = _clean(row.get("city"))
    state = _clean(row.get("state"))
    zipcode = _clean(row.get("zip"))
    state_zip = " ".join(part for part in (state, zipcode) if part)
    tail = ", ".join(part for part in (city, state_zip) if part)
    return ", ".join(part for part in (street, tail) if part) or None


def _nyc_coords(row: Mapping[str, Any]) -> tuple[float | None, float | None]:
    lat = _float_or_none(row.get("latitude"))
    lon = _float_or_none(row.get("longitude"))
    if lat is None or lon is None:
        location = row.get("location")
        if isinstance(location, dict):
            coords = location.get("coordinates")
            if isinstance(coords, (list, tuple)) and len(coords) == 2:
                lon = lon if lon is not None else _float_or_none(coords[0])
                lat = lat if lat is not None else _float_or_none(coords[1])
    if lat is None or lon is None or not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None, None
    return lat, lon


def _chicago_coords(row: Mapping[str, Any]) -> tuple[float | None, float | None]:
    lat = _float_or_none(row.get("latitude"))
    lon = _float_or_none(row.get("longitude"))
    if lat is None or lon is None:
        location = row.get("location")
        if isinstance(location, dict):
            lat = lat if lat is not None else _float_or_none(location.get("latitude"))
            lon = lon if lon is not None else _float_or_none(location.get("longitude"))
    if lat is None or lon is None or not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None, None
    return lat, lon


def _nyc_grade(row: Mapping[str, Any]) -> str | None:
    return str(row.get("grade") or "").strip().upper() or None


def _nyc_violation(row: Mapping[str, Any]) -> dict[str, Any] | None:
    code = _clean(row.get("violation_code"))
    description = _clean(row.get("violation_description"))
    if code is None and description is None:
        return None
    flag = str(row.get("critical_flag") or "").strip().lower()
    critical = True if flag == "critical" else False if flag == "not critical" else None
    return {
        "code": code,
        "description": _clip(description, MAX_VIOLATION_DESCRIPTION) if description else None,
        "critical": critical,
    }


def _chicago_violations(text: Any) -> list[dict[str, Any]]:
    raw = str(text or "").strip()
    if not raw:
        return []
    entries: list[dict[str, Any]] = []
    for part in re.split(r"\s+\|\s+", raw):
        part = part.strip()
        if not part:
            continue
        match = re.match(r"^(\d{1,3})\.\s*(.+)$", part, re.S)
        code = match.group(1) if match else None
        description = (match.group(2) if match else part).strip()
        upper = description.upper()
        classification = None
        critical = None
        if "PRIORITY FOUNDATION VIOLATION" in upper:
            classification, critical = "priority_foundation", False
        elif "PRIORITY VIOLATION" in upper:
            classification, critical = "priority", True
        elif "CORE VIOLATION" in upper:
            classification, critical = "core", False
        entry: dict[str, Any] = {
            "code": code,
            "description": _clip(description, MAX_VIOLATION_DESCRIPTION),
            "critical": critical,
        }
        if classification:
            entry["classification"] = classification
        entries.append(entry)
    return entries


def _critical_from_violations(violations: list[dict[str, Any]]) -> bool | None:
    flags = [v.get("critical") for v in violations if v.get("critical") is not None]
    if any(flag is True for flag in flags):
        return True
    if flags:
        return False
    return None


class DiningStore:
    """Read-only client for the NYC and Chicago open inspection datasets."""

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
        if not math.isfinite(value):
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
        return int(status), {str(k).lower(): str(v) for k, v in dict(resp_headers or {}).items()}, bytes(raw)

    def _get_json(self, url: str) -> Any:
        status, _headers, raw = self._request(url)
        if status >= 300:
            reason = {
                400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
                422: "bad_request", 429: "rate_limit",
            }.get(status, "upstream")
            raise StoreError(f"upstream returned HTTP {status}", reason=reason, status=status)
        if len(raw) > MAX_BODY_BYTES:
            raise StoreError("upstream response exceeded the size limit", reason="too_large")
        try:
            return json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            raise StoreError("upstream returned invalid JSON", reason="bad_response") from None

    def _now_iso(self) -> str:
        return datetime.fromtimestamp(float(self._clock()), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _query(self, city: str, *, where: str | None = None, order: str = ORDER_LATEST,
               limit: int = 1) -> list[dict[str, Any]]:
        """Run one allowlisted Socrata query against a fixed city base URL."""
        config = CITY_CONFIG[city]
        params: dict[str, str] = {
            "$order": _validated_order(order),
            "$limit": str(_limit(limit, 1, 50000)),
        }
        if where:
            params["$where"] = where
        url = f"{config['base_url']}?{urllib.parse.urlencode(params)}"
        data = self._get_json(url)
        if isinstance(data, dict):
            message = data.get("message") or data.get("error") or "unexpected error object"
            raise StoreError(f"upstream returned an error: {_clip(message, 200)}", reason="bad_request")
        if not isinstance(data, list):
            raise StoreError("upstream returned an unexpected response", reason="bad_response")
        return [row for row in data if isinstance(row, dict)]

    # ── NYC normalization ──────────────────────────────────────────────────────

    def _nyc_matches(self, row: Mapping[str, Any], query: str) -> bool:
        needle = query.casefold()
        candidates = [str(row.get(key) or "") for key in ("dba", "street")]
        head = " ".join(
            part for part in (str(row.get("building") or "").strip(), str(row.get("street") or "").strip()) if part
        )
        if head:
            candidates.append(head)
        return any(needle in text.casefold() for text in candidates if text)

    def _nyc_item(self, row: Mapping[str, Any], date: str, violations: list[dict[str, Any]]) -> dict[str, Any]:
        lat, lon = _nyc_coords(row)
        camis = _clean(row.get("camis"))
        return {
            "city": "nyc",
            "id": camis,
            "name": _clean(row.get("dba")),
            "address": _nyc_address(row),
            "cuisine": _clean(row.get("cuisine_description")),
            "facility_type": None,
            "inspection_date": date,
            "inspection_type": _clean(row.get("inspection_type")),
            "result": _clean(row.get("action")),
            "grade": _nyc_grade(row),
            "score": _int_or_none(row.get("score")),
            "critical": _critical_from_violations(violations),
            "violation_count": len(violations),
            "latitude": lat,
            "longitude": lon,
            "url": f"{NYC_BASE}?{urllib.parse.urlencode({'camis': camis})}" if camis else NYC_PAGE,
        }

    def _nyc_latest(
        self,
        rows: list[dict[str, Any]],
        *,
        filter_text: str | None = None,
        limit: int = DEFAULT_LIMIT,
        fetch_cap: int = 1000,
    ) -> tuple[list[dict[str, Any]], bool, bool, int]:
        """Collapse violation rows to one latest-inspection summary per CAMIS."""
        dates = sorted({day for day in (_date_only(r.get("inspection_date")) for r in rows) if day})
        raw_truncated = len(rows) >= fetch_cap
        boundary = dates[0] if raw_truncated and dates else None
        per_camis: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for row in rows:
            camis = _clean(row.get("camis"))
            date = _date_only(row.get("inspection_date"))
            if not camis or not date:
                continue
            entry = per_camis.get(camis)
            if entry is None:
                entry = {"latest_date": date, "rows": []}
                per_camis[camis] = entry
                order.append(camis)
            if date == entry["latest_date"]:
                entry["rows"].append(row)
        items: list[dict[str, Any]] = []
        for camis in order:
            entry = per_camis[camis]
            rows_for = entry["rows"]
            meta_row = rows_for[0]
            if filter_text and not self._nyc_matches(meta_row, filter_text):
                continue
            violations = [v for v in (_nyc_violation(r) for r in rows_for) if v is not None]
            item = self._nyc_item(meta_row, entry["latest_date"], violations)
            if boundary and entry["latest_date"] == boundary:
                item["partial"] = True
            items.append(item)
        total = len(items)
        return items[:limit], total > limit or raw_truncated, raw_truncated, total

    def _nyc_detail(self, ident: Any, limit: int) -> dict[str, Any]:
        camis = _nyc_id(ident)
        where = f"camis='{_soql_literal(camis)}' AND inspection_date IS NOT NULL"
        cap = min(1000, max(120, limit * 40))
        rows = self._query("nyc", where=where, limit=cap)
        if not rows:
            raise StoreError(f"no NYC inspections found for camis {camis}", reason="not_found")
        raw_truncated = len(rows) >= cap
        dates = [day for day in (_date_only(r.get("inspection_date")) for r in rows) if day]
        oldest_date = min(dates) if dates else None
        groups: list[dict[str, Any]] = []
        index: dict[tuple[Any, ...], dict[str, Any]] = {}
        for row in rows:
            date = _date_only(row.get("inspection_date"))
            if not date:
                continue
            grade = _nyc_grade(row)
            score = _int_or_none(row.get("score"))
            key = (
                date, _clean(row.get("inspection_type")), _clean(row.get("action")),
                score, grade, _date_only(row.get("grade_date")),
            )
            group = index.get(key)
            if group is None:
                group = {
                    "date": date,
                    "type": _clean(row.get("inspection_type")),
                    "result": _clean(row.get("action")),
                    "grade": grade,
                    "grade_date": _date_only(row.get("grade_date")),
                    "score": score,
                    "violations": [],
                    "_seen": set(),
                }
                index[key] = group
                groups.append(group)
            violation = _nyc_violation(row)
            if violation is not None:
                vkey = (violation.get("code"), violation.get("description"))
                if vkey not in group["_seen"]:
                    group["_seen"].add(vkey)
                    group["violations"].append(violation)
        inspections: list[dict[str, Any]] = []
        for group in groups:
            group.pop("_seen", None)
            violations = group["violations"]
            total = len(violations)
            group["violations"] = violations[:MAX_VIOLATIONS_PER_INSPECTION]
            group["violation_count"] = total
            group["violations_truncated"] = total > MAX_VIOLATIONS_PER_INSPECTION
            group["critical_violations"] = sum(1 for v in violations if v.get("critical") is True)
            if raw_truncated and oldest_date and group["date"] == oldest_date:
                group["partial"] = True
            inspections.append(group)
        total_inspections = len(inspections)
        inspections = inspections[:limit]
        meta = rows[0]
        lat, lon = _nyc_coords(meta)
        result: dict[str, Any] = {
            "ok": True,
            "city": "nyc",
            "id": camis,
            "name": _clean(meta.get("dba")),
            "address": _nyc_address(meta),
            "borough": _clean(meta.get("boro")),
            "zipcode": _clean(meta.get("zipcode")),
            "cuisine": _clean(meta.get("cuisine_description")),
            "facility_type": None,
            "latitude": lat,
            "longitude": lon,
            "url": f"{NYC_BASE}?{urllib.parse.urlencode({'camis': camis})}",
            "inspections": inspections,
            "count": len(inspections),
            "matched": total_inspections,
            "truncated": total_inspections > limit or raw_truncated,
            "source": CITY_CONFIG["nyc"]["dataset"],
            "source_url": NYC_PAGE,
            "fetched_at": self._now_iso(),
            "notes": [
                "NYC rows are grouped into inspections by date, type, action, score, grade and grade_date; violations are deduplicated.",
                "critical_flag 'Critical' becomes critical=true, 'Not Critical' false, other values null.",
                "Inspection data are historical snapshots; grades and scores can change after adjudication.",
            ],
        }
        if any(item.get("partial") for item in inspections):
            result["notes"].append(
                "One or more oldest inspections may have partial violation lists (partial=true) because the fetch cap was reached."
            )
        return result

    # ── Chicago normalization ──────────────────────────────────────────────────

    def _chicago_matches(self, row: Mapping[str, Any], query: str) -> bool:
        needle = query.casefold()
        candidates = [str(row.get(key) or "") for key in ("dba_name", "aka_name", "address")]
        return any(needle in text.casefold() for text in candidates if text)

    def _chicago_item(self, row: Mapping[str, Any], date: str, violations: list[dict[str, Any]]) -> dict[str, Any]:
        lat, lon = _chicago_coords(row)
        license_number = _clean(row.get("license_"))
        return {
            "city": "chicago",
            "id": license_number,
            "name": _clean(row.get("dba_name")) or _clean(row.get("aka_name")),
            "aka_name": _clean(row.get("aka_name")),
            "address": _chicago_address(row),
            "cuisine": None,
            "facility_type": _clean(row.get("facility_type")),
            "risk": _clean(row.get("risk")),
            "inspection_date": date,
            "inspection_type": _clean(row.get("inspection_type")),
            "result": _clean(row.get("results")),
            "grade": None,
            "score": None,
            "critical": _critical_from_violations(violations),
            "violation_count": len(violations),
            "latitude": lat,
            "longitude": lon,
            "url": f"{CHICAGO_BASE}?{urllib.parse.urlencode({'license_': license_number})}" if license_number else CHICAGO_PAGE,
        }

    def _chicago_latest(
        self,
        rows: list[dict[str, Any]],
        *,
        filter_text: str | None = None,
        limit: int = DEFAULT_LIMIT,
        fetch_cap: int = 500,
    ) -> tuple[list[dict[str, Any]], bool, bool, int]:
        """One latest inspection summary per license (or establishment fallback key)."""
        seen: set[str] = set()
        items: list[dict[str, Any]] = []
        for row in rows:
            date = _date_only(row.get("inspection_date"))
            if not date:
                continue
            license_number = _clean(row.get("license_"))
            key = license_number or "|".join(
                part or "" for part in (_clean(row.get("dba_name")), _clean(row.get("address")), _clean(row.get("inspection_id")))
            )
            if key in seen:
                continue
            if filter_text and not self._chicago_matches(row, filter_text):
                continue
            seen.add(key)
            violations = _chicago_violations(row.get("violations"))
            items.append(self._chicago_item(row, date, violations))
        total = len(items)
        raw_truncated = len(rows) >= fetch_cap
        return items[:limit], total > limit or raw_truncated, raw_truncated, total

    def _chicago_detail(self, ident: Any, limit: int) -> dict[str, Any]:
        license_number = _chicago_id(ident)
        where = f"license_='{_soql_literal(license_number)}' AND inspection_date IS NOT NULL"
        rows = self._query("chicago", where=where, limit=limit + 1)
        if not rows:
            raise StoreError(f"no Chicago inspections found for license {license_number}", reason="not_found")
        raw_truncated = len(rows) > limit
        rows = rows[:limit]
        inspections: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for row in rows:
            date = _date_only(row.get("inspection_date"))
            if not date:
                continue
            inspection_id = _clean(row.get("inspection_id"))
            if inspection_id and inspection_id in seen_ids:
                continue
            if inspection_id:
                seen_ids.add(inspection_id)
            violations = _chicago_violations(row.get("violations"))
            total = len(violations)
            inspections.append({
                "inspection_id": inspection_id,
                "date": date,
                "type": _clean(row.get("inspection_type")),
                "result": _clean(row.get("results")),
                "grade": None,
                "score": None,
                "critical": _critical_from_violations(violations),
                "critical_violations": sum(1 for v in violations if v.get("critical") is True),
                "violation_count": total,
                "violations_truncated": total > MAX_VIOLATIONS_PER_INSPECTION,
                "violations": violations[:MAX_VIOLATIONS_PER_INSPECTION],
            })
        meta = rows[0]
        lat, lon = _chicago_coords(meta)
        resolved_id = _clean(meta.get("license_")) or license_number
        result: dict[str, Any] = {
            "ok": True,
            "city": "chicago",
            "id": resolved_id,
            "name": _clean(meta.get("dba_name")) or _clean(meta.get("aka_name")),
            "aka_name": _clean(meta.get("aka_name")),
            "address": _chicago_address(meta),
            "facility_type": _clean(meta.get("facility_type")),
            "risk": _clean(meta.get("risk")),
            "cuisine": None,
            "latitude": lat,
            "longitude": lon,
            "url": f"{CHICAGO_BASE}?{urllib.parse.urlencode({'license_': resolved_id})}",
            "inspections": inspections,
            "count": len(inspections),
            "truncated": raw_truncated,
            "source": CITY_CONFIG["chicago"]["dataset"],
            "source_url": CHICAGO_PAGE,
            "fetched_at": self._now_iso(),
            "notes": [
                "Chicago violations are parsed from the ' | '-separated numbered text; descriptions are capped at 800 characters.",
                "Chicago has no structured critical flag: critical=true for PRIORITY VIOLATION markers, false for PRIORITY FOUNDATION or CORE markers, null when unmarked.",
                "Inspection data are historical snapshots; non-outcome results such as No Entry or Not Ready are not food-safety findings.",
            ],
        }
        if raw_truncated:
            result["notes"].append("Older inspections exist beyond the returned limit (truncated=true).")
        return result

    # ── public operations ──────────────────────────────────────────────────────

    def search(self, city: Any, query: Any, limit: Any = None) -> dict[str, Any]:
        city_code = _city(city)
        text = _normalize_query(query)
        lim = _limit(limit, DEFAULT_LIMIT, MAX_LIMIT)
        literal = _soql_literal(text)
        if city_code == "nyc":
            where = (
                f"(upper(dba) LIKE upper('%{literal}%') OR upper(street) LIKE upper('%{literal}%') "
                f"OR upper(building || ' ' || street) LIKE upper('%{literal}%')) "
                "AND inspection_date IS NOT NULL"
            )
            cap = min(1000, max(150, lim * 15))
            rows = self._query(city_code, where=where, limit=cap)
            items, truncated, raw_truncated, matched = self._nyc_latest(
                rows, filter_text=text, limit=lim, fetch_cap=cap
            )
        else:
            where = (
                f"(upper(dba_name) LIKE upper('%{literal}%') OR upper(aka_name) LIKE upper('%{literal}%') "
                f"OR upper(address) LIKE upper('%{literal}%')) AND inspection_date IS NOT NULL"
            )
            cap = min(500, max(50, lim * 5))
            rows = self._query(city_code, where=where, limit=cap)
            items, truncated, raw_truncated, matched = self._chicago_latest(
                rows, filter_text=text, limit=lim, fetch_cap=cap
            )
        config = CITY_CONFIG[city_code]
        notes = [
            "Results are grouped to one summary per establishment (latest inspection), ordered by inspection_date descending.",
            "matched counts matching establishments in the fetched window before the limit; truncated is true when more matches may exist.",
            "Inspection data are historical snapshots; verify current status and grades with the city health department.",
        ]
        if raw_truncated:
            notes.append("Rows on the oldest fetched date may have partial violation counts (partial=true).")
        return {
            "ok": True,
            "city": city_code,
            "query": text,
            "count": len(items),
            "matched": matched,
            "limit": lim,
            "truncated": truncated,
            "results": items,
            "source": config["dataset"],
            "source_url": config["page_url"],
            "fetched_at": self._now_iso(),
            "notes": notes,
        }

    def detail(self, city: Any, ident: Any, limit: Any = None) -> dict[str, Any]:
        city_code = _city(city)
        lim = _limit(limit, DEFAULT_DETAIL_LIMIT, MAX_DETAIL_LIMIT)
        if city_code == "nyc":
            return self._nyc_detail(ident, lim)
        return self._chicago_detail(ident, lim)

    def recent(self, city: Any, limit: Any = None) -> dict[str, Any]:
        city_code = _city(city)
        lim = _limit(limit, DEFAULT_LIMIT, MAX_LIMIT)
        if city_code == "nyc":
            cap = min(1000, max(60, lim * 15))
            rows = self._query(city_code, where="inspection_date IS NOT NULL", limit=cap)
            items, truncated, raw_truncated, matched = self._nyc_latest(rows, limit=lim, fetch_cap=cap)
        else:
            cap = min(500, max(50, lim * 5))
            rows = self._query(city_code, where="inspection_date IS NOT NULL", limit=cap)
            items, truncated, raw_truncated, matched = self._chicago_latest(rows, limit=lim, fetch_cap=cap)
        config = CITY_CONFIG[city_code]
        notes = [
            "Results are grouped to one summary per establishment (latest inspection), ordered by inspection_date descending.",
            "matched counts establishments in the fetched window before the limit; truncated is true when more may exist.",
            "Inspection data are historical snapshots; verify current status and grades with the city health department.",
        ]
        if raw_truncated:
            notes.append("Rows on the oldest fetched date may have partial violation counts (partial=true).")
        return {
            "ok": True,
            "city": city_code,
            "count": len(items),
            "matched": matched,
            "limit": lim,
            "truncated": truncated,
            "results": items,
            "source": config["dataset"],
            "source_url": config["page_url"],
            "fetched_at": self._now_iso(),
            "notes": notes,
        }

    def status(self, probe: bool = False) -> dict[str, Any]:
        sources: dict[str, Any] = {}
        for city_code, config in CITY_CONFIG.items():
            sources[city_code] = {
                "label": config["label"],
                "agency": config["agency"],
                "dataset": config["dataset"],
                "dataset_id": config["dataset_id"],
                "base_url": config["base_url"],
                "page_url": config["page_url"],
                "verified": config["verified_live"],
                "verified_on": config["verified_on"],
                "latest_inspection_date_observed": config["latest_inspection_date_observed"],
                "fields": list(config["fields"]),
                "update_lag": config["update_lag"],
                "notes": list(config["notes"]),
            }
        result: dict[str, Any] = {
            "ok": True,
            "plugin": "dining-inspections",
            "version": "0.1.0",
            "keyless": True,
            "sources": sources,
            "tools": ["dining_status", "dining_search", "dining_detail", "dining_recent"],
            "settings": {"timeout_seconds": self._timeout},
            "caveats": list(CAVEATS),
            "notes": [
                "Verified live 2027-01-02: both Socrata endpoints returned HTTP 200; latest inspection dates observed were NYC 2026-12-30 and Chicago 2026-12-31.",
                "Read-only public open data; no API key is required.",
            ],
        }
        if probe:
            probes: dict[str, Any] = {}
            for city_code in ("nyc", "chicago"):
                try:
                    rows = self._query(city_code, where="inspection_date IS NOT NULL", limit=1)
                    latest = _date_only(rows[0].get("inspection_date")) if rows else None
                    probes[city_code] = {"reachable": True, "latest_inspection_date": latest}
                except StoreError as exc:
                    probes[city_code] = {"reachable": False, "error": str(exc), "reason": exc.reason}
            result["probe"] = probes
        return result
