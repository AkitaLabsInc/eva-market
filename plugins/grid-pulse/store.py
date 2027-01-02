"""Electricity grid data for the grid-pulse plugin.

Sources:

- Electricity Maps API v5 (https://api.electricitymaps.com/v5) — verified January 2027:
  carbon intensity, electricity mix and day-ahead price. Auth uses the ``auth-token``
  header. The v3/v4 APIs documented in older examples are deprecated by Electricity
  Maps (https://app.electricitymaps.com/llms.txt).
- US EIA API v2 (https://api.eia.gov/v2) — hourly balancing-authority series from
  ``electricity/rto/region-data/data/`` (demand, forecast, net generation, interchange).
  Auth uses the ``api_key`` query parameter.
- IESO public data is intentionally not implemented: no clean keyless JSON API was
  verified, and scraping is avoided.

The store accepts an injected ``fetcher(url, headers)`` returning decoded JSON so tests
never touch the network. Production uses stdlib ``urllib`` with a timeout and a
descriptive User-Agent. API keys are read from plugin settings and never echoed.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

USER_AGENT = "EvaGridPulse/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 4 * 1024 * 1024

ELECTRICITYMAPS_BASE = "https://api.electricitymaps.com/v5"
EIA_BASE = "https://api.eia.gov/v2"
EIA_REGION_ROUTE = "electricity/rto/region-data/data/"
EIA_REGION_METRICS = {
    "demand": "D",
    "forecast": "DF",
    "net_generation": "NG",
    "total_interchange": "TI",
}
DEFAULT_EIA_REGION = "US48"
DEFAULT_EIA_METRIC = "demand"

ZONE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
REGION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,15}$")

DEFAULTS: dict[str, Any] = {
    "electricitymaps_auth_token": "",
    "eia_api_key": "",
    "request_timeout_seconds": 15,
    "max_results": 24,
}

Fetcher = Callable[[str, dict[str, str]], Any]


class GridError(RuntimeError):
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


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _normalize_unit(raw: Any) -> str:
    text = _clean(raw) or "megawatthours"
    key = text.replace("₂", "2").lower()
    mapping = {
        "megawatthours": "MWh",
        "megawatts": "MW",
        "gco2eq/kwh": "gCO2eq/kWh",
        "gc02eq/kwh": "gCO2eq/kWh",
        "eur/mwh": "EUR/MWh",
    }
    return mapping.get(key, text)


def _first_data(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    if isinstance(data, list):
        if data and isinstance(data[0], dict):
            return data[0]
        return {}
    return data if isinstance(data, dict) else {}


class GridStore:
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

    def _setting(self, key: str) -> Any:
        return self._settings.get(key, DEFAULTS[key])

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw = _num(self._setting(key))
        value = int(raw) if raw is not None and float(raw).is_integer() else default
        return max(low, min(high, value))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 15, 1, 120))

    def _max_results(self) -> int:
        return self._int_setting("max_results", 24, 1, 168)

    def _token(self) -> str:
        return str(self._setting("electricitymaps_auth_token") or "").strip()

    def _eia_key(self) -> str:
        return str(self._setting("eia_api_key") or "").strip()

    # -- HTTP -----------------------------------------------------------------

    def _fetch_json(
        self,
        source: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> Any:
        merged = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items()})
        if self._fetcher is not None:
            try:
                return self._fetcher(url, merged)
            except GridError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise GridError(
                    f"{source}: request failed ({type(exc).__name__})", reason="network"
                ) from exc
        request = urllib.request.Request(url, headers=merged, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise GridError(f"{source}: response too large", reason="too_large")
                return json.loads(body.decode("utf-8", "replace"))
        except GridError:
            raise
        except urllib.error.HTTPError as exc:
            # Never include the request URL: the EIA key is a query parameter.
            raise GridError(f"{source}: HTTP {int(exc.code)}", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise GridError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise GridError(
                f"{source}: response was not valid JSON", reason="bad_upstream_response"
            ) from exc

    # -- Electricity Maps -----------------------------------------------------

    def _zone(self, zone: str) -> str:
        value = str(zone or "").strip()
        if not ZONE_RE.match(value):
            raise GridError(
                "zone must be an Electricity Maps zone key such as DE or US-CAL-CISO",
                reason="invalid_arguments",
            )
        return value

    def _electricitymaps(self, source: str, path: str, zone: str) -> dict[str, Any]:
        token = self._token()
        if not token:
            raise GridError(
                "Electricity Maps auth token not configured (set "
                "electricitymaps_auth_token in plugin settings).",
                reason="missing_key",
            )
        query = urllib.parse.urlencode([("zone", zone)])
        url = f"{ELECTRICITYMAPS_BASE}/{path}?{query}"
        payload = self._fetch_json(source, url, headers={"auth-token": token})
        if not isinstance(payload, dict):
            raise GridError(
                f"{source}: unexpected response format", reason="bad_upstream_response"
            )
        return payload

    def intensity(self, zone: str) -> dict[str, Any]:
        zone_key = self._zone(zone)
        payload = self._electricitymaps(
            "electricitymaps", "carbon-intensity/actuals/latest", zone_key
        )
        data = _first_data(payload)
        value = _num(data.get("value"))
        if value is None:
            value = _num(payload.get("carbonIntensity"))
        if value is None:
            raise GridError(
                f"electricitymaps: no carbon intensity returned for zone {zone_key}",
                reason="no_data",
            )
        unit = _normalize_unit(payload.get("unit")) if payload.get("unit") else "gCO2eq/kWh"
        return {
            "ok": True,
            "source": "electricitymaps",
            "api_version": "v5",
            "zone": _clean(payload.get("zone")) or zone_key,
            "carbon_intensity": value,
            "unit": unit,
            "datetime": _clean(data.get("datetime")),
            "updated_at": _clean(data.get("updatedAt")),
            "is_estimated": data.get("isEstimated"),
            "estimation_method": _clean(data.get("estimationMethod")),
            "emission_factor_type": _clean(payload.get("emissionFactorType")),
            "flow_traced": payload.get("flowTraced"),
            "temporal_granularity": _clean(payload.get("temporalGranularity")),
            "fetched_at": iso_utc(self._clock()),
        }

    def mix(self, zone: str) -> dict[str, Any]:
        zone_key = self._zone(zone)
        payload = self._electricitymaps(
            "electricitymaps", "electricity-mix/actuals/latest", zone_key
        )
        data = _first_data(payload)
        raw_mix = data.get("mix") if isinstance(data.get("mix"), dict) else {}
        mix: dict[str, Any] = {}
        for name, raw_value in raw_mix.items():
            if not isinstance(raw_value, dict):
                numeric = _num(raw_value)
                if numeric is not None:
                    mix[str(name)] = numeric
                continue
            if "charge" in raw_value or "discharge" in raw_value:
                mix[str(name)] = {
                    "charge": _num(raw_value.get("charge")),
                    "discharge": _num(raw_value.get("discharge")),
                }
            elif "value" in raw_value:
                mix[str(name)] = _num(raw_value.get("value"))
        if not mix:
            raise GridError(
                f"electricitymaps: no electricity mix returned for zone {zone_key}",
                reason="no_data",
            )
        raw_flows: dict[str, Any] = {}
        if isinstance(data.get("flows"), dict):
            raw_flows = data["flows"]
        elif isinstance(raw_mix.get("flows"), dict):
            raw_flows = raw_mix["flows"]
        flows = {
            "imports": _num(raw_flows.get("imports")),
            "exports": _num(raw_flows.get("exports")),
        }
        return {
            "ok": True,
            "source": "electricitymaps",
            "api_version": "v5",
            "zone": _clean(payload.get("zone")) or zone_key,
            "unit": _normalize_unit(payload.get("unit")) if payload.get("unit") else "MW",
            "datetime": _clean(data.get("datetime")),
            "updated_at": _clean(data.get("updatedAt")),
            "breakdown_type": _clean(payload.get("breakdownType")) or "normal",
            "temporal_granularity": _clean(payload.get("temporalGranularity")),
            "mix": mix,
            "flows": flows,
            "is_estimated": data.get("isEstimated"),
            "fetched_at": iso_utc(self._clock()),
        }

    def price(self, zone: str) -> dict[str, Any]:
        zone_key = self._zone(zone)
        payload = self._electricitymaps(
            "electricitymaps", "day-ahead-price/actuals/latest", zone_key
        )
        data = _first_data(payload)
        value = _num(data.get("value"))
        if value is None:
            value = _num(payload.get("price"))
        if value is None:
            value = _num(payload.get("value"))
        if value is None:
            raise GridError(
                f"electricitymaps: no day-ahead price returned for zone {zone_key} "
                "(day-ahead price zones are mainly in Europe; US prices are node-based)",
                reason="no_data",
            )
        unit = _normalize_unit(payload.get("unit")) if payload.get("unit") else "EUR/MWh"
        currency = _clean(payload.get("currency"))
        if not currency:
            prefix = unit.split("/")[0].strip().upper()
            currency = prefix if prefix.isalpha() and len(prefix) == 3 else None
        return {
            "ok": True,
            "source": "electricitymaps",
            "api_version": "v5",
            "zone": _clean(payload.get("zone")) or zone_key,
            "price": value,
            "unit": unit,
            "currency": currency,
            "datetime": _clean(data.get("datetime")),
            "updated_at": _clean(data.get("updatedAt")),
            "is_estimated": data.get("isEstimated"),
            "fetched_at": iso_utc(self._clock()),
        }

    # -- EIA API v2 -----------------------------------------------------------

    def us_region(
        self,
        *,
        region_code: str = DEFAULT_EIA_REGION,
        metric: str = DEFAULT_EIA_METRIC,
        limit: int | None = None,
    ) -> dict[str, Any]:
        key = self._eia_key()
        if not key:
            raise GridError(
                "EIA API key not configured (set eia_api_key in plugin settings; a free "
                "key is available at https://www.eia.gov/opendata/register.php).",
                reason="missing_key",
            )
        region = str(region_code or DEFAULT_EIA_REGION).strip().upper()
        if not REGION_RE.match(region):
            raise GridError(
                "region_code must be an EIA balancing-authority id such as US48, CISO, "
                "PJM or ERCO",
                reason="invalid_arguments",
            )
        metric_name = str(metric or DEFAULT_EIA_METRIC).strip().lower()
        metric_code = EIA_REGION_METRICS.get(metric_name)
        if metric_code is None:
            raise GridError(
                "metric must be one of: " + ", ".join(EIA_REGION_METRICS),
                reason="invalid_arguments",
            )
        count = limit if limit is not None else self._max_results()
        count = max(1, min(int(count), 168))
        params = [
            ("api_key", key),
            ("frequency", "hourly"),
            ("data[0]", "value"),
            ("facets[respondent][]", region),
            ("facets[type][]", metric_code),
            ("sort[0][column]", "period"),
            ("sort[0][direction]", "desc"),
            ("length", str(count)),
        ]
        url = f"{EIA_BASE}/{EIA_REGION_ROUTE}?{urllib.parse.urlencode(params, safe='[]')}"
        payload = self._fetch_json("eia", url)
        response = payload.get("response") if isinstance(payload, dict) else None
        rows = response.get("data") if isinstance(response, dict) else None
        if not isinstance(rows, list):
            raise GridError(
                "eia: unexpected response format", reason="bad_upstream_response"
            )
        observations: list[dict[str, Any]] = []
        unit = "MWh"
        for row in rows[:count]:
            if not isinstance(row, dict):
                continue
            raw_value = _num(row.get("value"))
            if raw_value is None:
                continue
            row_unit = _normalize_unit(row.get("value-units"))
            unit = row_unit
            observations.append(
                {
                    "period": _clean(row.get("period")),
                    "value": raw_value,
                    "unit": row_unit,
                    "respondent": _clean(row.get("respondent")) or region,
                    "respondent_name": _clean(row.get("respondent-name")),
                    "type": _clean(row.get("type")) or metric_code,
                    "type_name": _clean(row.get("type-name")),
                }
            )
        if not observations:
            raise GridError(
                f"eia: no {metric_name} rows returned for region {region}",
                reason="no_data",
            )
        return {
            "ok": True,
            "source": "eia",
            "route": "electricity/rto/region-data",
            "region": region,
            "metric": metric_name,
            "metric_code": metric_code,
            "unit": unit,
            "total": response.get("total") if isinstance(response, dict) else None,
            "count": len(observations),
            "observations": observations,
            "fetched_at": iso_utc(self._clock()),
            "note": (
                "EIA API v2 electricity/rto/region-data (Form EIA-930, hourly UTC). "
                "Hourly values are in megawatthours (MWh) as published. Region codes "
                "include US48, CISO, PJM, ERCO, MISO, ISNE, NYIS and others."
            ),
        }

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "grid-pulse",
            "version": "0.1.0",
            "providers": {
                "electricitymaps": {
                    "configured": bool(self._token()),
                    "requires_key": True,
                    "setting": "electricitymaps_auth_token",
                    "base_url": ELECTRICITYMAPS_BASE,
                    "api_version": "v5",
                    "endpoints": {
                        "intensity": f"{ELECTRICITYMAPS_BASE}/carbon-intensity/actuals/latest",
                        "mix": f"{ELECTRICITYMAPS_BASE}/electricity-mix/actuals/latest",
                        "price": f"{ELECTRICITYMAPS_BASE}/day-ahead-price/actuals/latest",
                    },
                    "note": (
                        "API v5 verified as current; Electricity Maps marks v3/v4 deprecated."
                    ),
                },
                "eia": {
                    "configured": bool(self._eia_key()),
                    "requires_key": True,
                    "setting": "eia_api_key",
                    "base_url": EIA_BASE,
                    "route": "electricity/rto/region-data",
                    "note": (
                        "Verified route electricity/rto/region-data/data/ with respondent "
                        "and type facets; default region US48, metric demand."
                    ),
                },
                "ieso": {
                    "configured": False,
                    "implemented": False,
                    "note": (
                        "IESO public data is not implemented: no clean keyless JSON API "
                        "was verified and scraping is avoided."
                    ),
                },
            },
            "settings": {
                "request_timeout_seconds": self._int_setting(
                    "request_timeout_seconds", 15, 1, 120
                ),
                "max_results": self._max_results(),
            },
            "notes": [
                "Electricity Maps token and EIA key are read from plugin settings and "
                "never included in results or error messages.",
                "No files, cache, telemetry or background polling; each call fetches live.",
                "Grid data is informational; check the system operator for operational decisions.",
            ],
        }
