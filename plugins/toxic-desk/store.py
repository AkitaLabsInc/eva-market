"""U.S. EPA Envirofacts data for the toxic-desk plugin.

Verified live 2027-01-02:

- ``https://enviro.epa.gov/enviro/efservice/`` answers with HTTP 301 to
  ``https://data.epa.gov/efservice/``.
- The legacy ``efservice`` endpoint exposes ``TRI_FACILITY``, ``TRI_REPORTING_FORM`` and
  ``TRI_RELEASE_QTY`` (JSON lists, 0-based ``rows/S:E``). ``SEMS_ACTIVE_SITES``,
  ``TRI_REPORTING`` and ``TRI_RELEASE`` return HTTP 404
  ``{"error": "... The table is not available."}``; the verified tables behind them are
  ``sems.envirofacts_site``, ``tri.tri_reporting_form`` and ``tri.tri_release_qty`` on the
  documented DMAP-EF REST API.
- ``https://data.epa.gov/dmapservice/`` uses ``program.table`` names, filters written as
  ``/column/operator/value`` (operators: equals, contains, beginsWith, greaterThanEqual...),
  1-based ranges (``/1:N``) and optional joins:

  ``tri.tri_reporting_form/<filters>/join/tri.tri_facility/<filters>/join/tri.tri_release_qty/<filters>/sort/<column>:<dir>/1:N``

  The join order matters: filters apply to the most recently named table, and starting
  from ``tri.tri_facility`` cannot reach ``tri.tri_release_qty`` (no shared column).
- ``TRI_REPORTING_FORM`` has no ``state_abbr`` column. The legacy endpoint silently ignored
  ``TRI_REPORTING_FORM/state_abbr/CA/rows/0:2/JSON`` and returned non-CA rows, so releases
  filter state through the joined ``tri.tri_facility`` table.
- Latest ``reporting_year`` in ``tri.tri_reporting_form`` was 2025 (2024 rows were also
  verified with numeric release totals).
- ``sems.envirofacts_site`` state column is ``fk_ref_state_code`` (not ``state_code`` or
  ``state_abbr``); the site name column is ``name`` (not ``primary_name``).
- TRI stores western longitudes in ``pref_longitude``/``fac_longitude`` as positive numbers
  (e.g. San Jose: pref_latitude 37.411111, pref_longitude 121.957778). Facilities normalize
  to signed decimal degrees (negative west) for US states and PR/VI/AS, while GU/MP stay
  positive.

The store accepts an injected ``fetcher(url, headers)`` returning JSON (or decoded payload)
so offline tests never touch the network.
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
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "EvaToxicDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
VERIFIED_AT = "2027-01-02"
DEFAULT_TIMEOUT = 20
MAX_BODY_BYTES = 6 * 1024 * 1024

DMAP_BASE = "https://data.epa.gov/dmapservice"
EFSERVICE_BASE = "https://data.epa.gov/efservice"
ENVIRO_EFSERVICE = "https://enviro.epa.gov/enviro/efservice/"
DMAP_DOCS = "https://www.epa.gov/enviro/envirofacts-data-service-api"
TRI_OVERVIEW_URL = "https://www.epa.gov/enviro/tri-overview"
TRI_SEARCH_URL = "https://enviro.epa.gov/envirofacts/tri/search"
SEMS_SEARCH_URL = "https://enviro.epa.gov/envirofacts/sems/search"
SUPERFUND_SEARCH_URL = "https://www.epa.gov/superfund/search-superfund-sites-where-you-live"

MAX_ROWS = 25
DEFAULT_ROWS = 15
TRI_MIN_YEAR = 1987
TRI_LATEST_YEAR = 2025

# 50 US states, DC, Puerto Rico, US Virgin Islands, Guam, American Samoa, Northern Mariana
# Islands. All returned non-empty TRI / SEMS rows on 2027-01-02 (unknown codes returned []).
STATE_CODES = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT "
    "NE NV NH NJ NM NY NC ND OH OK OR PA PR RI SC SD TN TX UT VT VA VI WA WV WI WY "
    "AS GU MP".split()
)

DEFAULTS: dict[str, Any] = {"request_timeout_seconds": DEFAULT_TIMEOUT}

CAVEATS = [
    (
        "TRI is self-reported annual data: facilities report releases for a reporting year "
        "(2025 was the latest year present in Envirofacts on 2027-01-02); EPA publishes and "
        "revises updates on a lag and nothing here is real-time."
    ),
    (
        "TRI_FACILITY lists facilities that reported at least once since 1987, including "
        "closed facilities (closed=true / fac_closed_ind=1). A listed facility is not proof "
        "that it currently operates or releases chemicals."
    ),
    (
        "Release totals are annual on-site releases reported by the facility for one medium "
        "(air, water, land, underground injection or RCRA), in pounds for most TRI chemicals "
        "and grams for dioxin/dioxin-like compounds (40 CFR Part 372). They exclude off-site "
        "transfers and are not an exposure estimate, health-risk assessment or medical advice."
    ),
    (
        "toxic_releases returns only applicable numeric rows (release_na=0 and "
        "total_release>=0) sorted highest first: range-coded or not-applicable release rows "
        "are excluded, so absence of a facility or chemical is not evidence of zero releases."
    ),
    (
        "SEMS covers Superfund and other CERCLA/cleanup sites, including non-NPL and archived "
        "records; not every SEMS record is an active Superfund cleanup site. Statuses change "
        "over time — check EPA's current site page before relying on one."
    ),
    (
        "TRI positions use EPA's preferred decimal coordinates when present and otherwise "
        "parse the legacy DDMMSS integers. EPA stores western longitudes as positive numbers, "
        "so the plugin returns signed decimal degrees (negative west) for US states and "
        "PR/VI/AS (GU/MP remain positive). Positional accuracy varies by source."
    ),
    (
        "Envirofacts can lag or be revised and is not an official regulatory determination. "
        "EPA and state/tribal regulators always prevail."
    ),
]

DISCLAIMERS = [
    (
        "Environmental data is informational only and is not exposure, risk or medical "
        "advice. For health concerns contact a qualified clinician or public-health authority."
    ),
    "TRI figures are self-reported annual estimates; official EPA records and state regulators prevail.",
    "SEMS site status can change; check EPA's current Superfund site page before relying on a status.",
]

Fetcher = Callable[[str, dict[str, str]], Any]


class ToxicError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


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
    if not math.isfinite(number):
        return None
    return number


def _number_out(value: float) -> int | float:
    return int(value) if float(value).is_integer() else value


def _ddmmss(value: Any) -> float | None:
    """Parse EPA's packed DDMMSS integer (e.g. 373644 -> 37.612222) to decimal degrees."""
    number = _num(value)
    if number is None or number == 0:
        return None
    sign = -1.0 if number < 0 else 1.0
    packed = int(round(abs(number)))
    degrees, remainder = divmod(packed, 10000)
    minutes, seconds = divmod(remainder, 100)
    if degrees > 180 or minutes > 59 or seconds > 59:
        return None
    return sign * (degrees + minutes / 60.0 + seconds / 3600.0)


def _coords(row: dict[str, Any]) -> tuple[float | None, float | None]:
    """Return signed decimal (lat, lon) for a TRI facility row."""
    state = (_clean(row.get("state_abbr")) or "").upper()
    lat = _num(row.get("pref_latitude"))
    lon = _num(row.get("pref_longitude"))
    if lat is None or lon is None:
        fallback_lat = _ddmmss(row.get("fac_latitude"))
        fallback_lon = _ddmmss(row.get("fac_longitude"))
        lat = fallback_lat if lat is None else lat
        lon = fallback_lon if lon is None else lon
    if lat is None or lon is None or (lat == 0 and lon == 0):
        return None, None
    if lon > 0 and state not in ("GU", "MP"):
        lon = -lon
    return round(lat, 6), round(lon, 6)


def resolve_state(value: Any) -> str:
    text = _clean(value)
    if not text or not re.fullmatch(r"[A-Za-z]{2}", text):
        raise ToxicError(
            "State must be a 2-letter USPS code (e.g. CA, NJ, PR).", reason="invalid_state"
        )
    abbr = text.upper()
    if abbr not in STATE_CODES:
        raise ToxicError(
            f"Invalid state {text!r}: EPA Envirofacts coverage in this plugin is the 50 US "
            "states, DC, PR, VI, GU, AS and MP (2-letter code).",
            reason="invalid_state",
        )
    return abbr


def _seg(value: Any) -> str:
    return urllib.parse.quote(str(value), safe="")


def _normalize_facility(
    raw: Any, fallback_state: str
) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    fid = _clean(raw.get("tri_facility_id"))
    name = _clean(raw.get("facility_name"))
    if not fid or not name:
        return None
    state = (_clean(raw.get("state_abbr")) or fallback_state).upper()
    item: dict[str, Any] = {
        "source": "TRI",
        "id": fid,
        "tri_facility_id": fid,
        "name": name,
        "state": state,
    }
    for key, field in (
        ("address", "street_address"),
        ("city", "city_name"),
        ("county", "county_name"),
        ("zip", "zip_code"),
    ):
        value = _clean(raw.get(field))
        if value:
            item[key] = value
    lat, lon = _coords(raw)
    if lat is not None and lon is not None:
        item["lat"] = lat
        item["lon"] = lon
    closed = _clean(raw.get("fac_closed_ind"))
    if closed is not None:
        item["closed"] = closed == "1"
    return item


def _normalize_release(raw: Any, fallback_state: str) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    fid = _clean(raw.get("tri_facility_id"))
    chemical = _clean(raw.get("cas_chem_name"))
    medium = _clean(raw.get("environmental_medium"))
    total = _num(raw.get("total_release"))
    if not fid or not chemical or not medium or total is None:
        return None
    state = (_clean(raw.get("state_abbr")) or fallback_state).upper()
    item: dict[str, Any] = {
        "source": "TRI",
        "facility_id": fid,
        "state": state,
        "chemical": chemical,
        "medium": medium,
        "total_release": _number_out(total),
    }
    for key, field in (
        ("facility", "facility_name"),
        ("city", "city_name"),
        ("county", "county_name"),
        ("basis", "release_basis_est_code"),
        ("doc_ctrl_num", "doc_ctrl_num"),
    ):
        value = _clean(raw.get(field))
        if value:
            item[key] = value
    year_raw = _clean(raw.get("reporting_year"))
    if year_raw and re.fullmatch(r"\d{4}", year_raw):
        item["year"] = int(year_raw)
    return item


def _normalize_site(raw: Any, fallback_state: str) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    site_id = _clean(raw.get("site_id")) or _clean(raw.get("epa_id"))
    name = _clean(raw.get("name"))
    if not site_id or not name:
        return None
    state = (_clean(raw.get("fk_ref_state_code")) or fallback_state).upper()
    item: dict[str, Any] = {
        "source": "SEMS",
        "site_id": site_id,
        "name": name,
        "state": state,
    }
    epa_id = _clean(raw.get("epa_id"))
    if epa_id:
        item["epa_id"] = epa_id
    for key, field in (
        ("address", "street_addr_txt"),
        ("city", "city_name"),
        ("county", "county_name"),
        ("zip", "zip_code"),
    ):
        value = _clean(raw.get(field))
        if value:
            item[key] = value
    status = _clean(raw.get("npl_status_name"))
    if status:
        item["status"] = status
    npl_code = _clean(raw.get("npl_status_code"))
    if npl_code:
        item["npl_status_code"] = npl_code
    non_npl = _clean(raw.get("non_npl_status_name"))
    if non_npl:
        item["non_npl_status"] = non_npl
    lat = _num(raw.get("primary_latitude_decimal_val"))
    lon = _num(raw.get("primary_longitude_decimal_val"))
    if lat is not None and lon is not None and not (lat == 0 and lon == 0):
        item["lat"] = round(lat, 6)
        item["lon"] = round(lon, 6)
    archived = _clean(raw.get("archived_ind"))
    if archived is not None:
        item["archived"] = archived.upper() == "Y"
    return item


class ToxicStore:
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

    def _timeout(self) -> float:
        raw = self._settings.get("request_timeout_seconds", DEFAULT_TIMEOUT)
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = DEFAULT_TIMEOUT
        return float(max(1, min(120, value)))

    def _settings_view(self) -> dict[str, Any]:
        return {"request_timeout_seconds": int(self._timeout())}

    # -- HTTP -----------------------------------------------------------------

    def _get_json(self, source: str, url: str) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, headers)
            except ToxicError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise ToxicError(
                    f"{source}: request failed ({type(exc).__name__}).", reason="network"
                ) from exc
            if isinstance(payload, (bytes, bytearray, str)):
                try:
                    text = (
                        payload.decode("utf-8", "replace")
                        if isinstance(payload, (bytes, bytearray))
                        else payload
                    )
                    return json.loads(text)
                except (ValueError, TypeError) as exc:
                    raise ToxicError(
                        f"{source}: response was not valid JSON.",
                        reason="bad_upstream_response",
                    ) from exc
            return payload
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise ToxicError(f"{source}: response too large.", reason="too_large")
                return json.loads(body.decode("utf-8", "replace"))
        except ToxicError:
            raise
        except urllib.error.HTTPError as exc:
            if int(exc.code) == 404:
                raise ToxicError(f"{source}: HTTP 404 (not found).", reason="not_found") from exc
            raise ToxicError(f"{source}: HTTP {int(exc.code)}.", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise ToxicError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise ToxicError(
                f"{source}: response was not valid JSON.", reason="bad_upstream_response"
            ) from exc

    def _rows(self, source: str, url: str) -> list[Any]:
        payload = self._get_json(source, url)
        if not isinstance(payload, list):
            raise ToxicError(
                f"{source}: unexpected response (expected a JSON list).",
                reason="bad_upstream_response",
            )
        return payload

    @staticmethod
    def _limit(value: Any, default: int = DEFAULT_ROWS) -> int:
        try:
            number = int(value)
        except (TypeError, ValueError):
            number = default
        return max(1, min(number, MAX_ROWS))

    def _year(self, value: Any) -> tuple[int, bool]:
        if value is None:
            return TRI_LATEST_YEAR, True
        try:
            year = int(value)
        except (TypeError, ValueError):
            raise ToxicError("year must be an integer TRI reporting year.", reason="invalid_year") from None
        current = datetime.fromtimestamp(self._clock(), tz=UTC).year
        if year < TRI_MIN_YEAR or year > current:
            raise ToxicError(
                f"year must be between {TRI_MIN_YEAR} and {current} (TRI reporting years).",
                reason="invalid_year",
            )
        return year, False

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "toxic-desk",
            "version": VERSION,
            "verified_at": VERIFIED_AT,
            "checked_at": iso_utc(self._clock()),
            "coverage": (
                "United States: 50 states, DC, Puerto Rico, US Virgin Islands, Guam, American "
                "Samoa and Northern Mariana Islands. TRI facility and SEMS site rows were "
                "verified non-empty for CA, DC, PR, VI, GU, AS and MP on 2027-01-02; unknown "
                "2-letter codes return []."
            ),
            "limits": {
                "rows_max": MAX_ROWS,
                "rows_default": DEFAULT_ROWS,
                "default_tri_year": TRI_LATEST_YEAR,
                "tri_year_min": TRI_MIN_YEAR,
                "request_timeout_seconds": int(self._timeout()),
                "max_body_bytes": MAX_BODY_BYTES,
            },
            "verified_tables": [
                {
                    "name": "tri.tri_facility",
                    "api": "dmapservice",
                    "status": "verified",
                    "used_for": "toxic_facilities; state join for toxic_releases",
                },
                {
                    "name": "tri.tri_reporting_form",
                    "api": "dmapservice",
                    "status": "verified",
                    "used_for": "toxic_releases",
                },
                {
                    "name": "tri.tri_release_qty",
                    "api": "dmapservice",
                    "status": "verified",
                    "used_for": "toxic_releases",
                },
                {
                    "name": "sems.envirofacts_site",
                    "api": "dmapservice",
                    "status": "verified",
                    "used_for": "toxic_superfund",
                },
                {
                    "name": "TRI_FACILITY",
                    "api": "efservice (legacy)",
                    "status": "verified",
                    "note": "HTTP 200 JSON list; 0-based rows/0:N; same fields as tri.tri_facility.",
                },
                {
                    "name": "TRI_REPORTING_FORM",
                    "api": "efservice (legacy)",
                    "status": "verified_with_caveats",
                    "note": (
                        "HTTP 200 JSON list, but state_abbr is not a column on this table; "
                        "the legacy filter silently returned non-CA rows for "
                        "state_abbr/CA, so state filtering uses the dmapservice facility join."
                    ),
                },
                {
                    "name": "TRI_RELEASE_QTY",
                    "api": "efservice (legacy)",
                    "status": "verified_with_caveats",
                    "note": (
                        "HTTP 200 JSON list (doc_ctrl_num filter works); many rows have "
                        "total_release null with release_na=1 or a range code."
                    ),
                },
            ],
            "unavailable_tables": [
                {
                    "name": "SEMS_ACTIVE_SITES",
                    "api": "efservice (legacy)",
                    "http": 404,
                    "error": "The table is not available.",
                    "replacement": "sems.envirofacts_site",
                },
                {
                    "name": "TRI_REPORTING",
                    "api": "efservice (legacy)",
                    "http": 404,
                    "error": "The table is not available.",
                    "replacement": "tri.tri_reporting_form",
                },
                {
                    "name": "TRI_RELEASE",
                    "api": "efservice (legacy)",
                    "http": 404,
                    "error": "The table is not available.",
                    "replacement": "tri.tri_release_qty",
                },
            ],
            "sources": {
                "envirofacts": {
                    "label": "EPA Envirofacts legacy efservice",
                    "status": "verified_with_caveats",
                    "endpoint": ENVIRO_EFSERVICE,
                    "redirects_to": f"{EFSERVICE_BASE}/",
                    "docs": DMAP_DOCS,
                    "verified_at": VERIFIED_AT,
                    "notes": (
                        "Live-checked 2027-01-02: the request URL answered HTTP 301 with "
                        "Location https://data.epa.gov/efservice/…. TRI_FACILITY "
                        "(state_abbr/CA/rows/0:2/JSON), TRI_REPORTING_FORM, TRI_RELEASE_QTY and "
                        "TRI_CHEM_INFO returned HTTP 200 JSON. SEMS_ACTIVE_SITES, TRI_REPORTING "
                        "and TRI_RELEASE returned HTTP 404 {\"error\": \"… The table is not "
                        "available.\"}. Legacy ranges are 0-based and filters are exact-match "
                        "column/value pairs; unknown columns were silently ignored on "
                        "TRI_REPORTING_FORM."
                    ),
                },
                "dmap": {
                    "label": "EPA DMAP-EF REST API (dmapservice)",
                    "status": "verified",
                    "endpoint": f"{DMAP_BASE}/",
                    "docs": DMAP_DOCS,
                    "verified_at": VERIFIED_AT,
                    "notes": (
                        "Live-checked 2027-01-02: tri.tri_facility, tri.tri_reporting_form, "
                        "tri.tri_release_qty and sems.envirofacts_site answered HTTP 200 JSON "
                        "lists. Filters are /column/operator/value; operators include equals, "
                        "contains (case-insensitive substring), beginsWith and "
                        "greaterThanEqual. Ranges are 1-based (/1:N). "
                        "sems.envirofacts_site fields: site_id, epa_id, name, street_addr_txt, "
                        "city_name, county_name, fk_ref_state_code, zip_code, "
                        "primary_latitude_decimal_val, primary_longitude_decimal_val, "
                        "npl_status_code, npl_status_name, non_npl_status_name, archived_ind. "
                        "State filter is fk_ref_state_code (state_code/state_abbr do not "
                        "exist; name filter is name, not primary_name). The release join is "
                        "tri.tri_reporting_form/<year+chemical filters>/join/tri.tri_facility/"
                        "state_abbr/equals/<ST>/join/tri.tri_release_qty/release_na/equals/0/"
                        "and/total_release/greaterThanEqual/0/sort/tri.tri_release_qty."
                        "total_release:desc/1:N. Starting from tri.tri_facility and joining "
                        "tri.tri_release_qty fails (no shared column). Latest reporting_year "
                        "was 2025; 2024 totals include e.g. Asbestos (friable) 4,860,749.12 in "
                        "CA."
                    ),
                },
            },
            "settings": self._settings_view(),
            "caveats": list(CAVEATS),
            "disclaimers": list(DISCLAIMERS),
            "notes": list(CAVEATS),
        }

    # -- TRI facilities -------------------------------------------------------

    def facilities(
        self,
        *,
        state: Any,
        query: Any = None,
        limit: Any = DEFAULT_ROWS,
    ) -> dict[str, Any]:
        abbr = resolve_state(state)
        limit_value = self._limit(limit)
        needle = _clean(query)
        url = f"{DMAP_BASE}/tri.tri_facility/state_abbr/equals/{abbr}"
        if needle:
            url += f"/and/facility_name/contains/{_seg(needle)}"
        url += f"/sort/facility_name:asc/1:{limit_value}"
        raw = self._rows("EPA Envirofacts TRI_FACILITY", url)
        items: list[dict[str, Any]] = []
        for row in raw:
            item = _normalize_facility(row, abbr)
            if item is not None:
                items.append(item)
        if raw and not items:
            raise ToxicError(
                "EPA Envirofacts TRI_FACILITY returned rows without facility fields.",
                reason="bad_upstream_response",
            )
        items = items[:limit_value]
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "EPA Envirofacts TRI_FACILITY (dmapservice)",
            "state": abbr,
            "query": needle,
            "count": len(items),
            "limit": limit_value,
            "facilities": items,
            "source_url": TRI_SEARCH_URL,
            "note": (
                "TRI facilities that reported at least once since 1987 in EPA's Toxics Release "
                "Inventory. A record may be closed (closed=true) and is not evidence of "
                "current operation or releases. Name search is a case-insensitive substring."
            ),
        }

    # -- TRI releases ---------------------------------------------------------

    def releases(
        self,
        *,
        state: Any,
        chemical: Any = None,
        year: Any = None,
        limit: Any = DEFAULT_ROWS,
    ) -> dict[str, Any]:
        abbr = resolve_state(state)
        year_value, year_defaulted = self._year(year)
        chem = _clean(chemical)
        limit_value = self._limit(limit)
        url = f"{DMAP_BASE}/tri.tri_reporting_form/reporting_year/equals/{year_value}"
        if chem:
            url += f"/and/cas_chem_name/contains/{_seg(chem)}"
        url += f"/join/tri.tri_facility/state_abbr/equals/{abbr}"
        url += (
            "/join/tri.tri_release_qty/release_na/equals/0"
            "/and/total_release/greaterThanEqual/0"
        )
        url += "/sort/tri.tri_release_qty.total_release:desc"
        url += f"/1:{limit_value}"
        raw = self._rows("EPA Envirofacts TRI_RELEASE_QTY", url)
        items: list[dict[str, Any]] = []
        for row in raw:
            item = _normalize_release(row, abbr)
            if item is not None:
                items.append(item)
        if raw and not items:
            raise ToxicError(
                "EPA Envirofacts TRI release query returned rows without release fields.",
                reason="bad_upstream_response",
            )
        items = items[:limit_value]
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "EPA Envirofacts TRI_REPORTING_FORM + TRI_RELEASE_QTY (dmapservice)",
            "state": abbr,
            "year": year_value,
            "year_defaulted": year_defaulted,
            "chemical": chem,
            "count": len(items),
            "limit": limit_value,
            "releases": items,
            "source_url": TRI_OVERVIEW_URL,
            "note": (
                "Top annual on-site TRI release quantities for the state, sorted highest "
                "first. Each row is one facility + chemical + environmental medium. Only "
                "applicable numeric rows (release_na=0, total_release>=0) are included; "
                "range-coded or not-applicable rows are excluded. Quantities are pounds for "
                "most TRI chemicals and grams for dioxin/dioxin-like compounds (40 CFR Part "
                "372). Chemical search is a case-insensitive substring. Self-reported annual "
                "data, not real-time, not an exposure or health-risk estimate."
            ),
        }

    # -- SEMS (Superfund) -----------------------------------------------------

    def superfund(
        self,
        *,
        state: Any,
        query: Any = None,
        limit: Any = DEFAULT_ROWS,
    ) -> dict[str, Any]:
        abbr = resolve_state(state)
        limit_value = self._limit(limit)
        needle = _clean(query)
        url = f"{DMAP_BASE}/sems.envirofacts_site/fk_ref_state_code/equals/{abbr}"
        if needle:
            url += f"/and/name/contains/{_seg(needle)}"
        url += f"/sort/site_id:asc/1:{limit_value}"
        raw = self._rows("EPA Envirofacts SEMS", url)
        items: list[dict[str, Any]] = []
        for row in raw:
            item = _normalize_site(row, abbr)
            if item is not None:
                items.append(item)
        if raw and not items:
            raise ToxicError(
                "EPA Envirofacts SEMS returned rows without site fields.",
                reason="bad_upstream_response",
            )
        items = items[:limit_value]
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "EPA Envirofacts sems.envirofacts_site (dmapservice)",
            "state": abbr,
            "query": needle,
            "count": len(items),
            "limit": limit_value,
            "sites": items,
            "source_url": SUPERFUND_SEARCH_URL,
            "note": (
                "EPA SEMS/CERCLA site records in the state, sorted by site_id. Includes NPL, "
                "non-NPL and archived records; status is npl_status_name and archived=true "
                "marks archived records. Not every record is an active Superfund cleanup "
                "site and statuses change. Site-name search is a case-insensitive substring."
            ),
        }
