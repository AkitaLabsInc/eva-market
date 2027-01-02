"""Statistics Canada WDS and Bank of Canada Valet store for statcan-desk.

Production HTTP uses ``urllib_fetch`` (fixed HTTPS bases, timeout, 8 MB body cap, no
redirects, no credentials). Tests inject a fake fetcher or monkeypatch ``urllib_fetch``.

Verified 2027-01-02:
- Bank of Canada Valet: ``/valet/observations/{series}/json`` and ``/valet/lists/series/json``
  returned HTTP 200. The format is a path segment (``/json``), not a ``.json`` suffix.
- Statistics Canada WDS: endpoint paths and POST bodies follow the official WDS User
  Guide (v1.6); live requests from this host returned HTTP 403 (security check page).
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Callable, Mapping

USER_AGENT = "EvaStatcanDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
WDS_BASE = "https://www150.statcan.gc.ca/t1/wds/rest"
VALET_BASE = "https://www.bankofcanada.ca/valet"
DEFAULT_TIMEOUT = 20.0
MAX_BODY_BYTES = 8 * 1024 * 1024
DEFAULT_LATEST_N = 5
MAX_LATEST_N = 25
MAX_VECTOR_IDS = 20
DEFAULT_BOC_LIMIT = 60
MAX_BOC_LIMIT = 500
DEFAULT_LIST_LIMIT = 25
MAX_LIST_LIMIT = 200
MAX_SERIES = 10

FREQUENCIES = {
    1: "Daily", 2: "Weekly", 4: "Biweekly", 6: "Monthly", 7: "Bimonthly", 9: "Quarterly",
    11: "Semi-annual", 12: "Annual", 13: "Every 2 years", 14: "Every 3 years",
    15: "Every 4 years", 16: "Every 5 years", 17: "Every 10 years",
}
SCALAR_FACTORS = {
    0: ("units", 1), 1: ("tens", 10), 2: ("hundreds", 100), 3: ("thousands", 1_000),
    4: ("tens of thousands", 10_000), 5: ("hundreds of thousands", 100_000),
    6: ("millions", 1_000_000), 7: ("tens of millions", 10_000_000),
    8: ("hundreds of millions", 100_000_000), 9: ("billions", 1_000_000_000),
}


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


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _clip(value: Any, limit: int = 400) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _clamp(value: Any, default: int, low: int, high: int) -> int:
    number = _int_or_none(value)
    if number is None:
        return default
    return max(low, min(number, high))


def _scaled_value(value: Any, decimals: Any, multiplier: int | None) -> str | None:
    if value is None or multiplier is None:
        return None
    text = str(value).strip()
    if not text or text in {"..", "...", "x", "F", "E", "p", "r", "s", "t"}:
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    scaled = number * Decimal(multiplier)
    places = _int_or_none(decimals)
    if places is not None and 0 <= places <= 10:
        scaled = scaled.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    out = format(scaled, "f")
    if "." in out:
        out = out.rstrip("0").rstrip(".")
    return out


def _parse_vector_ids(vector_ids: Any) -> list[int]:
    if isinstance(vector_ids, (list, tuple)):
        parts = [str(v) for v in vector_ids]
    else:
        parts = re.split(r"[,\s]+", str(vector_ids or "").strip())
    out: list[int] = []
    for part in parts:
        text = part.strip()
        if not text:
            continue
        if not re.fullmatch(r"[0-9]{1,10}", text) or int(text) <= 0:
            raise StoreError(f"invalid vector id: {text!r} (use positive integers separated by commas)", reason="invalid_arguments")
        number = int(text)
        if number not in out:
            out.append(number)
    if not out:
        raise StoreError("vector_ids must contain at least one numeric vector id", reason="invalid_arguments")
    if len(out) > MAX_VECTOR_IDS:
        raise StoreError(f"too many vector ids (max {MAX_VECTOR_IDS} per request)", reason="invalid_arguments")
    return out


def _parse_series(series: Any) -> list[str]:
    if isinstance(series, (list, tuple)):
        parts = [str(s) for s in series]
    else:
        parts = str(series or "").split(",")
    out: list[str] = []
    for part in parts:
        text = part.strip().upper()
        if not text:
            continue
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,59}", text):
            raise StoreError(f"invalid Bank of Canada Valet series name: {text!r}", reason="invalid_arguments")
        if text not in out:
            out.append(text)
    if not out:
        raise StoreError("series must contain at least one Valet series name", reason="invalid_arguments")
    if len(out) > MAX_SERIES:
        raise StoreError(f"too many series (max {MAX_SERIES} per request)", reason="invalid_arguments")
    return out


def _parse_date(value: Any, field: str) -> date | None:
    if value is None or not str(value).strip():
        return None
    text = str(value).strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise StoreError(f"{field} must be an ISO date YYYY-MM-DD", reason="invalid_arguments")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise StoreError(f"{field} is not a valid calendar date: {text}", reason="invalid_arguments") from None


class StatcanStore:
    """Statistics Canada WDS and Bank of Canada Valet client."""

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
        self._default_latest_n = _clamp(self._setting("default_latest_n", DEFAULT_LATEST_N),
                                       DEFAULT_LATEST_N, 1, MAX_LATEST_N)
        self._default_boc_limit = _clamp(self._setting("default_boc_limit", DEFAULT_BOC_LIMIT),
                                         DEFAULT_BOC_LIMIT, 1, MAX_BOC_LIMIT)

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

    def _request(
        self,
        url: str,
        *,
        method: str = "GET",
        body: bytes | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        fetch = self._fetcher or urllib_fetch
        try:
            result = fetch(url, method=method, headers=headers, body=body, timeout=self._timeout)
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

    def _get_json(
        self,
        url: str,
        *,
        method: str = "GET",
        body: bytes | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        status, _headers, raw = self._request(url, method=method, body=body, headers=headers)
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

    def _post_json(self, url: str, payload: Any) -> Any:
        body = json.dumps(payload).encode("utf-8")
        return self._get_json(
            url, method="POST", body=body,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )

    def _now_iso(self) -> str:
        return datetime.fromtimestamp(float(self._clock()), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    # ── Statistics Canada WDS ──────────────────────────────────────────────────

    @staticmethod
    def _normalize_point(raw: Mapping[str, Any]) -> dict[str, Any]:
        code = _int_or_none(raw.get("scalarFactorCode"))
        factor = SCALAR_FACTORS.get(code) if code is not None else None
        point: dict[str, Any] = {
            "date": raw.get("refPer"),
            "raw_period": raw.get("refPerRaw"),
            "value": raw.get("value"),
            "decimals": raw.get("decimals"),
            "scalar_factor_code": code,
            "scalar_factor": factor[0] if factor else None,
            "status_code": raw.get("statusCode"),
            "symbol_code": raw.get("symbolCode"),
            "release_time": raw.get("releaseTime"),
            "frequency_code": raw.get("frequencyCode"),
        }
        scaled = _scaled_value(raw.get("value"), raw.get("decimals"), factor[1] if factor else None)
        if scaled is not None:
            point["value_scaled"] = scaled
        return point

    def cube(self, product_id: Any) -> dict[str, Any]:
        raw_id = str(product_id).strip()
        if not re.fullmatch(r"[0-9]{1,8}", raw_id) or int(raw_id) <= 0:
            raise StoreError("product_id must be a positive Statistics Canada product id (e.g. 14100287)", reason="invalid_arguments")
        pid = int(raw_id)
        data = self._post_json(f"{WDS_BASE}/getCubeMetadata", [{"productId": pid}])
        if not isinstance(data, list) or not data:
            raise StoreError("Statistics Canada returned no cube metadata", reason="not_found")
        entry = data[0]
        if not isinstance(entry, dict) or str(entry.get("status", "")).upper() != "SUCCESS" or not isinstance(entry.get("object"), dict):
            raise StoreError(f"Statistics Canada has no cube metadata for product {pid}", reason="not_found")
        obj = entry["object"]
        freq_code = _int_or_none(obj.get("frequencyCode"))
        dimensions = []
        for dim in (obj.get("dimension") or [])[:12]:
            if not isinstance(dim, dict):
                continue
            members = [m for m in (dim.get("member") or []) if isinstance(m, dict)]
            names = [str(m.get("memberNameEn") or m.get("memberNameFr") or "").strip() for m in members]
            names = [name for name in names if name]
            dimensions.append({
                "position": dim.get("dimensionPositionId"),
                "name_en": dim.get("dimensionNameEn"),
                "name_fr": dim.get("dimensionNameFr"),
                "member_count": len(members),
                "members": names[:40],
                "members_truncated": len(names) > 40,
            })
        footnotes = [
            _clip(fn.get("footnotesEn"), 500)
            for fn in (obj.get("footnote") or [])[:5]
            if isinstance(fn, dict) and fn.get("footnotesEn")
        ]
        return {
            "product_id": str(obj.get("productId") or pid),
            "cansim_id": obj.get("cansimId"),
            "title_en": obj.get("cubeTitleEn"),
            "title_fr": obj.get("cubeTitleFr"),
            "start_date": obj.get("cubeStartDate"),
            "end_date": obj.get("cubeEndDate"),
            "frequency_code": freq_code,
            "frequency": FREQUENCIES.get(freq_code) if freq_code is not None else None,
            "series_count": obj.get("nbSeriesCube"),
            "datapoint_count": obj.get("nbDatapointsCube"),
            "release_time": obj.get("releaseTime"),
            "archive_status": obj.get("archiveStatusEn") or obj.get("archiveStatusCode"),
            "subjects": [str(s) for s in (obj.get("subjectCode") or [])],
            "surveys": [str(s) for s in (obj.get("surveyCode") or [])],
            "dimensions": dimensions,
            "footnotes": footnotes,
            "issue_date": obj.get("issueDate"),
            "source": "Statistics Canada WDS",
            "source_url": "https://www150.statcan.gc.ca/t1/tbl1/en/tv.action?pid=" + str(obj.get("productId") or pid),
            "notes": ["Metadata from getCubeMetadata; dimension member lists are capped at 40 names."],
        }

    def vectors(self, vector_ids: Any, latest_n: Any = None) -> dict[str, Any]:
        ids = _parse_vector_ids(vector_ids)
        n = self._default_latest_n if latest_n is None else _clamp(latest_n, self._default_latest_n, 1, MAX_LATEST_N)
        payload = [{"vectorId": vid, "latestN": n} for vid in ids]
        data = self._post_json(f"{WDS_BASE}/getDataFromVectorsAndLatestNPeriods", payload)
        if not isinstance(data, list):
            raise StoreError("Statistics Canada returned an unexpected response", reason="bad_response")
        vectors: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for entry in data:
            if not isinstance(entry, dict):
                errors.append({"vector_id": "", "error": "malformed entry"})
                continue
            obj = entry.get("object")
            if str(entry.get("status", "")).upper() != "SUCCESS" or not isinstance(obj, dict):
                message = obj if isinstance(obj, str) else f"status {entry.get('status')}"
                errors.append({
                    "vector_id": str(entry.get("vectorId") or ""),
                    "error": _clip(message, 200),
                })
                continue
            points = [self._normalize_point(p) for p in (obj.get("vectorDataPoint") or []) if isinstance(p, dict)]
            if len(points) > n:
                points = points[-n:]
            vectors.append({
                "vector_id": str(obj.get("vectorId") or ""),
                "product_id": str(obj.get("productId") or ""),
                "coordinate": obj.get("coordinate"),
                "status_code": obj.get("responseStatusCode"),
                "points": points,
                "count": len(points),
                "latest": points[-1] if points else None,
            })
        if not vectors and errors:
            raise StoreError(
                "Statistics Canada returned no data for the requested vector(s): " + errors[0]["error"],
                reason="not_found",
            )
        return {
            "requested_vectors": ids,
            "latest_n": n,
            "count": len(vectors),
            "vectors": vectors,
            "errors": errors,
            "source": "Statistics Canada WDS",
            "source_url": "https://www150.statcan.gc.ca/t1/wds/rest/getDataFromVectorsAndLatestNPeriods",
            "fetched_at": self._now_iso(),
            "notes": [
                "value is as published; value_scaled applies decimals and scalar_factor_code when the value is numeric.",
                "WDS is rate limited (about 50 requests/second server-wide, 25/second per IP); request in small batches.",
            ],
        }

    # ── Bank of Canada Valet ───────────────────────────────────────────────────

    def boc_series(self, series: Any, start: Any = None, end: Any = None, limit: Any = None) -> dict[str, Any]:
        names = _parse_series(series)
        start_date = _parse_date(start, "start")
        end_date = _parse_date(end, "end")
        if start_date and end_date and start_date > end_date:
            raise StoreError("start must not be after end", reason="invalid_arguments")
        lim = self._default_boc_limit if limit is None else _clamp(limit, self._default_boc_limit, 1, MAX_BOC_LIMIT)
        params: dict[str, str] = {}
        if start_date:
            params["start_date"] = start_date.isoformat()
        if end_date:
            params["end_date"] = end_date.isoformat()
        series_path = urllib.parse.quote(",".join(names), safe=",._-")
        url = f"{VALET_BASE}/observations/{series_path}/json"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = self._get_json(url)
        if not isinstance(data, dict):
            raise StoreError("Bank of Canada returned an unexpected response", reason="bad_response")
        details = data.get("seriesDetail") if isinstance(data.get("seriesDetail"), dict) else {}
        raw_obs = data.get("observations") if isinstance(data.get("observations"), list) else []
        if not raw_obs and not any(name in details for name in names):
            raise StoreError("Bank of Canada Valet returned no series for this request", reason="not_found")
        observations: list[dict[str, Any]] = []
        for row in raw_obs:
            if not isinstance(row, dict):
                continue
            values: dict[str, Any] = {}
            for name in names:
                cell = row.get(name)
                if isinstance(cell, dict):
                    values[name] = cell.get("v")
                elif cell is not None:
                    values[name] = cell
            observations.append({"date": row.get("d"), "values": values})
        total = len(observations)
        truncated = total > lim
        if truncated:
            observations = observations[-lim:]
        series_meta = []
        for name in names:
            detail = details.get(name) if isinstance(details.get(name), dict) else {}
            meta = detail.get("metadata") if isinstance(detail.get("metadata"), dict) else {}
            series_meta.append({
                "series": name,
                "label": detail.get("label"),
                "description": detail.get("description"),
                "unit": meta.get("unit"),
                "frequency": meta.get("frequency"),
                "date_format": detail.get("dateFormat"),
            })
        terms = data.get("terms")
        return {
            "series": series_meta,
            "observations": observations,
            "count": len(observations),
            "total": total,
            "truncated": truncated,
            "start_date": start_date.isoformat() if start_date else None,
            "end_date": end_date.isoformat() if end_date else None,
            "terms_url": terms.get("url") if isinstance(terms, dict) else None,
            "source": "Bank of Canada Valet",
            "source_url": "https://www.bankofcanada.ca/valet/",
            "fetched_at": self._now_iso(),
            "notes": [
                "Valet path format is /valet/observations/{series}/json; multiple series are comma-separated.",
                "When truncated, the most recent `count` observations are returned.",
            ],
        }

    def boc_lists(self, kind: Any = "series", query: Any = None, limit: Any = None) -> dict[str, Any]:
        name = str(kind or "series").strip().lower()
        if name not in ("series", "groups"):
            raise StoreError("kind must be 'series' or 'groups'", reason="invalid_arguments")
        lim = DEFAULT_LIST_LIMIT if limit is None else _clamp(limit, DEFAULT_LIST_LIMIT, 1, MAX_LIST_LIMIT)
        text = " ".join(str(query or "").split())
        if len(text) > 100:
            raise StoreError("query is too long (max 100 characters)", reason="invalid_arguments")
        needle = text.lower()
        data = self._get_json(f"{VALET_BASE}/lists/{name}/json")
        block = data.get(name) if isinstance(data, dict) else None
        if not isinstance(block, dict):
            raise StoreError("Bank of Canada returned an unexpected list response", reason="bad_response")
        matched: list[dict[str, str]] = []
        for ident, info in block.items():
            if not isinstance(info, dict):
                continue
            label = str(info.get("label") or "")
            description = str(info.get("description") or "")
            if needle and needle not in str(ident).lower() and needle not in label.lower() and needle not in description.lower():
                continue
            matched.append({"id": str(ident), "label": label, "description": description})
        total = len(matched)
        items = matched[:lim]
        return {
            "kind": name,
            "query": text or None,
            "total": total,
            "count": len(items),
            "items": items,
            "truncated": total > lim,
            "source": "Bank of Canada Valet",
            "source_url": f"https://www.bankofcanada.ca/valet/lists/{name}",
            "fetched_at": self._now_iso(),
            "notes": ["The full Valet series list is large (several MB); filter with query and keep limit small."],
        }

    # ── status ─────────────────────────────────────────────────────────────────

    def status(self, probe: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {
            "ok": True,
            "plugin": "statcan-desk",
            "version": "0.1.0",
            "sources": {
                "statcan_wds": {
                    "base_url": WDS_BASE,
                    "verified": "documentation",
                    "note": (
                        "Endpoint paths and POST bodies follow the official WDS User Guide; live "
                        "requests from this host returned HTTP 403 (security check page) on 2027-01-02."
                    ),
                },
                "bank_of_canada_valet": {
                    "base_url": VALET_BASE,
                    "verified": True,
                    "note": (
                        "Verified live 2027-01-02: /observations/{series}/json and /lists/series/json "
                        "returned HTTP 200. The format is a path segment, not a .json suffix."
                    ),
                },
            },
            "tools": ["statcan_status", "statcan_cube", "statcan_vectors", "boc_series", "boc_lists"],
            "settings": {
                "timeout_seconds": self._timeout,
                "default_latest_n": self._default_latest_n,
                "default_boc_limit": self._default_boc_limit,
            },
            "notes": [
                "No API key is required. Statistics Canada WDS may block datacenter traffic with a security check.",
                "BoC Valet values are strings as published; WDS numeric values include decimals and scalar factors.",
            ],
        }
        if probe:
            probes: dict[str, Any] = {}
            try:
                # Any valid WDS JSON envelope proves reachability; don't require the table to exist.
                data = self._post_json(f"{WDS_BASE}/getCubeMetadata", [{"productId": 18100004}])
                if not isinstance(data, list):
                    raise StoreError("unexpected WDS response", reason="bad_response")
                probes["statcan_wds"] = {"reachable": True}
            except StoreError as exc:
                probes["statcan_wds"] = {"reachable": False, "error": str(exc), "reason": exc.reason}
            try:
                self.boc_series("FXUSDCAD", limit=1)
                probes["bank_of_canada_valet"] = {"reachable": True}
            except StoreError as exc:
                probes["bank_of_canada_valet"] = {"reachable": False, "error": str(exc), "reason": exc.reason}
            result["probe"] = probes
        return result
