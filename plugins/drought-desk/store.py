"""US Drought Monitor statistics for the drought-desk plugin.

Every request goes to the keyless public HTTPS statistics API at
https://usdmdataservices.unl.edu/api (verified live 2027-01-02):

- ``StateStatistics/GetDroughtSeverityStatisticsByAreaPercent`` — weekly percent of state
  area in each USDM category for a date range. ``aoi`` is the 2-digit state FIPS code
  (e.g. ``06`` for California); ``statisticsType=1`` is USDM's traditional cumulative
  series (d0 = D0 or worse, d1 = D1 or worse, ..., d4 = D4).
- ``CountyStatistics/GetDroughtSeverityStatisticsByAreaPercent`` — same shape for a
  5-digit county FIPS (e.g. ``06037``) or, with a 2-letter state abbreviation, every
  county in that state.
- ``StateStatistics/GetDSCI`` / ``CountyStatistics/GetDSCI`` — the 0-500 Drought
  Severity and Coverage Index per weekly map.
- ``USStatistics`` etc. exist too, but this plugin exposes state, history and county
  views only.

The API requires a date range (omitting dates returns HTTP 500). Dates are documented
as M/D/YYYY; responses are JSON when ``Accept: application/json`` is sent. The
``CurrentDroughtConditions`` routes mentioned in older notes are not in the swagger
(114 paths) and returned HTTP 404 on the check date.

The store accepts an injected ``fetcher(url, headers)`` returning JSON (or decoded
payload) so offline tests never touch the network.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "EvaDroughtDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 4 * 1024 * 1024
VERIFIED_AT = "2027-01-02"

API_BASE = "https://usdmdataservices.unl.edu/api"
USDM_SITE = "https://droughtmonitor.unl.edu/"
USDM_DOCS = "https://droughtmonitor.unl.edu/DmData/DataDownload/WebServiceInfo.aspx"
CANADA_DROUGHT_URL = (
    "https://agriculture.canada.ca/en/agriculture-and-environment/drought-watch-and-agriweather"
)

DEFAULT_TIMEOUT = 20
MAX_WEEKS = 52
MAX_COUNTIES = 25
DEFAULT_COUNTIES = 15
LATEST_WINDOW_DAYS = 45
DEFAULT_WEEKS = 12
DEFAULT_RESULT_NAME = "U.S. Drought Monitor"

# 50 US states, DC and Puerto Rico. All values were spot-checked live on 2027-01-02
# (StateStatistics answered with the matching stateAbbreviation; AS/GU/MP/VI returned []).
STATE_FIPS: dict[str, tuple[str, str]] = {
    "AL": ("01", "Alabama"),
    "AK": ("02", "Alaska"),
    "AZ": ("04", "Arizona"),
    "AR": ("05", "Arkansas"),
    "CA": ("06", "California"),
    "CO": ("08", "Colorado"),
    "CT": ("09", "Connecticut"),
    "DE": ("10", "Delaware"),
    "DC": ("11", "District of Columbia"),
    "FL": ("12", "Florida"),
    "GA": ("13", "Georgia"),
    "HI": ("15", "Hawaii"),
    "ID": ("16", "Idaho"),
    "IL": ("17", "Illinois"),
    "IN": ("18", "Indiana"),
    "IA": ("19", "Iowa"),
    "KS": ("20", "Kansas"),
    "KY": ("21", "Kentucky"),
    "LA": ("22", "Louisiana"),
    "ME": ("23", "Maine"),
    "MD": ("24", "Maryland"),
    "MA": ("25", "Massachusetts"),
    "MI": ("26", "Michigan"),
    "MN": ("27", "Minnesota"),
    "MS": ("28", "Mississippi"),
    "MO": ("29", "Missouri"),
    "MT": ("30", "Montana"),
    "NE": ("31", "Nebraska"),
    "NV": ("32", "Nevada"),
    "NH": ("33", "New Hampshire"),
    "NJ": ("34", "New Jersey"),
    "NM": ("35", "New Mexico"),
    "NY": ("36", "New York"),
    "NC": ("37", "North Carolina"),
    "ND": ("38", "North Dakota"),
    "OH": ("39", "Ohio"),
    "OK": ("40", "Oklahoma"),
    "OR": ("41", "Oregon"),
    "PA": ("42", "Pennsylvania"),
    "RI": ("44", "Rhode Island"),
    "SC": ("45", "South Carolina"),
    "SD": ("46", "South Dakota"),
    "TN": ("47", "Tennessee"),
    "TX": ("48", "Texas"),
    "UT": ("49", "Utah"),
    "VT": ("50", "Vermont"),
    "VA": ("51", "Virginia"),
    "WA": ("53", "Washington"),
    "WV": ("54", "West Virginia"),
    "WI": ("55", "Wisconsin"),
    "WY": ("56", "Wyoming"),
    "PR": ("72", "Puerto Rico"),
}
FIPS_TO_STATE = {fips: abbr for abbr, (fips, _name) in STATE_FIPS.items()}
NAME_TO_STATE = {name.lower(): abbr for abbr, (_fips, name) in STATE_FIPS.items()}

DEFAULTS: dict[str, Any] = {"request_timeout_seconds": DEFAULT_TIMEOUT}

CAVEATS = [
    (
        "USDM categories are D0 (Abnormally Dry), D1 (Moderate), D2 (Severe), D3 (Extreme) "
        "and D4 (Exceptional). Traditional statistics are cumulative: d0 is the percent of "
        "area in D0 or worse (any drought), d1 is D1 or worse, ..., d2 is severe or worse."
    ),
    (
        "The U.S. Drought Monitor is a weekly snapshot: maps are dated Tuesday and released "
        "on Thursdays. Conditions can change between releases; data lags the current day."
    ),
    (
        "Statistics are aggregates for a state or county boundary, not a point measurement "
        "and not a forecast. Local conditions can vary sharply inside a county; consult "
        "the USDM map for point-level detail."
    ),
    (
        "Coverage is the 50 US states, DC and Puerto Rico. It is not a Canada or global "
        "drought product; Agriculture and Agri-Food Canada's Drought Watch is link-only."
    ),
    (
        "USDM statistics are informational and are not a drought declaration or emergency. "
        "Official state, tribal and local restrictions and advisories prevail."
    ),
    (
        "Attribution: the U.S. Drought Monitor is produced by the National Drought Mitigation "
        "Center (NDMC), USDA and NOAA. Map courtesy of NDMC."
    ),
]

DISCLAIMERS = [
    "USDM statistics are weekly aggregates, not a forecast; verify with the U.S. Drought Monitor and local officials before making decisions.",
    "Official drought declarations, water restrictions and emergency orders always prevail over this data.",
    "USDM coverage in this plugin is US states, DC and Puerto Rico only; Canada is link-only.",
]

Fetcher = Callable[[str, dict[str, str]], Any]


class DroughtError(RuntimeError):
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
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _iso_date(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    if re.match(r"^\d{4}-\d{2}-\d{2}", text):
        return text[:10]
    return None


def _api_date(value: date) -> str:
    """USDM documents M/D/YYYY (no leading zeros)."""
    return f"{value.month}/{value.day}/{value.year}"


def resolve_state(value: Any) -> tuple[str, str, str]:
    """Return (USPS abbreviation, 2-digit FIPS, display name) for a state input."""
    text = _clean(value)
    if not text:
        raise DroughtError(
            "State is required: pass a 2-letter code (CA), full name (California) or "
            "2-digit FIPS code (06).",
            reason="invalid_state",
        )
    upper = text.upper()
    if upper in STATE_FIPS:
        fips, name = STATE_FIPS[upper]
        return upper, fips, name
    lowered = " ".join(text.split()).lower()
    if lowered in NAME_TO_STATE:
        abbr = NAME_TO_STATE[lowered]
        fips, name = STATE_FIPS[abbr]
        return abbr, fips, name
    if re.fullmatch(r"\d{1,2}", text):
        fips = text.zfill(2)
        if fips in FIPS_TO_STATE:
            abbr = FIPS_TO_STATE[fips]
            _fips, name = STATE_FIPS[abbr]
            return abbr, fips, name
    raise DroughtError(
        f"Invalid state {text!r}: USDM coverage is the 50 US states, DC and Puerto Rico "
        "(2-letter code, full name or 2-digit FIPS, e.g. CA / California / 06).",
        reason="invalid_state",
    )


def resolve_county_fips(value: Any) -> str:
    """Return a 5-digit county FIPS code or raise invalid_county."""
    text = _clean(value)
    if not text or not re.fullmatch(r"\d{4,5}", text):
        raise DroughtError(
            "county_fips must be a 5-digit county FIPS code, e.g. 06037 (Los Angeles County).",
            reason="invalid_county",
        )
    fips = text.zfill(5)
    if fips[:2] not in FIPS_TO_STATE or fips == "00000":
        raise DroughtError(
            f"Invalid county FIPS {text!r}: the first two digits must be a supported state/DC/PR FIPS code.",
            reason="invalid_county",
        )
    return fips


def _normalize_stats_row(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    map_date = _iso_date(raw.get("mapDate")) or _iso_date(raw.get("validStart"))
    if not map_date:
        return None
    categories = {level: _num(raw.get(level)) for level in ("d0", "d1", "d2", "d3", "d4")}
    item: dict[str, Any] = {
        "date": map_date,
        "valid_start": _iso_date(raw.get("validStart")),
        "valid_end": _iso_date(raw.get("validEnd")),
        "none_percent": _num(raw.get("none")),
        "categories": categories,
        "any_drought_percent": categories["d0"],
        "severe_plus_percent": categories["d2"],
    }
    state = _clean(raw.get("state")) or _clean(raw.get("stateAbbreviation"))
    if state:
        item["state"] = state.upper()
    county = _clean(raw.get("county"))
    if county:
        item["county"] = county
    fips = _clean(raw.get("fips"))
    if fips:
        item["fips"] = fips
    return item


def _normalize_dsci_row(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    map_date = _iso_date(raw.get("mapDate"))
    dsci = _num(raw.get("dsci"))
    if not map_date or dsci is None:
        return None
    item: dict[str, Any] = {"date": map_date, "dsci": int(round(dsci))}
    fips = _clean(raw.get("fips"))
    if fips:
        item["fips"] = fips
    county = _clean(raw.get("county"))
    if county:
        item["county"] = county
    state = _clean(raw.get("state"))
    if state:
        item["state"] = state.upper()
    name = _clean(raw.get("name"))
    if name:
        item["name"] = name
    return item


def _severity_key(item: dict[str, Any]) -> tuple[Any, ...]:
    cats = item.get("categories") or {}
    return (
        -(cats.get("d4") or 0.0),
        -(cats.get("d3") or 0.0),
        -(cats.get("d2") or 0.0),
        -(cats.get("d1") or 0.0),
        -(cats.get("d0") or 0.0),
        str(item.get("county") or ""),
    )


class DroughtStore:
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

    def _get_json(
        self, source: str, url: str, params: list[tuple[str, str]] | None = None
    ) -> Any:
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, headers)
            except DroughtError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise DroughtError(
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
                    raise DroughtError(
                        f"{source}: response was not valid JSON.",
                        reason="bad_upstream_response",
                    ) from exc
            return payload
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise DroughtError(f"{source}: response too large.", reason="too_large")
                return json.loads(body.decode("utf-8", "replace"))
        except DroughtError:
            raise
        except urllib.error.HTTPError as exc:
            raise DroughtError(f"{source}: HTTP {int(exc.code)}.", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise DroughtError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise DroughtError(
                f"{source}: response was not valid JSON.", reason="bad_upstream_response"
            ) from exc

    # -- API helpers ----------------------------------------------------------

    def _today(self) -> date:
        return datetime.fromtimestamp(self._clock(), tz=UTC).date()

    def _stats(
        self, area: str, aoi: str, start: date, end: date
    ) -> list[dict[str, Any]]:
        params = [
            ("aoi", aoi),
            ("startDate", _api_date(start)),
            ("endDate", _api_date(end)),
            ("statisticsType", "1"),
        ]
        payload = self._get_json(
            "USDM",
            f"{API_BASE}/{area}/GetDroughtSeverityStatisticsByAreaPercent",
            params,
        )
        if not isinstance(payload, list):
            raise DroughtError(
                "USDM: unexpected response (expected a list of statistics rows).",
                reason="bad_upstream_response",
            )
        rows: list[dict[str, Any]] = []
        for raw in payload:
            item = _normalize_stats_row(raw)
            if item is not None:
                rows.append(item)
        return rows

    def _dsci(
        self, area: str, aoi: str, start: date, end: date
    ) -> list[dict[str, Any]]:
        params = [
            ("aoi", aoi),
            ("StartDate", _api_date(start)),
            ("EndDate", _api_date(end)),
        ]
        payload = self._get_json("USDM", f"{API_BASE}/{area}/GetDSCI", params)
        if not isinstance(payload, list):
            raise DroughtError(
                "USDM: unexpected DSCI response (expected a list).",
                reason="bad_upstream_response",
            )
        rows: list[dict[str, Any]] = []
        for raw in payload:
            item = _normalize_dsci_row(raw)
            if item is not None:
                rows.append(item)
        return rows

    def _try_dsci(
        self, area: str, aoi: str, start: date, end: date
    ) -> tuple[list[dict[str, Any]], str | None]:
        try:
            return self._dsci(area, aoi, start, end), None
        except DroughtError as exc:
            return [], str(exc)

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "drought-desk",
            "version": VERSION,
            "verified_at": VERIFIED_AT,
            "checked_at": iso_utc(self._clock()),
            "coverage": (
                "United States: 50 states, DC and Puerto Rico. USDM returned no rows for "
                "other territories (AS, GU, MP, VI FIPS) on 2027-01-02. Canada is link-only."
            ),
            "limits": {
                "weeks_max": MAX_WEEKS,
                "counties_max": MAX_COUNTIES,
                "counties_default": DEFAULT_COUNTIES,
                "latest_window_days": LATEST_WINDOW_DAYS,
                "request_timeout_seconds": int(self._timeout()),
                "max_body_bytes": MAX_BODY_BYTES,
            },
            "sources": {
                "usdm": {
                    "label": "U.S. Drought Monitor — NDMC/USDA/NOAA statistics API",
                    "coverage": (
                        "United States: 50 states, DC and Puerto Rico. Other territories "
                        "(AS, GU, MP, VI FIPS) returned no rows on 2027-01-02."
                    ),
                    "status": "verified",
                    "endpoint": f"{API_BASE}/",
                    "docs": USDM_DOCS,
                    "verified_at": VERIFIED_AT,
                    "formats": {
                        "request": "Accept: application/json",
                        "dates": "M/D/YYYY documented; ISO YYYY-MM-DD also accepted in probes",
                        "statistics_type": "1 = traditional cumulative (D0 = D0-D4), 2 = categorical",
                    },
                    "notes": (
                        "Live-checked 2027-01-02: swagger at /swagger/v1/swagger.json lists 114 "
                        "paths (StateStatistics, CountyStatistics, USStatistics, GetDSCI and "
                        "more). StateStatistics/GetDroughtSeverityStatisticsByAreaPercent with "
                        "aoi=06 (California), startDate/endDate and statisticsType=1 returned "
                        "HTTP 200 JSON; latest mapDate was 2026-12-29 (valid through "
                        "2027-01-04). aoi for StateStatistics is the 2-digit state FIPS code; "
                        "aoi=CA returned []. CountyStatistics accepts a 5-digit county FIPS or "
                        "a 2-letter state abbreviation to return all counties in that state. "
                        "GetDSCI returned the 0-500 index (California 2026-12-29: 15). "
                        "Missing dates produce HTTP 500 (SqlDateTime overflow), so a range is "
                        "always sent. CurrentDroughtConditions/GetCurrentDroughtConditionsByState "
                        "returned HTTP 404 and is not in the swagger; latest conditions come "
                        "from the date-range statistics call."
                    ),
                },
                "canada": {
                    "label": "Agriculture and Agri-Food Canada — Drought Watch",
                    "coverage": "Canada (link only; no keyless API implemented)",
                    "status": "link_only",
                    "url": CANADA_DROUGHT_URL,
                    "verified_at": VERIFIED_AT,
                    "reachable_from_host": False,
                    "notes": (
                        "No keyless JSON/CSV drought API was identified for Canada. Live check "
                        "2027-01-02: DNS resolved (192.197.71.152) but TCP connect to "
                        "agriculture.canada.ca timed out from this host (40 s and 60 s "
                        "attempts); link-only and not used by any tool."
                    ),
                },
            },
            "settings": self._settings_view(),
            "caveats": list(CAVEATS),
            "disclaimers": list(DISCLAIMERS),
            "notes": list(CAVEATS),
        }

    # -- state ----------------------------------------------------------------

    def state(self, *, state: Any) -> dict[str, Any]:
        abbr, fips, name = resolve_state(state)
        end = self._today()
        start = end - timedelta(days=LATEST_WINDOW_DAYS)
        rows = self._stats("StateStatistics", fips, start, end)
        if not rows:
            raise DroughtError(
                f"USDM returned no statistics for {name} ({abbr}, FIPS {fips}) between "
                f"{_api_date(start)} and {_api_date(end)}.",
                reason="not_found",
            )
        latest_date = max(row["date"] for row in rows)
        row = next(item for item in rows if item["date"] == latest_date)
        dsci_rows, dsci_error = self._try_dsci("StateStatistics", fips, start, end)
        dsci_map = {item["date"]: item["dsci"] for item in dsci_rows}
        dsci = dsci_map.get(latest_date)
        result: dict[str, Any] = {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": DEFAULT_RESULT_NAME,
            "state": abbr,
            "state_name": name,
            "state_fips": fips,
            "date": latest_date,
            "valid_start": row.get("valid_start"),
            "valid_end": row.get("valid_end"),
            "categories": row["categories"],
            "none_percent": row["none_percent"],
            "any_drought_percent": row["any_drought_percent"],
            "severe_plus_percent": row["severe_plus_percent"],
            "dsci": dsci,
            "source_url": USDM_SITE,
            "note": (
                f"USDM traditional (cumulative) statistics for {name}: d0 is the percent of "
                f"state area in D0 or worse (any drought), d1 is D1 or worse, d2 is severe or "
                f"worse, ..., d4 is exceptional drought. Map dated Tuesday {latest_date} "
                f"(valid through {row.get('valid_end') or 'the following Monday'}); USDM maps "
                "are released weekly on Thursdays. This is a weekly snapshot, not a forecast; "
                "local conditions vary within the state."
            ),
        }
        if dsci_error:
            result["dsci_error"] = dsci_error
        return result

    # -- history --------------------------------------------------------------

    def history(self, *, state: Any, weeks: Any = DEFAULT_WEEKS) -> dict[str, Any]:
        abbr, fips, name = resolve_state(state)
        try:
            weeks_value = max(1, min(int(weeks), MAX_WEEKS))
        except (TypeError, ValueError):
            weeks_value = DEFAULT_WEEKS
        end = self._today()
        start = end - timedelta(days=weeks_value * 7 + 7)
        rows = self._stats("StateStatistics", fips, start, end)
        end_iso = end.isoformat()
        rows = [row for row in rows if row["date"] <= end_iso]
        if not rows:
            raise DroughtError(
                f"USDM returned no history for {name} ({abbr}, FIPS {fips}) between "
                f"{_api_date(start)} and {_api_date(end)}.",
                reason="not_found",
            )
        # One row per weekly map; keep the newest row if duplicates arrive.
        by_date: dict[str, dict[str, Any]] = {}
        for row in sorted(rows, key=lambda item: item["date"]):
            by_date[row["date"]] = row
        ordered = [by_date[key] for key in sorted(by_date)]
        ordered = ordered[-weeks_value:]
        dsci_rows, dsci_error = self._try_dsci("StateStatistics", fips, start, end)
        dsci_map = {item["date"]: item["dsci"] for item in dsci_rows}
        points: list[dict[str, Any]] = []
        for row in ordered:
            cats = row["categories"]
            points.append(
                {
                    "date": row["date"],
                    "d0": cats["d0"],
                    "d1": cats["d1"],
                    "d2": cats["d2"],
                    "d3": cats["d3"],
                    "d4": cats["d4"],
                    "none_percent": row["none_percent"],
                    "dsci": dsci_map.get(row["date"]),
                }
            )
        result: dict[str, Any] = {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": DEFAULT_RESULT_NAME,
            "state": abbr,
            "state_name": name,
            "state_fips": fips,
            "weeks": weeks_value,
            "count": len(points),
            "first_date": points[0]["date"],
            "last_date": points[-1]["date"],
            "points": points,
            "source_url": USDM_SITE,
            "note": (
                f"USDM traditional (cumulative) weekly history for {name}, oldest to newest "
                f"(d0 = D0 or worse, d1 = D1 or worse, ..., d4 = exceptional). Up to "
                f"{weeks_value} weekly map(s) dated Tuesday and released Thursdays. Values are "
                "percent of state area; dsci is the 0-500 Drought Severity and Coverage Index "
                "when available. Weekly snapshots, not a forecast."
            ),
        }
        if dsci_error:
            result["dsci_error"] = dsci_error
        return result

    # -- county ---------------------------------------------------------------

    def county(
        self,
        *,
        county_fips: Any = None,
        state: Any = None,
        county: Any = None,
        limit: Any = DEFAULT_COUNTIES,
    ) -> dict[str, Any]:
        fips_text = _clean(county_fips)
        state_text = _clean(state)
        county_filter = _clean(county)
        if fips_text and state_text:
            raise DroughtError(
                "Provide either county_fips (one county) or state (all counties in a state), not both.",
                reason="invalid_query",
            )
        if not fips_text and not state_text:
            raise DroughtError(
                "Provide county_fips (5-digit county FIPS, e.g. 06037) or state (2-letter "
                "code, name or FIPS) to list that state's counties.",
                reason="invalid_query",
            )
        try:
            limit_value = max(1, min(int(limit), MAX_COUNTIES))
        except (TypeError, ValueError):
            limit_value = DEFAULT_COUNTIES
        end = self._today()
        start = end - timedelta(days=LATEST_WINDOW_DAYS)

        if fips_text:
            if county_filter:
                raise DroughtError(
                    "county name filter is only supported when listing a state's counties; "
                    "omit county or pass state instead of county_fips.",
                    reason="invalid_query",
                )
            cfips = resolve_county_fips(fips_text)
            rows = self._stats("CountyStatistics", cfips, start, end)
            if not rows:
                raise DroughtError(
                    f"USDM returned no statistics for county FIPS {cfips} between "
                    f"{_api_date(start)} and {_api_date(end)}.",
                    reason="not_found",
                )
            latest_date = max(row["date"] for row in rows)
            row = next(item for item in rows if item["date"] == latest_date)
            state_abbr = row.get("state") or (FIPS_TO_STATE.get(cfips[:2]) or "")
            state_name = STATE_FIPS.get(state_abbr, ("", ""))[1] or None
            dsci_rows, dsci_error = self._try_dsci("CountyStatistics", cfips, start, end)
            dsci_map = {
                item["date"]: item["dsci"]
                for item in dsci_rows
                if not item.get("fips") or item.get("fips") == cfips
            }
            county_name = row.get("county") or f"County {cfips}"
            result: dict[str, Any] = {
                "ok": True,
                "fetched_at": iso_utc(self._clock()),
                "source": DEFAULT_RESULT_NAME,
                "county_fips": cfips,
                "county": county_name,
                "state": state_abbr or None,
                "state_name": state_name,
                "date": latest_date,
                "valid_start": row.get("valid_start"),
                "valid_end": row.get("valid_end"),
                "categories": row["categories"],
                "none_percent": row["none_percent"],
                "any_drought_percent": row["any_drought_percent"],
                "severe_plus_percent": row["severe_plus_percent"],
                "dsci": dsci_map.get(latest_date),
                "source_url": USDM_SITE,
                "note": (
                    f"USDM traditional (cumulative) statistics for {county_name} "
                    f"({state_abbr or 'US'}, FIPS {cfips}): d0 is the percent of county area "
                    "in D0 or worse (any drought), d1 is D1 or worse, d2 is severe or worse, "
                    f"..., d4 is exceptional. Map dated Tuesday {latest_date}. Weekly snapshot, "
                    "not a forecast; local conditions vary inside a county."
                ),
            }
            if dsci_error:
                result["dsci_error"] = dsci_error
            return result

        abbr, sfips, sname = resolve_state(state_text)
        rows = self._stats("CountyStatistics", abbr, start, end)
        if not rows:
            raise DroughtError(
                f"USDM returned no county statistics for {sname} ({abbr}) between "
                f"{_api_date(start)} and {_api_date(end)}.",
                reason="not_found",
            )
        latest_date = max(row["date"] for row in rows)
        latest_rows = [item for item in rows if item["date"] == latest_date]
        total_counties = len(latest_rows)
        if county_filter:
            needle = county_filter.lower()
            latest_rows = [
                item
                for item in latest_rows
                if needle in str(item.get("county") or "").lower()
            ]
        dsci_rows, dsci_error = self._try_dsci("CountyStatistics", abbr, start, end)
        dsci_map = {
            (item.get("fips"), item["date"]): item["dsci"]
            for item in dsci_rows
            if item.get("fips")
        }
        normalized: list[dict[str, Any]] = []
        for item in latest_rows:
            cats = item["categories"]
            normalized.append(
                {
                    "county_fips": item.get("fips"),
                    "county": item.get("county"),
                    "state": item.get("state") or abbr,
                    "date": item["date"],
                    "categories": cats,
                    "none_percent": item["none_percent"],
                    "any_drought_percent": item["any_drought_percent"],
                    "severe_plus_percent": item["severe_plus_percent"],
                    "dsci": dsci_map.get((item.get("fips"), item["date"])),
                }
            )
        normalized.sort(key=_severity_key)
        truncated = len(normalized) > limit_value
        counties = normalized[:limit_value]
        result = {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": DEFAULT_RESULT_NAME,
            "state": abbr,
            "state_name": sname,
            "state_fips": sfips,
            "date": latest_date,
            "county_filter": county_filter,
            "count": len(counties),
            "total_counties": total_counties,
            "truncated": truncated,
            "counties": counties,
            "source_url": USDM_SITE,
            "note": (
                f"USDM traditional (cumulative) statistics for {sname} counties on the weekly "
                f"map dated Tuesday {latest_date}, sorted by severity (d4, d3, d2, d1, d0) "
                "then county name. d0 is percent of county area in D0 or worse (any drought), "
                "d2 is severe or worse. Weekly snapshot, not a forecast; local conditions "
                "vary inside a county."
            ),
        }
        if dsci_error:
            result["dsci_error"] = dsci_error
        return result
