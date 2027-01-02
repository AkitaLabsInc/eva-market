"""Eurostat dissemination API and ECB Data Portal SDMX 2.1 store for eu-macro-desk.

Both sources were verified live on 2027-01-02:
- Eurostat: GET /eurostat/api/dissemination/statistics/1.0/data/{dataset}?format=JSON&lang=EN
  with filters (geo, coicop, sinceTimePeriod, lastTimePeriod, ...) returned JSON-stat 2.0.
- ECB: GET /service/data/{flowRef}/{key}?format=jsondata&startPeriod=&endPeriod= returned
  SDMX-JSON 2.1 (application/vnd.sdmx.data+json).

Production HTTP uses ``urllib_fetch`` only (fixed HTTPS bases, timeout, 4 MB body cap, no
redirects, no credentials). Tests inject a fake fetcher or monkeypatch ``urllib_fetch``.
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

USER_AGENT = "EvaEuMacroDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
EUROSTAT_BASE = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data"
ECB_BASE = "https://data-api.ecb.europa.eu/service"
DEFAULT_TIMEOUT = 20.0
MAX_BODY_BYTES = 4 * 1024 * 1024
DEFAULT_LATEST_PERIODS = 8
MAX_LATEST_PERIODS = 120
DEFAULT_OBSERVATIONS = 24
MAX_OBSERVATIONS = 100
DEFAULT_MAX_SERIES = 5
MAX_SERIES = 20
MAX_CATEGORY_LABELS = 40

ALLOWED_EUROSTAT_PARAMS = frozenset({
    "geo", "time", "sinceTimePeriod", "untilTimePeriod", "lastTimePeriod", "unit", "freq",
    "sex", "age", "coicop", "na_item", "s_adj", "indic_bt", "nace_r2", "currency",
    "bop_item", "geoLevel",
})
_PARAM_VALUE_RE = re.compile(r"^[A-Za-z0-9_+.*~-]{1,40}$")
_DATE_PART_RE = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$")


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
                raise StoreError("upstream response exceeded the size limit; narrow the filters or time range", reason="too_large")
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


def _clamp(value: Any, default: int, low: int, high: int) -> int:
    number = _int_or_none(value)
    return default if number is None else max(low, min(number, high))


def _clip(value: Any, limit: int = 300) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _validate_eurostat_filters(filters: Any) -> dict[str, str]:
    if filters is None:
        return {}
    if not isinstance(filters, Mapping):
        raise StoreError("filters must be a JSON object of Eurostat query parameters", reason="invalid_arguments")
    if len(filters) > 15:
        raise StoreError("too many Eurostat filters (max 15)", reason="invalid_arguments")
    out: dict[str, str] = {}
    for key, value in filters.items():
        name = str(key).strip()
        if name not in ALLOWED_EUROSTAT_PARAMS:
            raise StoreError(
                f"unsupported Eurostat filter {name!r}; allowed: {', '.join(sorted(ALLOWED_EUROSTAT_PARAMS))}",
                reason="invalid_arguments",
            )
        if value is None:
            continue
        text = str(value).strip()
        if not text:
            continue
        if len(text) > 200:
            raise StoreError(f"Eurostat filter {name!r} is too long (max 200 characters)", reason="invalid_arguments")
        if name == "lastTimePeriod":
            if not re.fullmatch(r"[0-9]{1,3}", text) or not 1 <= int(text) <= MAX_LATEST_PERIODS:
                raise StoreError(f"lastTimePeriod must be an integer 1-{MAX_LATEST_PERIODS}", reason="invalid_arguments")
        else:
            tokens = text.split(",")
            if len(tokens) > 40:
                raise StoreError(f"Eurostat filter {name!r} has too many values (max 40)", reason="invalid_arguments")
            if any(not _PARAM_VALUE_RE.fullmatch(token.strip()) for token in tokens):
                raise StoreError(
                    f"Eurostat filter {name!r} has an invalid value; use codes separated by commas",
                    reason="invalid_arguments",
                )
            text = ",".join(token.strip() for token in tokens)
        out[name] = text
    return out


def _parse_period(value: Any, field: str) -> tuple[int, int, int] | None:
    if value is None or not str(value).strip():
        return None
    text = str(value).strip()
    match = _DATE_PART_RE.fullmatch(text)
    if not match:
        raise StoreError(f"{field} must be YYYY, YYYY-MM or YYYY-MM-DD", reason="invalid_arguments")
    year = int(match.group(1))
    month = int(match.group(2) or 0)
    day = int(match.group(3) or 0)
    if not 1900 <= year <= 2100 or month > 12:
        raise StoreError(f"{field} is not a valid period: {text}", reason="invalid_arguments")
    if day:
        if month == 0 or day > 31:
            raise StoreError(f"{field} is not a valid date: {text}", reason="invalid_arguments")
        try:
            datetime(year, month, day)
        except ValueError:
            raise StoreError(f"{field} is not a valid calendar date: {text}", reason="invalid_arguments") from None
    return year, month, day


def _decode_jsonstat(data: Mapping[str, Any], limit: int) -> dict[str, Any]:
    ids = [str(item) for item in (data.get("id") or [])]
    try:
        sizes = [max(0, int(item)) for item in (data.get("size") or [])]
    except (TypeError, ValueError):
        sizes = []
    if len(sizes) < len(ids):
        sizes = sizes + [0] * (len(ids) - len(sizes))
    sizes = sizes[: len(ids)]
    dimension = data.get("dimension") if isinstance(data.get("dimension"), dict) else {}

    ordered: list[list[str | None]] = []
    label_maps: list[dict[str, str]] = []
    dimensions_meta: list[dict[str, Any]] = []
    for dim_id in ids:
        dim = dimension.get(dim_id) if isinstance(dimension.get(dim_id), dict) else {}
        cat = dim.get("category") if isinstance(dim.get("category"), dict) else {}
        index = cat.get("index")
        labels = cat.get("label") if isinstance(cat.get("label"), dict) else {}
        codes: list[str] = []
        if isinstance(index, dict):
            pairs = []
            for code, pos in index.items():
                number = _int_or_none(pos)
                if number is not None:
                    pairs.append((number, str(code)))
            pairs.sort()
            by_pos = {pos: code for pos, code in pairs}
            ordered.append([by_pos.get(i) for i in range(len(by_pos))])
            codes = [code for _pos, code in pairs]
        elif isinstance(index, list):
            ordered.append([str(code) for code in index])
            codes = [str(code) for code in index]
        else:
            ordered.append([])
        label_map = {str(code): str(label) for code, label in labels.items()}
        label_maps.append(label_map)
        dimensions_meta.append({
            "id": dim_id,
            "label": str(dim.get("label") or dim_id),
            "category_count": len(codes),
            "categories": [
                {"code": code, "label": label_map.get(code, code)} for code in codes[:MAX_CATEGORY_LABELS]
            ],
            "categories_truncated": len(codes) > MAX_CATEGORY_LABELS,
        })

    strides: list[int] = []
    acc = 1
    for size in reversed(sizes):
        strides.append(acc)
        acc *= size if size > 0 else 1
    strides.reverse()

    values = data.get("value") if isinstance(data.get("value"), Mapping) else {}
    statuses = data.get("status") if isinstance(data.get("status"), Mapping) else {}
    time_index = ids.index("time") if "time" in ids else (len(ids) - 1 if ids else -1)

    rows: list[dict[str, Any]] = []
    for raw_key, raw_value in values.items():
        flat = _int_or_none(raw_key)
        if flat is None:
            continue
        codes_row: list[str] = []
        for dim_i, size in enumerate(sizes):
            if size <= 0:
                codes_row.append("")
                continue
            position = (flat // strides[dim_i]) % size if strides[dim_i] else 0
            options = ordered[dim_i]
            codes_row.append(options[position] if position < len(options) and options[position] is not None
                             else str(position))
        labels_row = {
            ids[i]: label_maps[i].get(codes_row[i], codes_row[i]) for i in range(len(ids))
        }
        period = codes_row[time_index] if 0 <= time_index < len(codes_row) else None
        observation: dict[str, Any] = {
            "period": period,
            "value": raw_value,
            "codes": {ids[i]: codes_row[i] for i in range(len(ids))},
            "labels": labels_row,
        }
        status = statuses.get(raw_key)
        if status is not None:
            observation["status"] = str(status)
        sort_period = codes_row[time_index] if 0 <= time_index < len(codes_row) else ""
        rows.append({"_sort": (sort_period, flat), "obs": observation})

    rows.sort(key=lambda row: row["_sort"])
    total = len(rows)
    selected = rows[-limit:] if limit < total else rows
    observations = [row["obs"] for row in selected]
    return {
        "dimensions": dimensions_meta,
        "observations": observations,
        "total": total,
        "truncated": total > len(observations),
    }


class EuMacroStore:
    """Eurostat JSON-stat and ECB SDMX-JSON client."""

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
        self._default_latest_periods = _clamp(self._setting("default_latest_periods", DEFAULT_LATEST_PERIODS),
                                              DEFAULT_LATEST_PERIODS, 1, MAX_LATEST_PERIODS)
        self._default_observations = _clamp(self._setting("default_observations", DEFAULT_OBSERVATIONS),
                                            DEFAULT_OBSERVATIONS, 1, MAX_OBSERVATIONS)
        self._default_max_series = _clamp(self._setting("default_max_series", DEFAULT_MAX_SERIES),
                                          DEFAULT_MAX_SERIES, 1, MAX_SERIES)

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

    def _get_json(self, url: str) -> Any:
        status, _headers, raw = self._request(url)
        if status >= 300:
            reason = {
                400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
                422: "bad_request", 429: "rate_limit",
            }.get(status, "upstream")
            raise StoreError(f"upstream returned HTTP {status}", reason=reason, status=status)
        if len(raw) > MAX_BODY_BYTES:
            raise StoreError("upstream response exceeded the size limit; narrow the filters or time range", reason="too_large")
        try:
            return json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            raise StoreError("upstream returned invalid JSON", reason="bad_response") from None

    def _now_iso(self) -> str:
        return datetime.fromtimestamp(float(self._clock()), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    # ── status ─────────────────────────────────────────────────────────────────

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "eu-macro-desk",
            "version": "0.1.0",
            "sources": {
                "eurostat": {
                    "base_url": EUROSTAT_BASE,
                    "verified": True,
                    "note": (
                        "Verified live 2027-01-02: JSON-stat 2.0 responses with format=JSON&lang=EN; "
                        "geo, coicop, sinceTimePeriod and lastTimePeriod filters returned HTTP 200."
                    ),
                },
                "ecb": {
                    "base_url": ECB_BASE,
                    "verified": True,
                    "note": (
                        "Verified live 2027-01-02: /service/data/EXR/D.USD.EUR.SP00.A?format=jsondata "
                        "returned SDMX-JSON 2.1; startPeriod, endPeriod and lastNObservations worked."
                    ),
                },
            },
            "tools": ["macro_status", "eurostat_dataset", "ecb_series"],
            "allowed_eurostat_params": sorted(ALLOWED_EUROSTAT_PARAMS),
            "settings": {
                "timeout_seconds": self._timeout,
                "default_latest_periods": self._default_latest_periods,
                "default_observations": self._default_observations,
                "default_max_series": self._default_max_series,
            },
            "limits": {
                "max_observations": MAX_OBSERVATIONS,
                "max_series": MAX_SERIES,
                "max_body_bytes": MAX_BODY_BYTES,
            },
            "notes": [
                "Eurostat requests default to lastTimePeriod (default_latest_periods) when no time filter is given.",
                "Responses are summarized: latest observations only, with category lists capped for large dimensions.",
            ],
        }

    # ── Eurostat ───────────────────────────────────────────────────────────────

    def eurostat_dataset(self, dataset: Any, filters: Any = None, limit: Any = None) -> dict[str, Any]:
        code = str(dataset or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9_]{1,60}", code):
            raise StoreError("dataset must be a Eurostat dataset code (lowercase letters, digits, underscores)", reason="invalid_arguments")
        clean = _validate_eurostat_filters(filters)
        if not any(key in clean for key in ("time", "sinceTimePeriod", "untilTimePeriod", "lastTimePeriod")):
            clean["lastTimePeriod"] = str(self._default_latest_periods)
        lim = self._default_observations if limit is None else _clamp(limit, self._default_observations, 1, MAX_OBSERVATIONS)
        params = {**clean, "format": "JSON", "lang": "EN"}
        url = f"{EUROSTAT_BASE}/{code}?" + urllib.parse.urlencode(params)
        data = self._get_json(url)
        if not isinstance(data, dict) or "id" not in data or "dimension" not in data:
            if isinstance(data, dict) and (data.get("error") or data.get("message")):
                raise StoreError(f"Eurostat error: {_clip(data.get('error') or data.get('message'), 200)}", reason="bad_request")
            raise StoreError("Eurostat returned an unexpected response", reason="bad_response")
        decoded = _decode_jsonstat(data, lim)
        notes = [
            "JSON-stat 2.0 decoded to {period, value, codes, labels}; latest observations kept when truncated.",
            "Category lists are capped at 40 labels per dimension; category_count gives the full size.",
        ]
        if decoded["total"] == 0:
            notes.append("Eurostat returned no values for these filters; a filter code may not belong to this dataset.")
        return {
            "dataset": code,
            "label": data.get("label"),
            "source": data.get("source") or "ESTAT",
            "updated": data.get("updated"),
            "filters": clean,
            "dimensions": decoded["dimensions"],
            "total": decoded["total"],
            "count": len(decoded["observations"]),
            "truncated": decoded["truncated"],
            "observations": decoded["observations"],
            "source_url": f"https://ec.europa.eu/eurostat/databrowser/view/{code}/default/table?lang=en",
            "fetched_at": self._now_iso(),
            "notes": notes,
        }

    # ── ECB Data Portal (SDMX 2.1) ─────────────────────────────────────────────

    def ecb_series(
        self,
        flow_ref: Any,
        key: Any,
        start: Any = None,
        end: Any = None,
        limit: Any = None,
        max_series: Any = None,
    ) -> dict[str, Any]:
        flow = str(flow_ref or "").strip().upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9_]{1,19}", flow):
            raise StoreError("flow_ref must be an ECB flow reference such as 'EXR'", reason="invalid_arguments")
        series_key = str(key or "").strip().upper()
        if not series_key or len(series_key) > 120 or not re.fullmatch(r"[A-Z0-9._+-]{1,120}", series_key):
            raise StoreError("key must be an ECB dimension key such as 'D.USD.EUR.SP00.A'", reason="invalid_arguments")
        if series_key.strip(".") == "":
            raise StoreError("key must contain at least one dimension value", reason="invalid_arguments")
        start_parts = _parse_period(start, "start")
        end_parts = _parse_period(end, "end")
        if start_parts and end_parts and start_parts > end_parts:
            raise StoreError("start must not be after end", reason="invalid_arguments")
        lim = self._default_observations if limit is None else _clamp(limit, self._default_observations, 1, MAX_OBSERVATIONS)
        maxs = self._default_max_series if max_series is None else _clamp(max_series, self._default_max_series, 1, MAX_SERIES)

        params: dict[str, str] = {"format": "jsondata"}
        if start_parts:
            params["startPeriod"] = str(start).strip()
        if end_parts:
            params["endPeriod"] = str(end).strip()
        encoded_key = urllib.parse.quote(series_key, safe=".-_+")
        url = f"{ECB_BASE}/data/{flow}/{encoded_key}?" + urllib.parse.urlencode(params)
        data = self._get_json(url)
        if not isinstance(data, dict):
            raise StoreError("ECB returned an unexpected response", reason="bad_response")
        datasets = data.get("dataSets") if isinstance(data.get("dataSets"), list) else []
        structure = data.get("structure") if isinstance(data.get("structure"), dict) else {}
        dims = structure.get("dimensions") if isinstance(structure.get("dimensions"), dict) else {}
        series_dims = dims.get("series") if isinstance(dims.get("series"), list) else []
        obs_dims = dims.get("observation") if isinstance(dims.get("observation"), list) else []

        series_values: list[list[dict[str, Any]]] = []
        for dim in series_dims:
            if not isinstance(dim, dict):
                series_values.append([])
                continue
            values = dim.get("values") if isinstance(dim.get("values"), list) else []
            series_values.append([v if isinstance(v, dict) else {} for v in values])
        series_dim_ids = [
            str(dim.get("id")) if isinstance(dim, dict) and dim.get("id") else f"dim{i}"
            for i, dim in enumerate(series_dims)
        ]
        obs_dim_ids = [
            str(dim.get("id")) if isinstance(dim, dict) and dim.get("id") else f"obs{i}"
            for i, dim in enumerate(obs_dims)
        ]
        time_index = obs_dim_ids.index("TIME_PERIOD") if "TIME_PERIOD" in obs_dim_ids else (0 if obs_dim_ids else -1)
        time_values: list[str] = []
        if 0 <= time_index < len(obs_dims):
            tdim = obs_dims[time_index]
            raw_times = tdim.get("values") if isinstance(tdim, dict) and isinstance(tdim.get("values"), list) else []
            time_values = [str(v.get("id")) if isinstance(v, dict) else str(v) for v in raw_times]

        series_block: dict[str, Any] = {}
        if datasets and isinstance(datasets[0], dict) and isinstance(datasets[0].get("series"), dict):
            series_block = datasets[0]["series"]
        total_series = len(series_block)
        observations: list[dict[str, Any]] = []
        series_truncated_any = False
        for raw_key, series_obj in list(series_block.items())[:maxs]:
            if not isinstance(series_obj, dict):
                continue
            parts = str(raw_key).split(":")
            series_desc: dict[str, str] = {}
            for i, dim_id in enumerate(series_dim_ids):
                try:
                    idx = int(parts[i])
                except (IndexError, ValueError):
                    continue
                values = series_values[i] if i < len(series_values) else []
                if 0 <= idx < len(values):
                    series_desc[dim_id] = str(values[idx].get("id", ""))
            raw_obs = series_obj.get("observations") if isinstance(series_obj.get("observations"), dict) else {}
            indexed: list[tuple[int, str, Any]] = []
            for obs_key, cell in raw_obs.items():
                order = _int_or_none(obs_key)
                if order is None:
                    continue
                value = cell[0] if isinstance(cell, list) and cell else (cell if not isinstance(cell, list) else None)
                period = time_values[order] if 0 <= order < len(time_values) else str(obs_key)
                indexed.append((order, period, value))
            indexed.sort(key=lambda item: item[0])
            points = [{"period": period, "value": value} for _order, period, value in indexed if value is not None]
            series_truncated = len(points) > lim
            if series_truncated:
                points = points[-lim:]
                series_truncated_any = True
            observations.append({
                "series": series_desc,
                "points": points,
                "count": len(points),
                "truncated": series_truncated,
            })

        notes = [
            "SDMX-JSON 2.1 decoded: series dimension values are in `series`, observations in `points`.",
            "Latest `limit` non-null observations per series are kept; at most `max_series` series are returned.",
        ]
        if total_series == 0:
            notes.append("ECB returned no series for this flow/key/period combination; check the key dimensions or date range.")
        header = data.get("header") if isinstance(data.get("header"), dict) else {}
        return {
            "flow_ref": flow,
            "key": series_key,
            "title": structure.get("name"),
            "prepared": header.get("prepared"),
            "start_period": str(start).strip() if start_parts else None,
            "end_period": str(end).strip() if end_parts else None,
            "series_total": total_series,
            "series_returned": len(observations),
            "limit": lim,
            "max_series": maxs,
            "observations": observations,
            "truncated": total_series > maxs or series_truncated_any,
            "source": "ECB Data Portal",
            "source_url": "https://data-api.ecb.europa.eu/",
            "fetched_at": self._now_iso(),
            "notes": notes,
        }
