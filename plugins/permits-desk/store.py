"""Municipal building permit search via NYC and Chicago open data (Socrata, keyless).

Production HTTP uses stdlib ``urllib`` only: HTTPS, a descriptive User-Agent, a
per-request timeout and an 8 MiB response cap. Tests inject a fake ``fetcher(url,
headers)`` returning decoded JSON or monkeypatch ``urllib.request.urlopen``.

Live probes on 2027-01-02 verified the datasets and their real column names:

* **NYC DOB Job Application Filings**, Socrata ``ic3t-wcy2`` at
  ``https://data.cityofnewyork.us/resource/ic3t-wcy2.json``. The real columns differ
  from some published docs: ``job__`` (job number), ``job_s1_no``, ``doc__``,
  ``borough``, ``house__``, ``street_name``, ``zip``, ``job_type``, ``job_status``,
  ``job_status_descrp``, ``latest_action_date``, ``pre__filing_date``,
  ``fully_permitted``, ``initial_cost``, ``job_description``, ``applicant_s_first_name``,
  ``applicant_s_last_name``, ``applicant_professional_title``,
  ``owner_s_business_name``, ``gis_latitude``/``gis_longitude``, ``dobrundate``.
  There is no ``pre_filing_date``, ``zip_code`` or ``applicant_business_name``.
  ``pre__filing_date`` and ``latest_action_date`` are TEXT in M/D/YYYY form (mixed
  zero-padding, e.g. ``9/9/2020`` and ``12/31/2026``), so Socrata cannot compare or
  sort them chronologically; ``dobrundate`` is a load/batch date (2.28M of 3.09M rows
  shared 2027-01-01), not a filing date. The dataset has ~3.09M rows, excludes DOB
  NOW filings (separate dataset ``w9ak-ipjd``), and duplicate rows were observed for
  the same job/doc. The plugin therefore builds month LIKE patterns covering the
  requested window, parses dates client-side, filters, deduplicates and sorts, capped
  to 500 fetched rows.
* **Chicago Building Permits**, Socrata ``ydr8-5enu`` at
  ``https://data.cityofchicago.org/resource/ydr8-5enu.json``. Columns: ``id``
  (record id e.g. ``N3013000``), ``permit_`` (permit number e.g. ``B200520841``),
  ``permit_type``, ``permit_status``, ``permit_milestone``, ``application_start_date``,
  ``issue_date``, ``street_number``, ``street_direction``, ``street_name``,
  ``work_type``, ``work_description``, ``reported_cost``, ``community_area``, ``ward``,
  ``latitude``, ``longitude``, and contact slots ``contact_1_type``/``contact_1_name``
  through ``contact_15_type``/``contact_15_name`` (OWNER, WEB APPLICANT, REGISTERED
  DESIGN PROFESSIONAL, GENERAL CONTRACTOR, ...). There is no single ``description``,
  ``estimated_cost``, ``issued_date`` or ``contractor_name`` column. Dates are ISO
  calendar timestamps; ``$order=issue_date DESC`` and ``issue_date >= '...'`` work.
  Coverage is permits issued 2006 to present, excluding permits voided or revoked
  after issuance. ``$q=`` full-text search works with a date filter, but a phrase
  search across all history timed out at 60 s.

These are public records, not zoning or legal advice. Statuses, dates and contacts may
lag or be amended; a permit is not proof of active, compliant or completed work.
"""
from __future__ import annotations

import gzip
import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from typing import Any, Callable, Mapping

VERSION = "0.1.0"
USER_AGENT = "Eva Permits Desk/0.1 (contact@example.invalid)"
VERIFIED_ON = "2027-01-02"

NYC_BASE = "https://data.cityofnewyork.us/resource/ic3t-wcy2.json"
NYC_PAGE = "https://data.cityofnewyork.us/Housing-Development/DOB-Job-Application-Filings/ic3t-wcy2"
CHI_BASE = "https://data.cityofchicago.org/resource/ydr8-5enu.json"
CHI_PAGE = "https://data.cityofchicago.org/Buildings/Building-Permits/ydr8-5enu"

MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_LIMIT = 25
DEFAULT_LIMIT = 10
DEFAULT_SINCE_DAYS = 30
MAX_SINCE_DAYS = 365
MAX_QUERY_CHARS = 120
MAX_ID_CHARS = 64
MAX_FETCH_ROWS = 500
DESCRIPTION_SHORT_MAX = 240

CITIES = ("nyc", "chicago")
NYC_BOROUGHS = ("BRONX", "BROOKLYN", "MANHATTAN", "QUEENS", "STATEN ISLAND")
BOROUGH_ALIASES = {
    "BRONX": "BRONX",
    "BX": "BRONX",
    "BROOKLYN": "BROOKLYN",
    "BK": "BROOKLYN",
    "MANHATTAN": "MANHATTAN",
    "NEW YORK": "MANHATTAN",
    "NY": "MANHATTAN",
    "QUEENS": "QUEENS",
    "QN": "QUEENS",
    "STATEN ISLAND": "STATEN ISLAND",
    "SI": "STATEN ISLAND",
}

STREET_SUFFIXES = frozenset(
    {
        "ST", "STREET", "AVE", "AVENUE", "AV", "RD", "ROAD", "BLVD", "BOULEVARD",
        "LN", "LANE", "DR", "DRIVE", "PL", "PLACE", "CT", "COURT", "WAY", "PKWY",
        "PARKWAY", "TER", "TERRACE", "HWY", "HIGHWAY", "SQ", "SQUARE", "LOOP",
        "EXPY", "EXPRESSWAY", "TURNPIKE", "TPKE",
    }
)

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 15,
    "default_search_limit": DEFAULT_LIMIT,
    "default_since_days": DEFAULT_SINCE_DAYS,
}

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
ISO_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")

NYC_SEARCH_SELECT = ",".join(
    [
        "job_s1_no", "job__", "doc__", "borough", "house__", "street_name", "zip",
        "block", "lot", "bin__", "job_type", "job_status", "job_status_descrp",
        "latest_action_date", "pre__filing_date", "fully_permitted", "signoff_date",
        "initial_cost", "job_description", "applicant_s_first_name",
        "applicant_s_last_name", "applicant_professional_title",
        "applicant_license__", "owner_s_business_name", "owner_s_first_name",
        "owner_s_last_name", "gis_latitude", "gis_longitude", "community___board",
        "landmarked", "building_class", "existing_dwelling_units",
        "proposed_dwelling_units", "total_construction_floor_area",
    ]
)

CHI_SEARCH_SELECT = ",".join(
    [
        "id", "permit_", "permit_status", "permit_milestone", "permit_type",
        "review_type", "application_start_date", "issue_date", "street_number",
        "street_direction", "street_name", "work_type", "work_description",
        "reported_cost", "community_area", "ward", "latitude", "longitude",
    ]
    + [
        field
        for i in range(1, 16)
        for field in (f"contact_{i}_type", f"contact_{i}_name")
    ]
)

Fetcher = Callable[[str, dict[str, str]], Any]


class PermitsError(RuntimeError):
    """An expected failure surfaced to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# -- helpers -----------------------------------------------------------------


def _today() -> date:
    """Current UTC date; module-level so tests can monkeypatch it."""
    return datetime.now(UTC).date()


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    lines = [" ".join(line.split()) for line in text.split("\n")]
    text = "\n".join(lines).strip()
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
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _int_or_none(value: Any) -> int | None:
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _money(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip().replace("$", "").replace(",", "")
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    else:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
    if not math.isfinite(number):
        return None
    return round(number, 2)


def _coord(value: Any, kind: str) -> float | None:
    number = _num(value)
    if number is None:
        return None
    number = float(number)
    if kind == "lat" and not (-90.0 <= number <= 90.0):
        return None
    if kind == "lon" and not (-180.0 <= number <= 180.0):
        return None
    return number


def _clip(value: Any, limit: int = DESCRIPTION_SHORT_MAX) -> str | None:
    text = _clean(value)
    if not text:
        return None
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _soql_literal(value: Any) -> str:
    """Quote a string literal for SoQL (single quotes doubled)."""
    return "'" + str(value).replace("'", "''") + "'"


def _calendar_date(value: Any) -> date | None:
    text = _clean(value)
    if not text:
        return None
    match = ISO_DATE_RE.match(text)
    if match:
        try:
            return date.fromisoformat(match.group(1))
        except ValueError:
            return None
    try:
        return datetime.strptime(text, "%m/%d/%Y").date()
    except ValueError:
        return None


def _iso(value: Any) -> str | None:
    parsed = _calendar_date(value)
    return parsed.isoformat() if parsed else None


def _month_patterns(start: date, end: date) -> list[str]:
    """SoQL LIKE patterns (MM/%/YYYY and M/%/YYYY) covering start..end months."""
    patterns: list[str] = []
    seen: set[str] = set()
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        for pattern in (f"{month:02d}/%/{year}", f"{month}/%/{year}"):
            if pattern not in seen:
                seen.add(pattern)
                patterns.append(pattern)
        if month == 12:
            year, month = year + 1, 1
        else:
            month += 1
    return patterns


def _looks_like_address(query: str) -> bool:
    if any(ch.isdigit() for ch in query):
        return True
    tokens = re.findall(r"[A-Za-z]+", query.upper())
    return any(token in STREET_SUFFIXES for token in tokens)


def _validate_city(city: Any) -> str:
    value = (_clean(city) or "").lower()
    if value not in CITIES:
        raise PermitsError(
            f"city must be one of: {', '.join(CITIES)}.", reason="invalid_city"
        )
    return value


def _normalize_borough(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    key = " ".join(text.upper().split())
    if key in BOROUGH_ALIASES:
        return BOROUGH_ALIASES[key]
    raise PermitsError(
        "borough must be one of: " + ", ".join(NYC_BOROUGHS) + ".", reason="invalid_borough"
    )


def _validate_query(value: Any) -> str | None:
    if value is None:
        return None
    text = _clean(value)
    if not text:
        raise PermitsError("query must not be empty when provided.", reason="invalid_query")
    if len(text) > MAX_QUERY_CHARS:
        raise PermitsError(
            f"query must be at most {MAX_QUERY_CHARS} characters.", reason="invalid_query"
        )
    if CONTROL_RE.search(text) or any(ch in text for ch in "%_\\"):
        raise PermitsError(
            "query must not contain control characters or the wildcards %, _ or \\.",
            reason="invalid_query",
        )
    return text


def _validate_id(value: Any) -> str:
    text = _clean(value) or ""
    if not text or len(text) > MAX_ID_CHARS or not ID_RE.match(text):
        raise PermitsError(
            "id must be 1-64 letters, digits, hyphens or underscores.", reason="invalid_id"
        )
    return text


def _full_name(first: Any, last: Any) -> str | None:
    parts = [_clean(first), _clean(last)]
    return " ".join(part for part in parts if part) or None


# -- normalization -----------------------------------------------------------


def _nyc_people(row: Mapping[str, Any]) -> tuple[str | None, str | None]:
    applicant = _full_name(row.get("applicant_s_first_name"), row.get("applicant_s_last_name"))
    owner = _clean(row.get("owner_s_business_name")) or _full_name(
        row.get("owner_s_first_name"), row.get("owner_s_last_name")
    )
    return applicant, owner


def _nyc_address(row: Mapping[str, Any]) -> str | None:
    house = _clean(row.get("house__"))
    street = _clean(row.get("street_name"))
    base = " ".join(part for part in (house, street) if part) or None
    borough = _clean(row.get("borough"))
    if base and borough:
        return f"{base}, {borough.upper()}"
    return base or borough


def normalize_nyc_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize one NYC DOB Job Application Filings row (actual live column names)."""
    data = dict(row)
    applicant, owner = _nyc_people(data)
    description = _clean_text(data.get("job_description"))
    status = _clean(data.get("job_status_descrp")) or _clean(data.get("job_status"))
    job_number = _clean(data.get("job__"))
    s1_no = _clean(data.get("job_s1_no"))
    return {
        "city": "nyc",
        "id": job_number or s1_no or "",
        "job_number": job_number,
        "job_s1_no": s1_no,
        "doc": _clean(data.get("doc__")),
        "type": _clean(data.get("job_type")),
        "status": status,
        "job_status": _clean(data.get("job_status")),
        "job_status_descrp": _clean(data.get("job_status_descrp")),
        "borough": (_clean(data.get("borough")) or "").upper() or None,
        "address": _nyc_address(data),
        "house": _clean(data.get("house__")),
        "street": _clean(data.get("street_name")),
        "zip": _clean(data.get("zip")),
        "block": _clean(data.get("block")),
        "lot": _clean(data.get("lot")),
        "bin": _clean(data.get("bin__")),
        "bbl": _clean(data.get("bbl")),
        "description": description,
        "description_short": _clip(description),
        "filed_date": _iso(data.get("pre__filing_date")),
        "issue_date": _iso(data.get("fully_permitted")),
        "latest_action_date": _iso(data.get("latest_action_date")),
        "signoff_date": _iso(data.get("signoff_date")),
        "cost": _money(data.get("initial_cost")),
        "applicant": applicant or owner,
        "applicant_name": applicant,
        "applicant_title": _clean(data.get("applicant_professional_title")),
        "applicant_license": _clean(data.get("applicant_license__")),
        "owner": owner,
        "owner_type": _clean(data.get("owner_type")),
        "contractor": None,
        "lat": _coord(data.get("gis_latitude"), "lat"),
        "lon": _coord(data.get("gis_longitude"), "lon"),
        "community_board": _clean(data.get("community___board")),
        "landmarked": _clean(data.get("landmarked")),
        "building_class": _clean(data.get("building_class")),
        "existing_dwelling_units": _int_or_none(data.get("existing_dwelling_units")),
        "proposed_dwelling_units": _int_or_none(data.get("proposed_dwelling_units")),
        "total_construction_floor_area": _num(data.get("total_construction_floor_area")),
        "url": NYC_PAGE,
    }


def _chi_contacts(row: Mapping[str, Any]) -> list[dict[str, str | None]]:
    contacts: list[dict[str, str | None]] = []
    for index in range(1, 16):
        kind = _clean(row.get(f"contact_{index}_type"))
        name = _clean(row.get(f"contact_{index}_name"))
        if kind or name:
            contacts.append({"type": kind, "name": name})
    return contacts


def _chi_people(
    contacts: list[dict[str, str | None]],
) -> tuple[str | None, str | None, str | None]:
    def first(predicate) -> str | None:
        for contact in contacts:
            kind = (contact.get("type") or "").upper()
            name = contact.get("name")
            if name and predicate(kind):
                return name
        return None

    owner = first(lambda kind: kind == "OWNER")
    general = first(lambda kind: "GENERAL CONTRACTOR" in kind)
    contractor = general or first(lambda kind: "CONTRACTOR" in kind)
    applicant = first(lambda kind: "APPLICANT" in kind) or owner
    return owner, contractor, applicant


def _chi_address(row: Mapping[str, Any]) -> str | None:
    parts = [
        _clean(row.get("street_number")),
        _clean(row.get("street_direction")),
        _clean(row.get("street_name")),
    ]
    return " ".join(part for part in parts if part) or None


def normalize_chi_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize one Chicago Building Permits row (actual live column names)."""
    data = dict(row)
    contacts = _chi_contacts(data)
    owner, contractor, applicant = _chi_people(contacts)
    description = _clean_text(data.get("work_description"))
    return {
        "city": "chicago",
        "id": _clean(data.get("id")) or _clean(data.get("permit_")) or "",
        "permit_number": _clean(data.get("permit_")),
        "type": _clean(data.get("permit_type")),
        "status": _clean(data.get("permit_status")),
        "permit_status": _clean(data.get("permit_status")),
        "permit_milestone": _clean(data.get("permit_milestone")),
        "review_type": _clean(data.get("review_type")),
        "borough": None,
        "address": _chi_address(data),
        "house": _clean(data.get("street_number")),
        "street": _clean(data.get("street_name")),
        "street_direction": _clean(data.get("street_direction")),
        "description": description,
        "description_short": _clip(description),
        "work_type": _clean(data.get("work_type")),
        "filed_date": _iso(data.get("application_start_date")),
        "issue_date": _iso(data.get("issue_date")),
        "cost": _money(data.get("reported_cost")),
        "applicant": applicant,
        "owner": owner,
        "contractor": contractor,
        "contacts": contacts,
        "lat": _coord(data.get("latitude"), "lat"),
        "lon": _coord(data.get("longitude"), "lon"),
        "community_area": _int_or_none(data.get("community_area")),
        "ward": _int_or_none(data.get("ward")),
        "url": CHI_PAGE,
    }


def _search_row(full: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "city", "id", "type", "status", "address", "borough", "description_short",
        "filed_date", "issue_date", "cost", "applicant", "contractor", "lat", "lon", "url",
    )
    return {key: full.get(key) for key in keys}


def _nyc_dedupe_key(row: Mapping[str, Any]) -> tuple[str, str, str, str, str]:
    job = _clean(row.get("job__")) or _clean(row.get("job_s1_no")) or ""
    doc = (_clean(row.get("doc__")) or "").lstrip("0") or "0"
    house = _clean(row.get("house__")) or ""
    street = _clean(row.get("street_name")) or ""
    filed = _iso(row.get("pre__filing_date")) or ""
    return (job, doc, house, street, filed)


# -- HTTP --------------------------------------------------------------------


def _decode_json(body: bytes, source: str) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise PermitsError(
                f"{source}: unreadable gzip response", reason="bad_upstream_response"
            ) from exc
    if len(body) > MAX_BODY_BYTES:
        raise PermitsError(f"{source}: response too large", reason="too_large")
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise PermitsError(
            f"{source}: response was not valid JSON", reason="bad_upstream_response"
        ) from exc


def _http_error(source: str, code: int) -> PermitsError:
    code = int(code)
    if code == 400:
        return PermitsError(
            f"{source}: upstream rejected the query (HTTP 400)", reason="bad_request", status=400
        )
    if code == 404:
        return PermitsError(f"{source}: not found (HTTP 404)", reason="not_found", status=404)
    if code == 429:
        return PermitsError(
            f"{source}: rate limited (HTTP 429); retry later or reduce request frequency",
            reason="rate_limit",
            status=429,
        )
    return PermitsError(f"{source}: HTTP {code}", reason="http", status=code)


class PermitsStore:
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
        raw = _num(self._settings.get(key))
        if raw is None or not float(raw).is_integer():
            return default
        return max(low, min(high, int(raw)))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 15, 1, 120))

    def _default_search_limit(self) -> int:
        return self._int_setting("default_search_limit", DEFAULT_LIMIT, 1, MAX_LIMIT)

    def _default_since_days(self) -> int:
        return self._int_setting("default_since_days", DEFAULT_SINCE_DAYS, 1, MAX_SINCE_DAYS)

    def _limit(self, raw: Any) -> int:
        if raw is None:
            return self._default_search_limit()
        value = _int_or_none(raw)
        if value is None:
            raise PermitsError("limit must be an integer", reason="invalid_limit")
        return max(1, min(value, MAX_LIMIT))

    def _since_days(self, raw: Any) -> int:
        if raw is None:
            return self._default_since_days()
        value = _int_or_none(raw)
        if value is None or not (1 <= value <= MAX_SINCE_DAYS):
            raise PermitsError(
                f"since_days must be an integer between 1 and {MAX_SINCE_DAYS}.",
                reason="invalid_since_days",
            )
        return int(value)

    # -- HTTP -----------------------------------------------------------------

    def _fetch_json(self, source: str, url: str) -> Any:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, dict(headers))
            except PermitsError:
                raise
            except urllib.error.HTTPError as exc:
                raise _http_error(source, int(exc.code)) from None
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise PermitsError(
                    f"{source}: request failed ({type(exc).__name__})", reason="network"
                ) from None
            if isinstance(payload, (bytes, bytearray)):
                return _decode_json(bytes(payload), source)
            return payload
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
        except PermitsError:
            raise
        except urllib.error.HTTPError as exc:
            raise _http_error(source, int(exc.code)) from None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise PermitsError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from None
        if len(body) > MAX_BODY_BYTES:
            raise PermitsError(f"{source}: response too large", reason="too_large")
        return _decode_json(body, source)

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "permits-desk",
            "version": VERSION,
            "keyless": True,
            "verified_on": VERIFIED_ON,
            "sources": {
                "nyc": {
                    "name": "NYC DOB Job Application Filings",
                    "agency": "New York City Department of Buildings (DOB)",
                    "dataset": "DOB Job Application Filings",
                    "dataset_id": "ic3t-wcy2",
                    "endpoint": NYC_BASE,
                    "portal_url": NYC_PAGE,
                    "format": "Socrata SODA 2.1 JSON",
                    "coverage": (
                        "Job applications submitted through Borough Offices, eFiling or HUB with "
                        "a Latest Action Date since January 1, 2000 (~3.09M rows on 2027-01-02). "
                        "Excludes jobs submitted through DOB NOW (separate dataset w9ak-ipjd)."
                    ),
                    "update_lag": (
                        "Records are updated in batches; latest pre__filing_date observed was "
                        "2026-12-31 on 2027-01-02. pre__filing_date and latest_action_date are "
                        "text in M/D/YYYY form, so the plugin matches month patterns and then "
                        "parses/filters/sorts client-side; results are a capped sample (<=500 "
                        "fetched rows). Duplicate rows for the same job/doc were observed."
                    ),
                    "latest_filing_date_observed": "2026-12-31",
                    "fields": [
                        "job_s1_no", "job__", "doc__", "borough", "house__", "street_name",
                        "zip", "block", "lot", "bin__", "job_type", "job_status",
                        "job_status_descrp", "latest_action_date", "pre__filing_date",
                        "fully_permitted", "signoff_date", "initial_cost", "job_description",
                        "applicant_s_first_name", "applicant_s_last_name",
                        "applicant_professional_title", "owner_s_business_name",
                        "gis_latitude", "gis_longitude", "community___board",
                    ],
                    "notes": [
                        "Actual live columns use doubled underscores: pre__filing_date, house__, job__, zip (not pre_filing_date, zip_code or applicant_business_name).",
                        "dobrundate is a load/batch calendar date, not the filing date.",
                        "There is no applicant_business_name column; applicant_s_first_name/last_name and applicant_professional_title are separate.",
                    ],
                },
                "chicago": {
                    "name": "Chicago Building Permits",
                    "agency": "City of Chicago Department of Buildings",
                    "dataset": "Building Permits",
                    "dataset_id": "ydr8-5enu",
                    "endpoint": CHI_BASE,
                    "portal_url": CHI_PAGE,
                    "format": "Socrata SODA 2.1 JSON",
                    "coverage": (
                        "Permits issued by the City of Chicago from 2006 to present, excluding "
                        "permits voided or revoked after issuance."
                    ),
                    "update_lag": (
                        "Latest issue_date observed was 2027-01-01 on 2027-01-02. Records can "
                        "be amended after issuance and permit status/milestone can change later."
                    ),
                    "latest_issue_date_observed": "2027-01-01",
                    "fields": [
                        "id", "permit_", "permit_status", "permit_milestone", "permit_type",
                        "application_start_date", "issue_date", "street_number",
                        "street_direction", "street_name", "work_type", "work_description",
                        "reported_cost", "community_area", "ward", "latitude", "longitude",
                        "contact_1_type", "contact_1_name", "contact_4_type", "contact_4_name",
                        "contact_15_type", "contact_15_name",
                    ],
                    "notes": [
                        "Actual live columns are id, permit_, permit_type, permit_status, issue_date, work_description, reported_cost and contact_N_type/contact_N_name (not permit_, description, issued_date, estimated_cost or contractor_name).",
                        "There is no single applicant or contractor column; the plugin derives applicant/owner/contractor from contact slots 1-15.",
                        "address has no zip column; the property address is street_number + street_direction + street_name.",
                    ],
                },
            },
            "limits": {
                "search_limit_max": MAX_LIMIT,
                "default_search_limit": self._default_search_limit(),
                "since_days_max": MAX_SINCE_DAYS,
                "default_since_days": self._default_since_days(),
                "query_max_chars": MAX_QUERY_CHARS,
                "response_bytes_max": MAX_BODY_BYTES,
                "nyc_fetch_cap_rows": MAX_FETCH_ROWS,
                "description_short_max_chars": DESCRIPTION_SHORT_MAX,
            },
            "settings": {
                "request_timeout_seconds": self._timeout(),
                "default_search_limit": self._default_search_limit(),
                "default_since_days": self._default_since_days(),
            },
            "timeout_seconds": self._timeout(),
            "user_agent": USER_AGENT,
            "caveats": [
                "Permit data is a public record of filings and issuances, not zoning, code, title or legal advice; consult the city department and a qualified professional before relying on it.",
                "Records can lag, be amended or be superseded; statuses are upstream snapshots and do not prove work is active, compliant or completed.",
                "NYC ic3t-wcy2 excludes DOB NOW filings (separate dataset w9ak-ipjd) and stores pre__filing_date/latest_action_date as M/D/YYYY text; NYC search results come from a capped fetched sample matched by month and sorted client-side, so they may miss rows in unusually busy windows.",
                "Duplicate NYC rows for the same job/doc were observed and are collapsed by the plugin's dedupe key.",
                "Chicago excludes permits voided or revoked after issuance; applicant/contractor names come from contact slots and may reflect the filer rather than the current party.",
                "Addresses are shown as recorded (no geocoding); coordinates and contacts can be missing or stale.",
                "Only New York City and Chicago are supported; no other municipality is covered.",
            ],
            "notes": [
                "Live probe 2027-01-02: GET https://data.cityofnewyork.us/resource/ic3t-wcy2.json?$limit=2&$order=dobrundate+DESC returned rows with job__, job_s1_no, doc__, borough, house__, street_name, pre__filing_date (text, e.g. '12/31/2026' and older '9/9/2020'), latest_action_date, job_type, job_status, job_status_descrp, initial_cost, applicant_s_first_name/last_name, owner_s_business_name, gis_latitude/longitude.",
                "Live probe 2027-01-02: NYC $where=upper(street_name) LIKE '%BROADWAY%' and month LIKE patterns worked; $order=pre__filing_date DESC is lexicographic because the column is text, and pre_filing_date (one underscore) is rejected by Socrata as no-such-column. Latest pre__filing_date seen was 12/31/2026.",
                "Live probe 2027-01-02: GET https://data.cityofchicago.org/resource/ydr8-5enu.json?$limit=2&$order=issue_date+DESC returned rows with id, permit_, permit_status, permit_milestone, permit_type, issue_date (ISO calendar timestamp, latest 2027-01-01), street_number, street_direction, street_name, work_type, work_description, reported_cost, contact_1..15_type/name, latitude/longitude.",
                "Live probe 2027-01-02: Chicago issue_date >= '2026-12-01T00:00:00.000' and $order=issue_date DESC worked; upper(street_number || ' ' || street_direction || ' ' || street_name) LIKE worked; $q=CLARK with the date filter returned in under a second while an unfiltered multi-word $q timed out at 60 s.",
                "No API key, account, telemetry, subprocesses or local files; requests contact only data.cityofnewyork.us and data.cityofchicago.org over HTTPS.",
            ],
        }

    # -- search ---------------------------------------------------------------

    def _search_nyc(
        self, query: str | None, borough: str | None, since_days: int, limit: int
    ) -> tuple[list[dict[str, Any]], int]:
        today = _today()
        cutoff = today - timedelta(days=since_days)
        patterns = _month_patterns(cutoff, today)
        month_clause = "(" + " OR ".join(
            f"pre__filing_date LIKE {_soql_literal(pattern)}" for pattern in patterns
        ) + ")"
        clauses = [month_clause]
        if borough:
            clauses.append(f"borough={_soql_literal(borough)}")
        params: dict[str, Any] = {
            "$limit": min(MAX_FETCH_ROWS, max(limit * 5, 100)),
            "$order": "pre__filing_date DESC",
            "$select": NYC_SEARCH_SELECT,
        }
        if query:
            if _looks_like_address(query):
                like = _soql_literal(f"%{query.upper()}%")
                clauses.append(
                    f"(upper(house__ || ' ' || street_name) LIKE {like} "
                    f"OR upper(street_name) LIKE {like})"
                )
            else:
                params["$q"] = query
        params["$where"] = " AND ".join(clauses)
        url = f"{NYC_BASE}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("nyc permits", url)
        if not isinstance(payload, list):
            raise PermitsError(
                "nyc permits: unexpected response format", reason="bad_upstream_response"
            )
        results: list[tuple[date, dict[str, Any]]] = []
        seen: set[tuple[str, str, str, str, str]] = set()
        for raw in payload:
            if not isinstance(raw, dict):
                continue
            filed = _calendar_date(raw.get("pre__filing_date"))
            if filed is None or filed < cutoff or filed > today:
                continue
            key = _nyc_dedupe_key(raw)
            if key in seen:
                continue
            seen.add(key)
            results.append((filed, normalize_nyc_row(raw)))
        results.sort(key=lambda pair: pair[0], reverse=True)
        matched = len(results)
        rows_out = [_search_row(full) for _, full in results[:limit]]
        return rows_out, matched

    def _search_chicago(
        self, query: str | None, since_days: int, limit: int
    ) -> tuple[list[dict[str, Any]], int]:
        today = _today()
        cutoff = today - timedelta(days=since_days)
        clauses = [f"issue_date >= {_soql_literal(cutoff.isoformat() + 'T00:00:00.000')}"]
        params: dict[str, Any] = {
            "$limit": limit,
            "$order": "issue_date DESC",
            "$select": CHI_SEARCH_SELECT,
        }
        if query:
            if _looks_like_address(query):
                like = _soql_literal(f"%{query.upper()}%")
                clauses.append(
                    "(upper(street_number || ' ' || street_direction || ' ' || street_name) "
                    f"LIKE {like} OR upper(street_name) LIKE {like} "
                    f"OR upper(permit_) LIKE {like})"
                )
            else:
                params["$q"] = query
        params["$where"] = " AND ".join(clauses)
        url = f"{CHI_BASE}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("chicago permits", url)
        if not isinstance(payload, list):
            raise PermitsError(
                "chicago permits: unexpected response format", reason="bad_upstream_response"
            )
        results: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in payload:
            if not isinstance(raw, dict):
                continue
            issued = _calendar_date(raw.get("issue_date"))
            if issued is not None and issued < cutoff:
                continue
            key = _clean(raw.get("id")) or _clean(raw.get("permit_")) or ""
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            results.append(_search_row(normalize_chi_row(raw)))
        matched = len(results)
        return results[:limit], matched

    def search(
        self,
        city: Any,
        query: Any = None,
        *,
        borough: Any = None,
        since_days: int | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        city_value = _validate_city(city)
        text = _validate_query(query)
        cap = self._limit(limit)
        days = self._since_days(since_days)
        today = _today()
        cutoff = today - timedelta(days=days)
        borough_value: str | None = None
        if city_value == "chicago":
            if _clean(borough) is not None:
                raise PermitsError(
                    "borough is only supported for city='nyc'.", reason="invalid_request"
                )
        else:
            borough_value = _normalize_borough(borough)

        notes: list[str] = []
        if city_value == "nyc":
            rows, matched = self._search_nyc(text, borough_value, days, cap)
            source = "NYC DOB Job Application Filings (Socrata ic3t-wcy2)"
            source_url = NYC_PAGE
            if matched > len(rows):
                notes.append(
                    f"Showing the newest {len(rows)} of {matched} matching rows found in the "
                    f"fetched NYC sample (cap {min(MAX_FETCH_ROWS, max(cap * 5, 100))} rows); "
                    "date window matched by month because pre__filing_date is text."
                )
        else:
            rows, matched = self._search_chicago(text, days, cap)
            source = "Chicago Building Permits (Socrata ydr8-5enu)"
            source_url = CHI_PAGE
            if text and _looks_like_address(text):
                notes.append("Query was matched as an address substring via SoQL LIKE.")
            elif text:
                notes.append("Query was matched with Socrata full-text $q.")

        return {
            "ok": True,
            "plugin": "permits-desk",
            "city": city_value,
            "query": text,
            "borough": borough_value,
            "since_days": days,
            "since_date": cutoff.isoformat(),
            "limit": cap,
            "count": len(rows),
            "matched": matched,
            "returned": len(rows),
            "truncated": matched > len(rows),
            "results": rows,
            "source": source,
            "source_url": source_url,
            "verified_on": VERIFIED_ON,
            "notes": notes,
        }

    # -- detail ---------------------------------------------------------------

    def detail(self, city: Any, raw_id: Any) -> dict[str, Any]:
        city_value = _validate_city(city)
        identifier = _validate_id(raw_id)
        if city_value == "nyc":
            clause = (
                f"job__={_soql_literal(identifier)} OR job_s1_no={_soql_literal(identifier)}"
            )
            params = {"$limit": 5, "$where": clause, "$order": "pre__filing_date DESC"}
            url = f"{NYC_BASE}?{urllib.parse.urlencode(params)}"
            payload = self._fetch_json("nyc permits", url)
            if not isinstance(payload, list):
                raise PermitsError(
                    "nyc permits: unexpected response format", reason="bad_upstream_response"
                )
            rows = [raw for raw in payload if isinstance(raw, dict)]
            if not rows:
                raise PermitsError(
                    f"no NYC job filing found for id {identifier!r}.", reason="not_found"
                )
            normalized = [normalize_nyc_row(raw) for raw in rows]
            seen: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
            unique: list[dict[str, Any]] = []
            for raw, full in zip(rows, normalized):
                key = _nyc_dedupe_key(raw)
                if key in seen:
                    continue
                seen[key] = full
                unique.append(full)
            result = dict(unique[0])
            result.update(
                {
                    "ok": True,
                    "plugin": "permits-desk",
                    "records_matched": len(rows),
                    "duplicate_rows": len(rows) - len(unique),
                    "source": "NYC DOB Job Application Filings (Socrata ic3t-wcy2)",
                    "source_url": NYC_PAGE,
                    "verified_on": VERIFIED_ON,
                }
            )
            if len(rows) > len(unique):
                result["notes"] = [
                    "Duplicate upstream rows for this job/doc were collapsed."
                ]
            return result

        clause = f"id={_soql_literal(identifier)} OR permit_={_soql_literal(identifier)}"
        params = {"$limit": 5, "$where": clause}
        url = f"{CHI_BASE}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("chicago permits", url)
        if not isinstance(payload, list):
            raise PermitsError(
                "chicago permits: unexpected response format", reason="bad_upstream_response"
            )
        rows = [raw for raw in payload if isinstance(raw, dict)]
        if not rows:
            raise PermitsError(
                f"no Chicago permit found for id {identifier!r}.", reason="not_found"
            )
        normalized = [normalize_chi_row(raw) for raw in rows]
        unique: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for full in normalized:
            key = str(full.get("id") or "")
            if key and key in seen_ids:
                continue
            if key:
                seen_ids.add(key)
            unique.append(full)
        result = dict(unique[0])
        result.update(
            {
                "ok": True,
                "plugin": "permits-desk",
                "records_matched": len(rows),
                "duplicate_rows": len(rows) - len(unique),
                "source": "Chicago Building Permits (Socrata ydr8-5enu)",
                "source_url": CHI_PAGE,
                "verified_on": VERIFIED_ON,
            }
        )
        return result

    # -- recent ---------------------------------------------------------------

    def recent(self, city: Any, limit: int | None = None) -> dict[str, Any]:
        city_value = _validate_city(city)
        cap = self._limit(limit)
        notes: list[str] = []
        if city_value == "nyc":
            rows: list[dict[str, Any]] = []
            matched = 0
            days_used = 90
            for days_used in (90, 365):
                rows, matched = self._search_nyc(None, None, days_used, cap)
                if rows:
                    break
            if matched > len(rows):
                notes.append(
                    f"Showing the newest {len(rows)} of {matched} rows in the last "
                    f"{days_used} days of the fetched NYC sample."
                )
            if days_used != 90:
                notes.append("No NYC rows found in the last 90 days; widened to 365 days.")
            source = "NYC DOB Job Application Filings (Socrata ic3t-wcy2)"
            source_url = NYC_PAGE
        else:
            params = {"$limit": cap, "$order": "issue_date DESC", "$select": CHI_SEARCH_SELECT}
            url = f"{CHI_BASE}?{urllib.parse.urlencode(params)}"
            payload = self._fetch_json("chicago permits", url)
            if not isinstance(payload, list):
                raise PermitsError(
                    "chicago permits: unexpected response format", reason="bad_upstream_response"
                )
            rows = []
            seen: set[str] = set()
            for raw in payload:
                if not isinstance(raw, dict):
                    continue
                full = _search_row(normalize_chi_row(raw))
                key = str(full.get("id") or "")
                if key and key in seen:
                    continue
                if key:
                    seen.add(key)
                rows.append(full)
            rows = rows[:cap]
            matched = len(rows)
            source = "Chicago Building Permits (Socrata ydr8-5enu)"
            source_url = CHI_PAGE
        return {
            "ok": True,
            "plugin": "permits-desk",
            "city": city_value,
            "limit": cap,
            "count": len(rows),
            "matched": matched,
            "returned": len(rows),
            "truncated": matched > len(rows),
            "results": rows,
            "source": source,
            "source_url": source_url,
            "verified_on": VERIFIED_ON,
            "notes": notes,
        }


__all__ = [
    "CHI_BASE",
    "CHI_PAGE",
    "CITIES",
    "MAX_LIMIT",
    "MAX_SINCE_DAYS",
    "NYC_BASE",
    "NYC_BOROUGHS",
    "NYC_PAGE",
    "PermitsError",
    "PermitsStore",
    "USER_AGENT",
    "VERIFIED_ON",
    "VERSION",
    "normalize_chi_row",
    "normalize_nyc_row",
]
