"""World Bank and WHO Global Health Observatory statistics for the global-stats plugin.

World Bank data comes from the keyless Indicators API v2
(``https://api.worldbank.org/v2``) and WHO data from the keyless Global Health
Observatory (GHO) OData API (``https://ghoapi.azureedge.net/api``).

Production transport is stdlib ``urllib`` only: HTTPS, a descriptive
User-Agent, a per-request timeout and an 8 MiB response cap. Tests inject a
``fetcher(url, headers)`` returning decoded JSON or monkeypatch
``urllib.request.urlopen`` so no test touches the network.

Both sources publish annual/periodic statistics with publication lags; this is
not real-time data. World Bank and WHO use different indicator codespaces and
definitions. World Bank open data is generally CC BY 4.0 (attribute The World
Bank and its data providers); WHO GHO data is © WHO and the GHO API page states
no licence — verify WHO terms before redistribution.
"""
from __future__ import annotations

import gzip
import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "Eva Global Stats/0.1"
PLUGIN_NAME = "global-stats"
PROBED_ON = "2027-01-02"

WB_BASE = "https://api.worldbank.org/v2"
WHO_BASE = "https://ghoapi.azureedge.net/api"

MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_COUNTRIES_LIMIT = 100
MAX_INDICATORS_LIMIT = 50
MAX_DATA_LIMIT = 20
MIN_YEAR = 1900
MAX_YEAR = 2100
WB_COUNTRY_PER_PAGE = 300

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 45,
    "default_limit": 20,
}

ISO3_RE = re.compile(r"^[A-Za-z]{3}$")
INDICATOR_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")

# Verified live against https://api.worldbank.org/v2/indicator/{code}?format=json
# on 2027-01-02. The World Bank indicator catalog has no server-side text search
# (29,544 indicators; q= and search= parameters are ignored), so text queries are
# matched against this curated snapshot and exact codes are looked up live.
CURATED_WB_INDICATORS: tuple[tuple[str, str], ...] = (
    ("NY.GDP.MKTP.CD", "GDP (current US$)"),
    ("NY.GDP.MKTP.KD.ZG", "GDP growth (annual %)"),
    ("NY.GDP.PCAP.CD", "GDP per capita (current US$)"),
    ("NY.GDP.PCAP.PP.CD", "GDP per capita, PPP (current international $)"),
    ("SP.POP.TOTL", "Population, total"),
    ("SP.POP.GROW", "Population growth (annual %)"),
    ("SL.UEM.TOTL.ZS", "Unemployment, total (% of total labor force) (modeled ILO estimate)"),
    ("FP.CPI.TOTL.ZG", "Inflation, consumer prices (annual %)"),
    ("NE.EXP.GNFS.ZS", "Exports of goods and services (% of GDP)"),
    ("NE.IMP.GNFS.ZS", "Imports of goods and services (% of GDP)"),
    ("BX.KLT.DINV.CD.WD", "Foreign direct investment, net inflows (BoP, current US$)"),
    ("GC.DOD.TOTL.GD.ZS", "Central government debt, total (% of GDP)"),
    ("SI.POV.DDAY", "Poverty headcount ratio at $3.00 a day (2021 PPP) (% of population)"),
    ("SI.POV.GINI", "Gini index"),
    ("SP.DYN.LE00.IN", "Life expectancy at birth, total (years)"),
    ("SP.DYN.IMRT.IN", "Mortality rate, infant (per 1,000 live births)"),
    ("SH.DYN.MORT", "Mortality rate, under-5 (per 1,000 live births)"),
    ("SE.ADT.LITR.ZS", "Literacy rate, adult total (% of people ages 15 and above)"),
    ("SE.XPD.TOTL.GD.ZS", "Government expenditure on education, total (% of GDP)"),
    ("SH.XPD.CHEX.GD.ZS", "Current health expenditure (% of GDP)"),
    ("SH.MED.PHYS.ZS", "Physicians (per 1,000 people)"),
    ("IT.NET.USER.ZS", "Individuals using the Internet (% of population)"),
    ("EG.ELC.ACCS.ZS", "Access to electricity (% of population)"),
    ("EG.USE.PCAP.KG.OE", "Energy use (kg of oil equivalent per capita)"),
    ("EN.ATM.CO2E.PC", "CO2 emissions (metric tons per capita)"),
    ("EN.GHG.CO2.PC.CE.AR5", "Carbon dioxide (CO2) emissions excluding LULUCF per capita (t CO2e/capita)"),
    ("AG.LND.FRST.ZS", "Forest area (% of land area)"),
    ("DT.ODA.ODAT.GN.ZS", "Net ODA received (% of GNI)"),
    ("SP.URB.TOTL.IN.ZS", "Urban population (% of total population)"),
    ("NV.IND.MANF.ZS", "Manufacturing, value added (% of GDP)"),
    ("TG.VAL.TOTL.GD.ZS", "Merchandise trade (% of GDP)"),
)

WB_ATTRIBUTION = {
    "text": "The World Bank: World Development Indicators (and other World Bank datasets)",
    "licence": "CC BY 4.0 unless indicated otherwise in the dataset or indicator metadata",
    "url": "https://data.worldbank.org/summary-terms-of-use",
    "note": "Attribute The World Bank and its data providers; do not imply World Bank endorsement.",
}
WB_ATTRIBUTION_TEXT = (
    "The World Bank: World Development Indicators — CC BY 4.0 — "
    "https://data.worldbank.org/summary-terms-of-use"
)

WHO_ATTRIBUTION = {
    "text": "World Health Organization — Global Health Observatory (GHO)",
    "licence": (
        "© WHO; the GHO API page states no licence. WHO terms restrict commercial "
        "redistribution (WHO publications are typically CC BY-NC-SA 3.0 IGO) — "
        "verify WHO terms before reuse."
    ),
    "url": "https://www.who.int/data/gho/info/gho-odata-api",
    "note": "Attribute WHO and do not imply WHO endorsement.",
}
WHO_ATTRIBUTION_TEXT = (
    "WHO Global Health Observatory (GHO) — © WHO; verify WHO terms "
    "(non-commercial reuse with attribution) — https://www.who.int/data/gho/info/gho-odata-api"
)

CAVEATS = [
    "World Bank and WHO publish annual or periodic statistics with publication lags; the latest year varies by indicator and country and is not real-time.",
    "World Bank and WHO use different indicator codespaces and definitions: a code valid in one is not valid in the other. World Bank codes look like NY.GDP.MKTP.CD; WHO GHO codes look like WHOSIS_000001.",
    "World Bank country list entries include regional and income aggregates (region 'Aggregates') as well as countries.",
    "WHO GHO rows can be disaggregated by dimensions (for example Dim1 = SEX_BTSX, SEX_FMLE, SEX_MLE) and carry uncertainty ranges in Value; this plugin preserves dim1, display, low and high alongside the numeric value.",
    "Values can be missing, revised or restated; check the source and definitions before citing or comparing across sources.",
    "Not real-time data and not a substitute for official statistical releases.",
]

LIVE_NOTES = [
    (
        "Live probe 2027-01-02: https://api.worldbank.org/v2/country?format=json&per_page=300 "
        "returned 296 entries in one page; the indicator catalog returned 29,544 indicators "
        "across 296 pages at per_page=100. The API ignores q= and search= on /indicator, so "
        "there is no server-side text search; global_indicators uses exact code lookups plus "
        "a curated common-indicator list."
    ),
    (
        "Live probe 2027-01-02: https://ghoapi.azureedge.net/api/Indicator returned 3,099 WHO "
        "indicators (~366 KB with $select=IndicatorCode,IndicatorName); data endpoint "
        "/api/WHOSIS_000001?$filter=SpatialDim eq 'CAN' returned rows. OData $filter, $select, "
        "$orderby and $top worked; contains() worked for indicator names while substringof was "
        "rejected with HTTP 400; field names are case-sensitive (SpatialDim, TimeDim, "
        "NumericValue, Dim1, Low, High, Date). Unknown indicator codes return HTTP 404 with an "
        "empty body."
    ),
    (
        "Live probe 2027-01-02: the World Bank API can be slow (one request took ~22.6 s; "
        "subsequent requests were under a second). The default request timeout is 45 s."
    ),
    (
        "Keyless; no API key, telemetry, subprocesses or local files. Requests contact only "
        "api.worldbank.org and ghoapi.azureedge.net over HTTPS with User-Agent "
        "'Eva Global Stats/0.1'."
    ),
]

Fetcher = Callable[[str, dict[str, str]], Any]


class GlobalError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
    """Parse a number defensively; reject bools and non-finite values."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.count(",") == 1 and "." not in text:
            text = text.replace(",", ".")
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def _strict_int(value: Any, name: str, low: int, high: int) -> int:
    number = _num(value)
    if number is None or not float(number).is_integer():
        raise GlobalError(f"{name} must be an integer between {low} and {high}.", reason="invalid_args")
    ivalue = int(number)
    if not low <= ivalue <= high:
        raise GlobalError(f"{name} must be between {low} and {high} (got {ivalue}).", reason="invalid_args")
    return ivalue


def _year_value(value: Any) -> int | str | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    text = _clean(value)
    if not text:
        return None
    if re.fullmatch(r"\d{4}", text):
        return int(text)
    return text


def _wb_error_message(payload: Any) -> str | None:
    """Return the World Bank API error message, if the payload is an error."""
    item = None
    if isinstance(payload, dict) and "message" in payload:
        item = payload
    elif isinstance(payload, list) and len(payload) == 1 and isinstance(payload[0], dict) and "message" in payload[0]:
        item = payload[0]
    if item is None:
        return None
    messages = item.get("message")
    parts: list[str] = []
    if isinstance(messages, list):
        for entry in messages:
            if isinstance(entry, dict):
                text = _clean(entry.get("value")) or _clean(entry.get("key"))
            else:
                text = _clean(entry)
            if text:
                parts.append(text)
    elif isinstance(messages, str):
        text = _clean(messages)
        if text:
            parts.append(text)
    return "; ".join(parts) or "World Bank API error"


def _normalize_country(row: dict[str, Any]) -> dict[str, Any] | None:
    iso3 = _clean(row.get("id"))
    if not iso3:
        return None
    region = row.get("region") if isinstance(row.get("region"), dict) else {}
    income = row.get("incomeLevel") if isinstance(row.get("incomeLevel"), dict) else {}
    return {
        "iso2": _clean(row.get("iso2Code")),
        "iso3": iso3,
        "name": _clean(row.get("name")) or iso3,
        "region": _clean(region.get("value")),
        "income_level": _clean(income.get("value")),
    }


def _normalize_wb_indicator(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    code = _clean(item.get("id"))
    name = _clean(item.get("name"))
    if not code or not name:
        return None
    topic_names: list[str] = []
    topics = item.get("topics")
    if isinstance(topics, list):
        for topic in topics:
            if isinstance(topic, dict):
                text = _clean(topic.get("value"))
                if text and text not in topic_names:
                    topic_names.append(text)
    return {
        "code": code,
        "name": name,
        "source": "wb",
        "topic": ", ".join(topic_names) or None,
    }


def _normalize_who_indicator(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    code = _clean(item.get("IndicatorCode"))
    if not code:
        return None
    return {
        "code": code,
        "name": _clean(item.get("IndicatorName")) or code,
        "source": "who",
        "topic": None,
    }


def _decode_json(body: bytes) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise GlobalError("Upstream sent an unreadable gzip response.", reason="bad_upstream_response") from exc
    if len(body) > MAX_BODY_BYTES:
        raise GlobalError("Response too large.", reason="too_large")
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise GlobalError("Upstream response was not valid JSON.", reason="bad_upstream_response") from exc


def _http_detail(exc: urllib.error.HTTPError) -> str:
    try:
        raw = exc.read(4096)
    except Exception:  # noqa: BLE001 - error body is best effort
        return ""
    if not raw:
        return ""
    text = raw.decode("utf-8", "replace")
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict) and _clean(err.get("message")):
            return f": {_clean(err.get('message'))[:240]}"
        if isinstance(err, str) and _clean(err):
            return f": {_clean(err)[:240]}"
        if _clean(parsed.get("message")):
            return f": {_clean(parsed.get('message'))[:240]}"
    text = re.sub(r"<[^>]+>", " ", text)
    text = " ".join(text.split())
    return f": {text[:240]}" if text else ""


class GlobalStore:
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
            except Exception:  # noqa: BLE001 - tolerate odd settings hosts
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
        return float(self._int_setting("request_timeout_seconds", 45, 5, 120))

    def _default_limit(self) -> int:
        return self._int_setting("default_limit", 20, 1, 50)

    def _default_data_limit(self) -> int:
        return min(self._default_limit(), MAX_DATA_LIMIT)

    # -- HTTP -----------------------------------------------------------------

    def _get_json(self, source: str, url: str) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                return self._fetcher(url, dict(headers))
            except GlobalError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise GlobalError(f"{source}: request failed ({type(exc).__name__})", reason="network") from exc
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                raw = response.read(MAX_BODY_BYTES + 1)
                if len(raw) > MAX_BODY_BYTES:
                    raise GlobalError(f"{source}: response too large", reason="too_large")
                return _decode_json(raw)
        except GlobalError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            detail = _http_detail(exc)
            if code == 429:
                raise GlobalError(f"{source}: rate limit hit (HTTP 429); wait before retrying{detail}", reason="rate_limited") from exc
            if code == 404:
                raise GlobalError(f"{source}: HTTP 404 (not found){detail}", reason="not_found") from exc
            if code == 400:
                raise GlobalError(f"{source}: HTTP 400 (bad request){detail}", reason="bad_request") from exc
            raise GlobalError(f"{source}: HTTP {code}{detail}", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise GlobalError(f"{source}: network error ({type(exc).__name__})", reason="network") from exc
        except (ValueError, TypeError) as exc:
            raise GlobalError(f"{source}: response was not valid JSON", reason="bad_upstream_response") from exc

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": VERSION,
            "keyless": True,
            "probed_on": PROBED_ON,
            "sources": {
                "world_bank": {
                    "name": "World Bank Indicators API v2",
                    "base_url": WB_BASE,
                    "keyless": True,
                    "data_frequency": "annual/periodic; publication lag varies by indicator",
                    "endpoints": {
                        "countries": f"{WB_BASE}/country?format=json&per_page={WB_COUNTRY_PER_PAGE}",
                        "indicator_catalog": f"{WB_BASE}/indicator?format=json&per_page={{per_page}}&page={{page}}",
                        "indicator": f"{WB_BASE}/indicator/{{code}}?format=json",
                        "data": f"{WB_BASE}/country/{{iso3}}/indicator/{{code}}?format=json&per_page={{per_page}}&date={{year_from}}:{{year_to}}",
                    },
                    "response_shape": "[{page, pages, per_page, total, ...}, [rows]]; errors return HTTP 200 with [{message: [...]}]",
                    "notes": [
                        "Countries: 296 entries live on 2027-01-02 (one page at per_page=300); includes regional and income aggregates.",
                        "Indicator catalog: 29,544 indicators across 296 pages at per_page=100; q/search parameters are ignored (no server-side text search).",
                        "Data rows: indicator {id, value}, country {id, value}, countryiso3code, date, value, unit, obs_status, decimal; meta includes lastupdated.",
                        "Exact indicator lookup /indicator/{code}?format=json works for live name/topic metadata; invalid country or indicator returns an API message array with HTTP 200.",
                    ],
                },
                "who": {
                    "name": "WHO Global Health Observatory (GHO) OData API",
                    "base_url": WHO_BASE,
                    "keyless": True,
                    "data_frequency": "annual/periodic; GHO vintages updated over time",
                    "endpoints": {
                        "indicators": f"{WHO_BASE}/Indicator?$select=IndicatorCode,IndicatorName",
                        "indicator_meta": f"{WHO_BASE}/Indicator?$filter=IndicatorCode eq '{{code}}'&$select=IndicatorCode,IndicatorName",
                        "data": f"{WHO_BASE}/{{code}}?$filter=SpatialDim eq '{{iso3}}'&$orderby=TimeDim desc&$top={{limit}}",
                    },
                    "response_shape": "{'@odata.context', 'value': [rows]}; fields are PascalCase",
                    "notes": [
                        "Indicator catalog: 3,099 indicators live on 2027-01-02 (~366 KB with $select=IndicatorCode,IndicatorName).",
                        "Data rows: IndicatorCode, SpatialDim, SpatialDimType, TimeDim, TimeDimType, Dim1, Dim2, Dim3, Value, NumericValue, Low, High, Comments, Date.",
                        "OData $filter, $select, $orderby and $top work; contains() works for indicator names; substringof is not supported (HTTP 400); field names are case-sensitive.",
                        "IndicatorCode eq '<code>' filtering is case-insensitive; indicator data endpoint is /api/{IndicatorCode}; unknown codes return HTTP 404 with an empty body.",
                        "Rows can be disaggregated (for example Dim1 = SEX_BTSX/SEX_FMLE/SEX_MLE); values include uncertainty ranges in Value.",
                    ],
                },
            },
            "limits": {
                "countries_max_limit": MAX_COUNTRIES_LIMIT,
                "indicators_max_limit": MAX_INDICATORS_LIMIT,
                "data_max_limit": MAX_DATA_LIMIT,
                "year_min": MIN_YEAR,
                "year_max": MAX_YEAR,
                "response_bytes_max": MAX_BODY_BYTES,
                "wb_country_page_size": WB_COUNTRY_PER_PAGE,
                "who_indicator_catalog_observed": 3099,
                "wb_indicator_catalog_observed": 29544,
            },
            "settings": {
                "request_timeout_seconds": self._timeout(),
                "default_limit": self._default_limit(),
            },
            "timeout_seconds": self._timeout(),
            "attribution": {
                "world_bank": dict(WB_ATTRIBUTION),
                "who": dict(WHO_ATTRIBUTION),
            },
            "caveats": list(CAVEATS),
            "notes": list(LIVE_NOTES),
        }

    # -- countries ------------------------------------------------------------

    def countries(
        self, query: Any = None, limit: Any = None, source: Any = "wb"
    ) -> dict[str, Any]:
        if source != "wb":
            raise GlobalError(
                "global_countries supports source 'wb' (World Bank) only; WHO GHO has no "
                "country catalog endpoint in this plugin.",
                reason="invalid_source",
            )
        lim = self._default_limit() if limit is None else _strict_int(
            limit, "limit", 1, MAX_COUNTRIES_LIMIT
        )
        q = None
        if query is not None:
            if not isinstance(query, str):
                raise GlobalError("query must be text.", reason="invalid_query")
            q = _clean(query)
            if q is None:
                raise GlobalError("query must not be empty when provided.", reason="invalid_query")
        payload = self._get_json("wb", f"{WB_BASE}/country?format=json&per_page={WB_COUNTRY_PER_PAGE}")
        message = _wb_error_message(payload)
        if message:
            raise GlobalError(f"World Bank country list failed: {message}", reason="upstream_error")
        if not (isinstance(payload, list) and len(payload) == 2 and isinstance(payload[1], list)):
            raise GlobalError(
                "World Bank returned an unexpected country list shape.",
                reason="bad_upstream_response",
            )
        rows = []
        for row in payload[1]:
            if isinstance(row, dict):
                normalized = _normalize_country(row)
                if normalized is not None:
                    rows.append(normalized)
        rows.sort(key=lambda row: (row["name"].casefold(), row["iso3"]))
        matched = rows
        if q:
            needle = q.casefold()
            matched = [
                row
                for row in rows
                if needle in row["iso3"].casefold()
                or needle in (row["iso2"] or "").casefold()
                or needle in row["name"].casefold()
                or needle in (row["region"] or "").casefold()
                or needle in (row["income_level"] or "").casefold()
            ]
        selected = matched[:lim]
        return {
            "ok": True,
            "source": "wb",
            "query": q,
            "count": len(selected),
            "total_matched": len(matched),
            "total_countries": len(rows),
            "limit": lim,
            "countries": selected,
            "attribution": WB_ATTRIBUTION_TEXT,
            "note": (
                "World Bank country list includes regional and income aggregates "
                "(region 'Aggregates') as well as countries; filter with query to match "
                "name, ISO2/ISO3, region or income level."
            ),
        }

    # -- indicators -----------------------------------------------------------

    def _wb_indicator_exact(self, code: str) -> dict[str, Any] | None:
        if not INDICATOR_CODE_RE.fullmatch(code):
            return None
        url = f"{WB_BASE}/indicator/{urllib.parse.quote(code, safe='')}?format=json"
        payload = self._get_json("wb", url)
        if _wb_error_message(payload):
            return None
        if not (isinstance(payload, list) and len(payload) == 2 and isinstance(payload[1], list)):
            return None
        for item in payload[1]:
            normalized = _normalize_wb_indicator(item)
            if normalized is not None:
                return normalized
        return None

    def _wb_indicators(self, query: str | None, lim: int) -> dict[str, Any]:
        if query is None:
            url = f"{WB_BASE}/indicator?format=json&per_page={lim}&page=1"
            payload = self._get_json("wb", url)
            message = _wb_error_message(payload)
            if message:
                raise GlobalError(f"World Bank indicator catalog failed: {message}", reason="upstream_error")
            if not (isinstance(payload, list) and len(payload) == 2 and isinstance(payload[1], list)):
                raise GlobalError(
                    "World Bank returned an unexpected indicator catalog shape.",
                    reason="bad_upstream_response",
                )
            meta = payload[0] if isinstance(payload[0], dict) else {}
            rows = []
            for item in payload[1]:
                normalized = _normalize_wb_indicator(item)
                if normalized is not None:
                    rows.append(normalized)
            total = _num(meta.get("total"))
            total_int = int(total) if isinstance(total, (int, float)) and float(total).is_integer() else None
            return {
                "ok": True,
                "source": "wb",
                "query": None,
                "count": len(rows[:lim]),
                "total_matched": total_int if total_int is not None else len(rows),
                "total_catalog": total_int,
                "limit": lim,
                "indicators": rows[:lim],
                "attribution": WB_ATTRIBUTION_TEXT,
                "note": (
                    "First page of the World Bank indicator catalog. The API has no server-side "
                    "text search; pass query as an exact indicator code (e.g. NY.GDP.MKTP.CD) or "
                    "a term matched against the curated common-indicator list."
                ),
            }

        q = self._validate_query(query)
        exact = self._wb_indicator_exact(q) if INDICATOR_CODE_RE.fullmatch(q) else None
        results: list[dict[str, Any]] = []
        seen: set[str] = set()
        if exact is not None:
            results.append(exact)
            seen.add(exact["code"].casefold())
        needle = q.casefold()
        curated_hits = 0
        for code, name in CURATED_WB_INDICATORS:
            if needle in code.casefold() or needle in name.casefold():
                if code.casefold() not in seen:
                    results.append({"code": code, "name": name, "source": "wb", "topic": None})
                    seen.add(code.casefold())
                    curated_hits += 1
        selected = results[:lim]
        if results:
            if exact is not None and curated_hits == 0:
                scope = "exact"
                note = "Exact indicator lookup from the World Bank Indicators API v2."
            else:
                scope = "exact+curated" if exact is not None else "curated"
                note = (
                    "Matched an exact indicator code plus a curated snapshot of common World Bank "
                    "indicators; the full catalog has about 29,544 indicators and the API has no "
                    "server-side text search (q/search parameters are ignored). Use an exact code "
                    "for live metadata; curated names may lag."
                )
        else:
            scope = "none"
            note = (
                "No World Bank indicator matched an exact code or the curated common-indicator "
                "list. The catalog has about 29,544 indicators and no server-side text search; "
                "supply an exact code (e.g. NY.GDP.MKTP.CD) or browse "
                "https://data.worldbank.org/indicator."
            )
        return {
            "ok": True,
            "source": "wb",
            "query": q,
            "count": len(selected),
            "total_matched": len(results),
            "limit": lim,
            "search_scope": scope,
            "indicators": selected,
            "attribution": WB_ATTRIBUTION_TEXT,
            "note": note,
        }

    def _who_indicators(self, query: str | None, lim: int) -> dict[str, Any]:
        url = f"{WHO_BASE}/Indicator?" + urllib.parse.urlencode(
            {"$select": "IndicatorCode,IndicatorName"}, safe="$,"
        )
        payload = self._get_json("who", url)
        rows = self._who_rows(payload, "WHO GHO indicator list")
        normalized = []
        for item in rows:
            row = _normalize_who_indicator(item)
            if row is not None:
                normalized.append(row)
        total_catalog = len(normalized)
        if query is None:
            matched = sorted(normalized, key=lambda row: (row["name"].casefold(), row["code"].casefold()))
            q = None
            note = (
                f"Full WHO GHO indicator catalog fetched ({total_catalog} indicators) and sorted "
                "by name; pass query to filter case-insensitively by code or name."
            )
        else:
            q = self._validate_query(query)
            needle = q.casefold()

            def rank(row: dict[str, Any]) -> tuple[int, str, str]:
                code = row["code"].casefold()
                name = row["name"].casefold()
                if code == needle:
                    return (0, name, code)
                if code.startswith(needle):
                    return (1, name, code)
                if name.startswith(needle):
                    return (2, name, code)
                return (3, name, code)

            matched = [
                row
                for row in normalized
                if needle in row["code"].casefold() or needle in row["name"].casefold()
            ]
            matched.sort(key=rank)
            note = (
                "Filtered the full WHO GHO indicator catalog client-side, case-insensitively by "
                "code and name (WHO GHO indicator names/codes are not searchable via substringof; "
                "contains() exists in OData but is case-sensitive)."
            )
        selected = matched[:lim]
        return {
            "ok": True,
            "source": "who",
            "query": q,
            "count": len(selected),
            "total_matched": len(matched),
            "total_catalog": total_catalog,
            "limit": lim,
            "indicators": selected,
            "attribution": WHO_ATTRIBUTION_TEXT,
            "note": note,
        }

    def indicators(self, source: Any = "wb", query: Any = None, limit: Any = None) -> dict[str, Any]:
        if source not in ("wb", "who"):
            raise GlobalError("source must be 'wb' or 'who'.", reason="invalid_source")
        if query is not None and not isinstance(query, str):
            raise GlobalError("query must be text.", reason="invalid_query")
        lim = self._default_limit() if limit is None else _strict_int(
            limit, "limit", 1, MAX_INDICATORS_LIMIT
        )
        if source == "wb":
            return self._wb_indicators(query, lim)
        return self._who_indicators(query, lim)

    def _validate_query(self, query: Any) -> str:
        if not isinstance(query, str):
            raise GlobalError("query must be text.", reason="invalid_query")
        text = _clean(query)
        if text is None:
            raise GlobalError("query must not be empty when provided.", reason="invalid_query")
        if len(text) > 120:
            raise GlobalError("query must be at most 120 characters.", reason="invalid_query")
        return text

    @staticmethod
    def _who_rows(payload: Any, label: str) -> list[Any]:
        if not isinstance(payload, dict) or not isinstance(payload.get("value"), list):
            raise GlobalError(f"{label} returned an unexpected response shape.", reason="bad_upstream_response")
        return payload["value"]

    # -- data -----------------------------------------------------------------

    def data(
        self,
        source: Any = "wb",
        country: Any = None,
        indicator: Any = None,
        year_from: Any = None,
        year_to: Any = None,
        limit: Any = None,
    ) -> dict[str, Any]:
        if source not in ("wb", "who"):
            raise GlobalError("source must be 'wb' or 'who'.", reason="invalid_source")
        if not isinstance(country, str) or not ISO3_RE.fullmatch(country.strip()):
            raise GlobalError(
                f"country must be a 3-letter ISO3 code such as CAN (got {country!r}).",
                reason="invalid_country",
            )
        iso3 = country.strip().upper()
        if not isinstance(indicator, str) or not INDICATOR_CODE_RE.fullmatch(indicator.strip()):
            raise GlobalError(
                "indicator must be a single code (letters, digits, dot, underscore or hyphen; "
                "max 80 chars), e.g. NY.GDP.MKTP.CD for World Bank or WHOSIS_000001 for WHO.",
                reason="invalid_indicator",
            )
        code = indicator.strip()
        start = None if year_from is None else _strict_int(year_from, "year_from", MIN_YEAR, MAX_YEAR)
        end = None if year_to is None else _strict_int(year_to, "year_to", MIN_YEAR, MAX_YEAR)
        if start is not None and end is not None and start > end:
            raise GlobalError("year_from must be less than or equal to year_to.", reason="invalid_year_range")
        lim = self._default_data_limit() if limit is None else _strict_int(
            limit, "limit", 1, MAX_DATA_LIMIT
        )
        if source == "wb":
            return self._wb_data(iso3, code, start, end, lim)
        return self._who_data(iso3, code, start, end, lim)

    def _wb_data(
        self, iso3: str, code: str, year_from: int | None, year_to: int | None, lim: int
    ) -> dict[str, Any]:
        params: list[tuple[str, str]] = [("format", "json"), ("per_page", str(lim))]
        if year_from is not None or year_to is not None:
            start = year_from if year_from is not None else MIN_YEAR
            end = year_to if year_to is not None else MAX_YEAR
            params.append(("date", f"{start}:{end}"))
        url = (
            f"{WB_BASE}/country/{iso3}/indicator/{urllib.parse.quote(code, safe='')}?"
            + urllib.parse.urlencode(params)
        )
        payload = self._get_json("wb", url)
        message = _wb_error_message(payload)
        if message:
            raise GlobalError(
                f"World Bank rejected country '{iso3}' or indicator '{code}' ({message}). "
                "Check the ISO3 country code and the World Bank indicator code (e.g. "
                "NY.GDP.MKTP.CD). WHO GHO codes such as WHOSIS_000001 are not valid World "
                "Bank codes — use source='who' for those.",
                reason="invalid_request",
            )
        if not (
            isinstance(payload, list)
            and len(payload) == 2
            and isinstance(payload[0], dict)
        ):
            raise GlobalError("World Bank returned an unexpected data shape.", reason="bad_upstream_response")
        meta = payload[0]
        rows = payload[1] if isinstance(payload[1], list) else []
        values: list[dict[str, Any]] = []
        country_name: str | None = None
        indicator_name: str | None = None
        skipped = 0
        for row in rows:
            if not isinstance(row, dict):
                continue
            if country_name is None and isinstance(row.get("country"), dict):
                country_name = _clean(row["country"].get("value"))
            if indicator_name is None and isinstance(row.get("indicator"), dict):
                indicator_name = _clean(row["indicator"].get("value"))
            raw_value = row.get("value")
            value = _num(raw_value)
            if raw_value is None or value is None:
                skipped += 1
                continue
            year = _year_value(row.get("date"))
            if year is None:
                skipped += 1
                continue
            values.append({
                "year": year,
                "value": value,
                "unit": _clean(row.get("unit")),
                "status": _clean(row.get("obs_status")),
            })
        values.sort(
            key=lambda entry: (
                (0, -entry["year"]) if isinstance(entry["year"], int) else (1, str(entry["year"]))
            )
        )
        selected = values[:lim]
        if indicator_name is None:
            try:
                info = self._wb_indicator_exact(code)
            except GlobalError:
                info = None
            if info is not None:
                indicator_name = info["name"]
        note = (
            "No non-null observations returned for this country, indicator and year range."
            if not selected
            else "World Bank data are annual or periodic statistics with publication lags; "
            "the latest year varies by indicator and values may be revised."
        )
        return {
            "ok": True,
            "source": "wb",
            "country": country_name or iso3,
            "iso3": iso3,
            "indicator_code": code,
            "indicator_name": indicator_name,
            "values": selected,
            "count": len(selected),
            "limit": lim,
            "year_from": year_from,
            "year_to": year_to,
            "meta": {
                "page": meta.get("page"),
                "pages": meta.get("pages"),
                "total": meta.get("total"),
                "last_updated": meta.get("lastupdated"),
                "missing_skipped": skipped,
            },
            "attribution": WB_ATTRIBUTION_TEXT,
            "caveats": list(CAVEATS),
            "note": note,
        }

    @staticmethod
    def _who_value_sort_key(entry: dict[str, Any]) -> tuple[int, int, str]:
        year = entry.get("year")
        dim = str(entry.get("dim1") or "")
        if isinstance(year, int):
            return (0, -year, dim)
        return (1, 0, f"{year or ''}:{dim}")

    def _who_data(
        self, iso3: str, code: str, year_from: int | None, year_to: int | None, lim: int
    ) -> dict[str, Any]:
        meta_url = f"{WHO_BASE}/Indicator?" + urllib.parse.urlencode(
            {
                "$filter": f"IndicatorCode eq '{code}'",
                "$select": "IndicatorCode,IndicatorName",
            },
            safe="$,",
        )
        meta_payload = self._get_json("who", meta_url)
        meta_rows = self._who_rows(meta_payload, "WHO GHO indicator metadata")
        first = next((row for row in meta_rows if isinstance(row, dict)), None)
        if first is None:
            raise GlobalError(
                f"WHO GHO indicator '{code}' was not found. Use global_indicators(source='who', "
                "query=...) to find a WHO IndicatorCode (e.g. WHOSIS_000001). World Bank codes "
                "such as NY.GDP.MKTP.CD are not valid GHO codes — use source='wb' for those.",
                reason="not_found",
            )
        canonical_code = _clean(first.get("IndicatorCode")) or code
        indicator_name = _clean(first.get("IndicatorName"))
        filter_expr = f"SpatialDim eq '{iso3}'"
        if year_from is not None:
            filter_expr += f" and TimeDim ge {int(year_from)}"
        if year_to is not None:
            filter_expr += f" and TimeDim le {int(year_to)}"
        url = (
            f"{WHO_BASE}/{urllib.parse.quote(canonical_code, safe='')}?"
            + urllib.parse.urlencode(
                {"$filter": filter_expr, "$orderby": "TimeDim desc", "$top": str(lim)},
                safe="$,",
            )
        )
        try:
            payload = self._get_json("who", url)
        except GlobalError as exc:
            if exc.reason == "not_found":
                raise GlobalError(
                    f"WHO GHO indicator '{canonical_code}' was not found at the data endpoint. "
                    "Use global_indicators(source='who', query=...) to check the code; World Bank "
                    "codes such as NY.GDP.MKTP.CD are not valid GHO codes — use source='wb' for those.",
                    reason="not_found",
                ) from exc
            raise
        rows = self._who_rows(payload, "WHO GHO indicator data")
        values: list[dict[str, Any]] = []
        dates: list[str] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            value = _num(row.get("NumericValue"))
            display = _clean(row.get("Value"))
            if value is None:
                value = _num(display)
            if value is None and not display:
                continue
            year = _year_value(row.get("TimeDim"))
            if year is None:
                year = _year_value(row.get("TimeDimensionValue"))
            if year is None:
                continue
            entry: dict[str, Any] = {
                "year": year,
                "value": value,
                "unit": None,
                "status": _clean(row.get("Comments")),
            }
            if display is not None:
                entry["display"] = display
            dim1 = _clean(row.get("Dim1"))
            if dim1 is not None:
                entry["dim1"] = dim1
            low = _num(row.get("Low"))
            if low is not None:
                entry["low"] = low
            high = _num(row.get("High"))
            if high is not None:
                entry["high"] = high
            values.append(entry)
            date = _clean(row.get("Date"))
            if date:
                dates.append(date)
        values.sort(key=self._who_value_sort_key)
        selected = values[:lim]
        notesw: list[str] = []
        if any("dim1" in entry for entry in selected):
            notesw.append(
                "WHO rows are disaggregated (e.g. dim1 = SEX_BTSX/SEX_FMLE/SEX_MLE); dim1 is "
                "preserved so rows are not collapsed into a single value per year."
            )
        if any("display" in entry for entry in selected):
            notesw.append(
                "display preserves WHO's Value string, which can include an uncertainty range; "
                "low/high are numeric bounds when present."
            )
        note = (
            "No observations returned for this WHO indicator and ISO3 country (or year range)."
            if not selected
            else "WHO GHO data are annual or periodic statistics with publication lag; "
            "rows may be disaggregated by dimensions and carry uncertainty ranges."
        )
        return {
            "ok": True,
            "source": "who",
            "country": iso3,
            "iso3": iso3,
            "indicator_code": canonical_code,
            "indicator_name": indicator_name,
            "values": selected,
            "count": len(selected),
            "limit": lim,
            "year_from": year_from,
            "year_to": year_to,
            "meta": {"vintage": max(dates) if dates else None, "missing_skipped": 0},
            "attribution": WHO_ATTRIBUTION_TEXT,
            "caveats": list(CAVEATS),
            "note": note,
            "notes": notesw,
        }
