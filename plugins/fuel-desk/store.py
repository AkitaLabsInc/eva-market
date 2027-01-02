"""U.S. retail fuel prices for the fuel-desk plugin via the EIA API v2.

Source: U.S. Energy Information Administration (EIA) API v2, dataset
``petroleum/pri/gnd`` (Weekly Retail Gasoline and Diesel Prices), route
``https://api.eia.gov/v2/petroleum/pri/gnd/data/``. Verified live on 2027-01-02:

- Keyless requests (and the bare metadata route) return HTTP 403:
  ``{"error": {"code": "API_KEY_MISSING", "message": "No api_key was supplied.
  Please register for one at https://www.eia.gov/opendata/register.php"}}``.
- The ``DEMO_KEY`` demo credential returned HTTP 200 with weekly data, but after a
  handful of queries EIA returned HTTP 429 ``OVER_RATE_LIMIT``
  (``{"error": {"code": "OVER_RATE_LIMIT", ...}}``). It is a shared, heavily
  rate-limited demo key and is never used automatically by this plugin.
- Weekly regular gasoline data on 2027-01-02 had the latest period 2026-12-28:
  U.S. regular 3.318 $/gal (EMM_EPMR_PTE_NUS_DPG), East Coast 3.261
  (EMM_EPMR_PTE_R10_DPG), Midwest 3.046 (R20), Gulf Coast 2.902 (R30),
  Rocky Mountain 3.042 (R40), West Coast 4.424 (R50); U.S. midgrade 3.953
  (EMM_EPMM_PTE_NUS_DPG), U.S. premium 4.356 (EMM_EPMP_PTE_NUS_DPG), U.S. No 2
  diesel 4.708 (EMD_EPD2D_PTE_NUS_DPG). The dataset metadata reports 311 series,
  startPeriod 1990-08-20, endPeriod 2026-12-28, default frequency weekly.
- All 24 series ids used here (regular / midgrade / premium / diesel x US + the
  five PADDs) are listed by ``/v2/petroleum/pri/gnd/facet/series/`` with names
  like "East Coast Regular All Formulations Retail Gasoline Prices (Dollars per
  Gallon)" and "West Coast No 2 Diesel Retail Prices (Dollars per Gallon)".

Every request carries the key as the ``api_key`` query parameter (settings
``eia_api_key`` or env ``EIA_API_KEY``). The key is redacted from every error
message and never appears in results or status output. Production transport is
stdlib ``urllib`` only: HTTPS, per-request timeout, descriptive User-Agent and a
2 MiB response cap. Tests inject a ``fetcher(method, url, headers, data)``
returning :class:`HttpResult`, or monkeypatch ``urllib.request.urlopen``, so no
test touches the network.

EIA weekly retail prices are survey averages (not station prices), cover the
United States only (no Canadian data), and lag the survey week by several days.
"""
from __future__ import annotations

import gzip
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

VERSION = "0.1.0"
USER_AGENT = "Eva Fuel Desk/0.1 (contact@example.invalid)"
VERIFIED_DATE = "2027-01-02"
API_BASE = "https://api.eia.gov/v2/"
ROUTE = "petroleum/pri/gnd/data/"
DATA_URL = API_BASE + ROUTE
DATASET_URL = API_BASE + "petroleum/pri/gnd/"
DOCS_URL = "https://www.eia.gov/opendata/"
SIGNUP_URL = "https://www.eia.gov/opendata/register.php"

KEY_SETTING = "eia_api_key"
KEY_ENV = "EIA_API_KEY"
MAX_JSON_BYTES = 2 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 15
DEFAULT_WEEKS = 1
MAX_WEEKS = 12
REGIONS_BATCH_LENGTH = 36

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
}

UNIT = "$/gal"

# fuel key -> (label, EIA product code, series prefix)
FUELS: dict[str, dict[str, str]] = {
    "regular": {"label": "Regular gasoline", "product": "EPMR", "prefix": "EMM"},
    "midgrade": {"label": "Midgrade gasoline", "product": "EPMM", "prefix": "EMM"},
    "premium": {"label": "Premium gasoline", "product": "EPMP", "prefix": "EMM"},
    "diesel": {"label": "No 2 diesel", "product": "EPD2D", "prefix": "EMD"},
}

# region key -> (label, EIA duoarea code, PADD label)
REGIONS: dict[str, dict[str, str]] = {
    "us": {"label": "United States", "code": "NUS", "padd": "U.S."},
    "east_coast": {"label": "East Coast (PADD 1)", "code": "R10", "padd": "PADD 1"},
    "midwest": {"label": "Midwest (PADD 2)", "code": "R20", "padd": "PADD 2"},
    "gulf_coast": {"label": "Gulf Coast (PADD 3)", "code": "R30", "padd": "PADD 3"},
    "rocky_mountain": {"label": "Rocky Mountain (PADD 4)", "code": "R40", "padd": "PADD 4"},
    "west_coast": {"label": "West Coast (PADD 5)", "code": "R50", "padd": "PADD 5"},
}

CAVEATS = [
    "EIA weekly retail fuel prices are survey averages for a survey week (period is "
    "the week-ending date, YYYY-MM-DD) and are published with a lag of several days "
    "to about a week — the latest point is not today's price.",
    "Regional values are averages for the United States and its five PADDs, not "
    "station prices. They cannot tell you what a specific gas station charges; use "
    "them for trends and regional comparisons only.",
    "Coverage is US only. EIA publishes national and PADD regional averages in this "
    "dataset (it also has state series, which this plugin does not expose). Canadian "
    "retail fuel prices are not covered — no clean open API was verified; use "
    "official Canadian sources manually.",
    "An EIA API v2 key is required (sent as the api_key query parameter). Keyless "
    "requests return HTTP 403 API_KEY_MISSING. Register free at "
    + SIGNUP_URL
    + ".",
    "DEMO_KEY was probed live on 2027-01-02: it returned HTTP 200 for a single "
    "query but is a shared, heavily rate-limited demo credential (HTTP 429 "
    "OVER_RATE_LIMIT after a few matrix queries). This plugin never uses DEMO_KEY "
    "automatically — set your own key.",
    "Diesel uses the 'No 2 Diesel Retail Prices' series (EMD_EPD2D_PTE_*); EIA also "
    "publishes an ultra-low-sulfur diesel variant (EMD_EPD2DXL0_PTE_*) that this "
    "plugin does not expose.",
    "EIA rounds values to three decimals ($/gal). A missing survey week is omitted "
    "rather than interpolated; if the series returns no rows the tool returns "
    "ToolError no_data.",
    "The API key is sent only to api.eia.gov as the api_key query parameter and is "
    "redacted from errors, status and results.",
]

NOTES = [
    "Dataset endpoints verified live on 2027-01-02: "
    "https://api.eia.gov/v2/petroleum/pri/gnd/data/ and "
    "https://api.eia.gov/v2/petroleum/pri/gnd/facet/series/ (311 series); "
    "keyless requests returned HTTP 403 API_KEY_MISSING.",
    "Series ids: regular EMM_EPMR_PTE_<AREA>_DPG, midgrade EMM_EPMM_PTE_<AREA>_DPG, "
    "premium EMM_EPMP_PTE_<AREA>_DPG, diesel EMD_EPD2D_PTE_<AREA>_DPG with AREA in "
    "NUS (US), R10 (East Coast), R20 (Midwest), R30 (Gulf Coast), R40 (Rocky "
    "Mountain), R50 (West Coast). All 24 ids are listed in the series facet "
    "metadata; live values were confirmed for the latest period 2026-12-28.",
    "fuel_status is offline (no network). fuel_prices and fuel_regions fetch live "
    "once per call; there is no cache, telemetry, subprocess or local storage.",
]


class FuelError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        status: int | None = None,
        signup_url: str | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status
        self.signup_url = signup_url


@dataclass(frozen=True)
class HttpResult:
    """Decoded transport result returned by an injected fetcher."""

    status: int
    headers: Mapping[str, str]
    body: bytes


Fetcher = Callable[[str, str, dict[str, str], bytes | None], "HttpResult"]


# -- helpers -------------------------------------------------------------------


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _int_value(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def series_id(fuel: str, region: str) -> str:
    """Return the verified EIA series id for a fuel and region key."""
    f = FUELS[fuel]
    r = REGIONS[region]
    return f"{f['prefix']}_{f['product']}_PTE_{r['code']}_DPG"


def _redact(text: Any, key: str) -> str:
    value = str(text or "")
    if key:
        value = value.replace(key, "[redacted]")
    return value


def _lookup_fuel(value: Any) -> str:
    if value is None:
        return "regular"
    key = _clean(value)
    if not key or key.casefold() not in FUELS:
        raise FuelError(
            f"Unknown fuel {value!r}. Supported fuels: " + ", ".join(FUELS) + ".",
            reason="invalid_fuel",
        )
    return key.casefold()


def _lookup_region(value: Any) -> str:
    if value is None:
        return "us"
    key = _clean(value)
    if not key or key.casefold() not in REGIONS:
        raise FuelError(
            f"Unknown region {value!r}. Supported regions: " + ", ".join(REGIONS) + ".",
            reason="invalid_region",
        )
    return key.casefold()


def _weeks_value(value: Any) -> int:
    if value is None:
        return DEFAULT_WEEKS
    number = _int_value(value)
    if number is None:
        raise FuelError("weeks must be an integer.", reason="invalid_weeks")
    if number < 1:
        raise FuelError(
            f"weeks must be between 1 and {MAX_WEEKS}.", reason="invalid_weeks"
        )
    if number > MAX_WEEKS:
        raise FuelError(
            f"weeks must be at most {MAX_WEEKS} (requested {number}).", reason="invalid_weeks"
        )
    return number


def _decode_json(source: str, body: bytes) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise FuelError(
                f"{source}: unreadable gzip response.", reason="bad_upstream_response"
            ) from exc
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise FuelError(
            f"{source}: response was not valid JSON.", reason="bad_upstream_response"
        ) from exc


def _api_error_fields(body: bytes) -> tuple[str | None, str | None]:
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError):
        return None, None
    if not isinstance(payload, Mapping):
        return None, None
    error = payload.get("error")
    if not isinstance(error, Mapping):
        return None, None
    return _clean(error.get("code")), _clean(error.get("message"))


def _error_from_code(
    code: str | None, message: str | None, *, status: int | None = None, key: str = ""
) -> FuelError:
    code_text = code or ""
    upstream = _redact(message or "", key)
    if code_text.upper() == "API_KEY_MISSING":
        return FuelError(
            "EIA API key required. Register a free key at "
            + SIGNUP_URL
            + " and set the eia_api_key plugin setting or the EIA_API_KEY "
            "environment variable.",
            reason="missing_key",
            status=status,
            signup_url=SIGNUP_URL,
        )
    if code_text.upper() in ("API_KEY_INVALID", "INVALID_API_KEY", "API_KEY_REJECTED"):
        return FuelError(
            "EIA rejected the API key"
            + (f" ({code_text})" if code_text else "")
            + (f": {upstream}" if upstream else "."),
            reason="invalid_key",
            status=status,
        )
    if code_text.upper() == "OVER_RATE_LIMIT":
        return FuelError(
            "EIA rate limit exceeded (OVER_RATE_LIMIT). Wait before retrying; a "
            "shared DEMO_KEY is rate-limited quickly.",
            reason="rate_limited",
            status=status,
        )
    suffix = f" ({code_text})" if code_text else ""
    detail = f" {upstream}" if upstream else ""
    return FuelError(
        f"EIA API error{suffix}.{detail}".strip(),
        reason="bad_upstream_response",
        status=status,
    )


def _http_error(status: int, body: bytes, key: str = "") -> FuelError:
    code, message = _api_error_fields(body)
    if status in (401, 403):
        if (code or "").upper() == "API_KEY_MISSING" or (
            message and "no api_key" in message.casefold()
        ):
            return _error_from_code("API_KEY_MISSING", message, status=status, key=key)
        msg = "EIA rejected the API key"
        if code:
            msg += f" ({code})"
        msg += "."
        if message:
            msg += f" {_redact(message, key)}"
        return FuelError(msg, reason="invalid_key", status=status)
    if status == 429:
        return _error_from_code("OVER_RATE_LIMIT", message, status=status, key=key)
    if status == 400:
        reason = "bad_request"
    elif status == 404:
        reason = "not_found"
    else:
        reason = "http"
    msg = f"EIA: HTTP {status}"
    if code:
        msg += f" ({code})"
    msg += "."
    if message:
        msg += f" {_redact(message, key)}"
    return FuelError(msg, reason=reason, status=status)


def _point(row: Any, expected_series: str) -> dict[str, Any] | None:
    if not isinstance(row, Mapping):
        return None
    period = _clean(row.get("period"))
    value = _num(row.get("value"))
    if not period or value is None:
        return None
    series = _clean(row.get("series")) or expected_series
    return {"period": period, "value": float(value), "series_id": series}


class FuelStore:
    """EIA weekly retail fuel price lookups with injectable transport."""

    def __init__(self, services: Any, *, fetcher: Fetcher | None = None) -> None:
        self._services = services
        self._fetcher = fetcher
        self._settings = self._read_settings()

    # -- settings + key -------------------------------------------------------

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
        return float(self._int_setting("request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS, 1, 120))

    def _key_info(self) -> tuple[str, str | None]:
        """Return (key, source) where source is 'settings', 'env' or None. Never expose key."""
        settings = getattr(self._services, "settings", None)
        if settings is not None:
            try:
                value = settings.get(KEY_SETTING, "")
            except Exception:
                value = ""
            if isinstance(value, str) and value.strip():
                return value.strip(), "settings"
        env_value = os.environ.get(KEY_ENV, "")
        if isinstance(env_value, str) and env_value.strip():
            return env_value.strip(), "env"
        return "", None

    def _require_key(self) -> tuple[str, str]:
        key, source = self._key_info()
        if not key:
            raise FuelError(
                "EIA API key required. Register a free key at "
                + SIGNUP_URL
                + " and set the eia_api_key plugin setting or the EIA_API_KEY "
                "environment variable.",
                reason="missing_key",
                signup_url=SIGNUP_URL,
            )
        return key, source or "env"

    # -- HTTP -----------------------------------------------------------------

    def _fetch(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        max_bytes: int = MAX_JSON_BYTES,
        source: str = "EIA",
        key: str = "",
    ) -> HttpResult:
        merged: dict[str, str] = {"User-Agent": USER_AGENT}
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items() if v is not None})
        if self._fetcher is not None:
            try:
                result = self._fetcher(method, url, dict(merged), None)
            except FuelError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise FuelError(
                    _redact(f"{source}: request failed ({type(exc).__name__}).", key),
                    reason="network",
                ) from exc
            status = int(getattr(result, "status", 200) or 0)
            body = bytes(getattr(result, "body", b"") or b"")
            resp_headers = {
                str(k).lower(): str(v)
                for k, v in dict(getattr(result, "headers", {}) or {}).items()
            }
            if status >= 400:
                raise _http_error(status, body, key)
            if len(body) > max_bytes:
                raise FuelError(f"{source}: response too large.", reason="too_large")
            return HttpResult(status=status, headers=resp_headers, body=body)

        request = urllib.request.Request(url, headers=merged, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise FuelError(f"{source}: response too large.", reason="too_large")
                status = int(getattr(response, "status", 200) or 200)
                resp_headers = {
                    str(k).lower(): str(v)
                    for k, v in dict(getattr(response, "headers", {}) or {}).items()
                }
                return HttpResult(status=status, headers=resp_headers, body=body)
        except FuelError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            body = b""
            try:
                body = exc.read(4096) or b""
            except Exception:  # noqa: BLE001 - best effort body read
                body = b""
            try:
                exc.close()
            except Exception:  # noqa: BLE001 - best effort close
                pass
            raise _http_error(code, body, key) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise FuelError(
                _redact(f"{source}: network error ({type(exc).__name__}).", key),
                reason="network",
            ) from exc

    def _query(self, params: list[tuple[str, str]], key: str) -> Any:
        query = urllib.parse.urlencode(params, doseq=True)
        url = DATA_URL + "?" + query
        result = self._fetch(
            "GET",
            url,
            headers={"Accept": "application/json"},
            max_bytes=MAX_JSON_BYTES,
            source="EIA",
            key=key,
        )
        return _decode_json("EIA", result.body)

    def _rows(self, payload: Any, key: str) -> list[Any]:
        if not isinstance(payload, Mapping):
            raise FuelError("EIA: response was not a JSON object.", reason="bad_upstream_response")
        error = payload.get("error")
        if isinstance(error, Mapping):
            code = _clean(error.get("code"))
            message = _clean(error.get("message"))
            raise _error_from_code(code, message, key=key)
        response = payload.get("response")
        if not isinstance(response, Mapping):
            raise FuelError(
                "EIA: response did not include a response object.",
                reason="bad_upstream_response",
            )
        data = response.get("data")
        if not isinstance(data, list):
            raise FuelError(
                "EIA: response did not include a response.data list.",
                reason="bad_upstream_response",
            )
        return data

    # -- metadata / status ----------------------------------------------------

    def status(self) -> dict[str, Any]:
        _key, source = self._key_info()
        return {
            "ok": True,
            "plugin": "fuel-desk",
            "version": VERSION,
            "verified_date": VERIFIED_DATE,
            "key_configured": bool(source),
            "key_source": source,
            "key_setting": KEY_SETTING,
            "key_env": KEY_ENV,
            "signup_url": SIGNUP_URL,
            "docs_url": DOCS_URL,
            "source": {
                "name": "U.S. Energy Information Administration (EIA) API v2",
                "dataset": "petroleum/pri/gnd — Weekly Retail Gasoline and Diesel Prices",
                "api_base": API_BASE.rstrip("/"),
                "data_url": DATA_URL,
                "dataset_url": DATASET_URL,
                "docs_url": DOCS_URL,
                "signup_url": SIGNUP_URL,
                "auth": "api_key query parameter (required); verified 2027-01-02",
                "verified": (
                    "2027-01-02: keyless data and metadata requests returned HTTP 403 "
                    "API_KEY_MISSING; DEMO_KEY returned HTTP 200 with latest period "
                    "2026-12-28 but hit HTTP 429 OVER_RATE_LIMIT after a few queries; "
                    "series facet metadata listed 311 series."
                ),
            },
            "coverage": (
                "United States weekly retail averages: regular, midgrade, premium and "
                "No 2 diesel gasoline/diesel prices for the US and its five PADDs "
                "(East Coast, Midwest, Gulf Coast, Rocky Mountain, West Coast). Not "
                "station prices; no Canadian data."
            ),
            "unit": UNIT,
            "frequency": "weekly",
            "fuels": [
                {
                    "fuel": name,
                    "label": meta["label"],
                    "product_code": meta["product"],
                    "series_pattern": f"{meta['prefix']}_{meta['product']}_PTE_<AREA>_DPG",
                }
                for name, meta in FUELS.items()
            ],
            "regions": [
                {
                    "region": name,
                    "label": meta["label"],
                    "padd": meta["padd"],
                    "area_code": meta["code"],
                    "series_id_regular": series_id("regular", name),
                }
                for name, meta in REGIONS.items()
            ],
            "geography_note": (
                "Only the verified geographies above are exposed: us plus the five "
                "PADD regions. EIA also publishes individual state series in this "
                "dataset, but they are not exposed by this plugin."
            ),
            "demo_key_note": (
                "DEMO_KEY was live-tested on 2027-01-02: HTTP 200 for one query, then "
                "HTTP 429 OVER_RATE_LIMIT after several matrix queries. It is a shared "
                "demo credential and is never used automatically; supply your own key."
            ),
            "canada_note": (
                "Canadian retail fuel prices are not covered: no clean open API was "
                "verified for them. EIA data is US-only."
            ),
            "cache": {
                "mode": "none — live fetch per call",
                "note": (
                    "EIA updates weekly (new survey week normally Monday); each call "
                    "fetches live once and nothing is cached locally."
                ),
            },
            "timeout_seconds": self._timeout(),
            "limits": {
                "weeks_default": DEFAULT_WEEKS,
                "weeks_max": MAX_WEEKS,
                "regions_batch_length": REGIONS_BATCH_LENGTH,
                "fuel_keys": list(FUELS),
                "region_keys": list(REGIONS),
            },
            "caveats": list(CAVEATS),
            "notes": list(NOTES),
        }

    # -- prices ---------------------------------------------------------------

    def prices(self, fuel: Any = None, region: Any = None, weeks: Any = None) -> dict[str, Any]:
        fuel_key = _lookup_fuel(fuel)
        region_key = _lookup_region(region)
        weeks_value = _weeks_value(weeks)
        key, _source = self._require_key()
        sid = series_id(fuel_key, region_key)
        params: list[tuple[str, str]] = [
            ("api_key", key),
            ("frequency", "weekly"),
            ("data[0]", "value"),
            ("facets[series][]", sid),
            ("sort[0][column]", "period"),
            ("sort[0][direction]", "desc"),
            ("length", str(weeks_value)),
        ]
        payload = self._query(params, key)
        rows = self._rows(payload, key)

        points: list[dict[str, Any]] = []
        seen_periods: set[str] = set()
        description: str | None = None
        for row in rows:
            if isinstance(row, Mapping) and description is None:
                description = _clean(row.get("series-description"))
            point = _point(row, sid)
            if point is None:
                continue
            if point["series_id"] != sid:
                continue
            if point["period"] in seen_periods:
                continue
            seen_periods.add(point["period"])
            points.append(point)
        points.sort(key=lambda item: item["period"], reverse=True)
        points = points[:weeks_value]
        if not points:
            raise FuelError(
                f"EIA returned no data for {FUELS[fuel_key]['label']} in "
                f"{REGIONS[region_key]['label']} (series {sid}).",
                reason="no_data",
            )
        latest = points[0]
        return {
            "ok": True,
            "fuel": fuel_key,
            "fuel_label": FUELS[fuel_key]["label"],
            "region": region_key,
            "region_name": REGIONS[region_key]["label"],
            "padd": REGIONS[region_key]["padd"],
            "unit": UNIT,
            "frequency": "weekly",
            "series_id": sid,
            "series_description": description,
            "weeks": weeks_value,
            "count": len(points),
            "points": points,
            "latest": latest,
            "period": latest["period"],
            "value": latest["value"],
            "source": "EIA API v2",
            "dataset": "petroleum/pri/gnd",
            "docs_url": DOCS_URL,
            "retrieved_at": _now_iso(),
            "note": (
                "EIA weekly retail survey average — a regional average, not a station "
                "price. The latest period lags the current date and availability "
                "changes weekly."
            ),
        }

    # -- regions --------------------------------------------------------------

    def regions(self, fuel: Any = None) -> dict[str, Any]:
        fuel_key = _lookup_fuel(fuel)
        key, _source = self._require_key()
        ids = {series_id(fuel_key, region_key): region_key for region_key in REGIONS}
        params: list[tuple[str, str]] = [
            ("api_key", key),
            ("frequency", "weekly"),
            ("data[0]", "value"),
            ("sort[0][column]", "period"),
            ("sort[0][direction]", "desc"),
            ("length", str(REGIONS_BATCH_LENGTH)),
        ]
        for sid in ids:
            params.append(("facets[series][]", sid))
        payload = self._query(params, key)
        rows = self._rows(payload, key)

        latest_by_region: dict[str, dict[str, Any]] = {}
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            sid = _clean(row.get("series"))
            if sid not in ids:
                continue
            point = _point(row, sid)
            if point is None:
                continue
            region_key = ids[sid]
            current = latest_by_region.get(region_key)
            if current is None or point["period"] > current["period"]:
                latest_by_region[region_key] = point
        entries: list[dict[str, Any]] = []
        missing: list[str] = []
        for region_key, meta in REGIONS.items():
            point = latest_by_region.get(region_key)
            if point is None:
                missing.append(region_key)
                continue
            entries.append(
                {
                    "region": region_key,
                    "name": meta["label"],
                    "padd": meta["padd"],
                    "series_id": point["series_id"],
                    "period": point["period"],
                    "value": point["value"],
                }
            )
        if not entries:
            raise FuelError(
                f"EIA returned no data for {FUELS[fuel_key]['label']} across the "
                "verified regions.",
                reason="no_data",
            )
        periods = [entry["period"] for entry in entries]
        return {
            "ok": True,
            "fuel": fuel_key,
            "fuel_label": FUELS[fuel_key]["label"],
            "unit": UNIT,
            "frequency": "weekly",
            "count": len(entries),
            "regions": entries,
            "missing": missing,
            "latest_period": max(periods),
            "source": "EIA API v2",
            "dataset": "petroleum/pri/gnd",
            "docs_url": DOCS_URL,
            "retrieved_at": _now_iso(),
            "note": (
                "Latest available EIA weekly retail average per verified region — "
                "regional averages, not station prices; regions can lag by a week or "
                "more."
            ),
        }
