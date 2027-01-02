"""EU TED notice search and USAspending federal award search.

All requests use stdlib urllib against fixed HTTPS hosts with a short timeout and a
plugin User-Agent. No tool argument is ever treated as a URL.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

PLUGIN_NAME = "tender-watch"
USER_AGENT = "Eva Tender Watch/0.1 (+https://github.com/AkitaLabsInc/eva-market)"
MAX_LIMIT = 100
MAX_BODY_BYTES = 12 * 1024 * 1024
DEFAULTS = {
    "request_timeout_seconds": 20,
    "ted_api_key": "",
}

TED_SEARCH_URL = "https://api.ted.europa.eu/v3/notices/search"
USASPENDING_URL = "https://api.usaspending.gov/api/v2/search/spending_by_award/"
TED_FIELDS = [
    "publication-number",
    "notice-title",
    "buyer-name",
    "buyer-country",
    "publication-date",
    "notice-type",
    "classification-cpv",
    "deadline-receipt-tender-date-lot",
    "deadline-receipt-request",
    "estimated-value-lot",
    "links",
]
US_FIELDS = [
    "Award ID",
    "Recipient Name",
    "Award Amount",
    "Description",
    "Start Date",
    "End Date",
    "Awarding Agency",
    "Awarding Sub Agency",
    "Contract Award Type",
    "generated_internal_id",
]

Fetcher = Callable[..., tuple[int, dict[str, str], bytes]]


class TenderError(RuntimeError):
    """An expected tender-watch failure (bad input, upstream error, missing key)."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


def urllib_fetch(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 20.0,
) -> tuple[int, dict[str, str], bytes]:
    """Perform one HTTPS request and return ``(status, headers, body)``."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise TenderError("Refusing to fetch a non-HTTPS URL", reason="blocked_url")
    request = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
            if len(raw) > MAX_BODY_BYTES:
                raise TenderError("Upstream response is too large", reason="too_large")
            return (
                int(getattr(response, "status", 200) or 200),
                {str(k): str(v) for k, v in response.headers.items()},
                raw,
            )
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(MAX_BODY_BYTES)
        except Exception:  # noqa: BLE001 - best effort error body
            raw = b""
        return int(exc.code), {str(k): str(v) for k, v in (exc.headers or {}).items()}, raw
    except TenderError:
        raise
    except urllib.error.URLError as exc:
        reason = "timeout" if isinstance(getattr(exc, "reason", None), TimeoutError) else "network"
        raise TenderError(f"Request failed: {type(exc).__name__}", reason=reason) from exc
    except (TimeoutError, OSError) as exc:
        raise TenderError(f"Request failed: {type(exc).__name__}", reason="network") from exc


def _safe_url(url: str, prefix: str) -> str:
    if not url.startswith(prefix):
        raise TenderError("Refusing to fetch an unexpected URL", reason="blocked_url")
    return url


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _float_or_none(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _first_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        for item in value:
            text = _first_text(item)
            if text:
                return text
        return ""
    if isinstance(value, dict):
        for key in ("eng", "ENG", "english"):
            if key in value:
                text = _first_text(value[key])
                if text:
                    return text
        for item in value.values():
            text = _first_text(item)
            if text:
                return text
    return ""


def _first_list_item(value: Any) -> str | None:
    if isinstance(value, (list, tuple)):
        for item in value:
            text = _first_text(item)
            if text:
                return text
        return None
    return _clean(value)


def _date_part(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    match = re.match(r"^(\d{4}-\d{2}-\d{2})", text)
    return match.group(1) if match else text


def _unique(values: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    if not isinstance(values, list):
        return out
    for item in values:
        text = str(item).strip()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _detail(data: Any) -> str:
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            for key in ("message", "type", "code"):
                value = error.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()[:240]
        if isinstance(error, str) and error.strip():
            return error.strip()[:240]
        for key in ("message", "detail", "Message"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:240]
    return ""


def _upstream_error(source: str, status: int, data: Any) -> TenderError:
    detail = _detail(data)
    if status == 429:
        reason = "rate_limited"
    elif status == 400:
        reason = "invalid_query"
    elif status in (401, 403):
        reason = "auth"
    else:
        reason = "http"
    message = f"{source}: HTTP {status}" + (f" — {detail}" if detail else "")
    return TenderError(message, reason=reason, status=status)


def build_ted_query(query: str, country: str | None = None, cpv: str | None = None) -> dict[str, Any]:
    """Build and validate the TED expert query plus normalised filter values."""
    text = str(query or "").strip()
    if not text:
        raise TenderError("query is required", reason="invalid_arguments")
    if len(text) > 200:
        raise TenderError("query is too long (max 200 characters)", reason="invalid_arguments")
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    parts = [f'FT ~ "{escaped}"']
    country_code: str | None = None
    if country is not None and str(country).strip():
        country_code = str(country).strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", country_code):
            raise TenderError(
                "country must be a 3-letter ISO code such as FRA or DEU", reason="invalid_arguments"
            )
        parts.append(f"buyer-country = {country_code}")
    cpv_pattern: str | None = None
    if cpv is not None and str(cpv).strip():
        raw = str(cpv).strip()
        if not re.fullmatch(r"[0-9]{2,8}\*?", raw):
            raise TenderError(
                "cpv must be a 2-8 digit CPV code or prefix (e.g. 45, 45000000)", reason="invalid_arguments"
            )
        if not raw.endswith("*") and len(raw) < 8:
            raw += "*"
        cpv_pattern = raw
        parts.append(f"classification-cpv = {cpv_pattern}")
    expert = " AND ".join(parts) + " SORT BY publication-number DESC"
    return {"text": text, "country": country_code, "cpv": cpv_pattern, "expert_query": expert}


def _ted_notice(raw: dict[str, Any]) -> dict[str, Any]:
    pubnum = _clean(raw.get("publication-number")) or ""
    links = raw.get("links") if isinstance(raw.get("links"), dict) else {}
    html = links.get("html") if isinstance(links.get("html"), dict) else {}
    url = ""
    for key in ("ENG", "eng"):
        candidate = html.get(key)
        if isinstance(candidate, str) and candidate.startswith("https://ted.europa.eu/"):
            url = candidate
            break
    if not url:
        for candidate in html.values():
            if isinstance(candidate, str) and candidate.startswith("https://ted.europa.eu/"):
                url = candidate
                break
    if not url and pubnum:
        url = f"https://ted.europa.eu/en/notice/-/detail/{urllib.parse.quote(pubnum, safe='-_')}"
    deadline_request = _first_list_item(raw.get("deadline-receipt-request"))
    deadline_tender = _first_list_item(raw.get("deadline-receipt-tender-date-lot"))
    deadline_date = _date_part(deadline_tender) or (
        deadline_request[:10] if deadline_request and re.match(r"^\d{4}-\d{2}-\d{2}", deadline_request) else None
    )
    buyer_countries = [str(item).strip().upper() for item in (raw.get("buyer-country") or []) if str(item).strip()]
    return {
        "publication_number": pubnum,
        "title": _first_text(raw.get("notice-title")),
        "buyer": _first_text(raw.get("buyer-name")),
        "buyer_countries": buyer_countries,
        "publication_date": _date_part(raw.get("publication-date")),
        "notice_type": _clean(raw.get("notice-type")) or "",
        "cpv_codes": _unique(raw.get("classification-cpv")),
        "deadline_date": deadline_date,
        "deadline_timestamp": deadline_request,
        "estimated_value": _float_or_none(_first_list_item(raw.get("estimated-value-lot"))),
        "url": url,
    }


def _us_award(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "award_id": _clean(raw.get("Award ID")) or "",
        "recipient_name": _clean(raw.get("Recipient Name")) or "",
        "award_amount": _float_or_none(raw.get("Award Amount")),
        "description": _clean(raw.get("Description")) or "",
        "start_date": _clean(raw.get("Start Date")),
        "end_date": _clean(raw.get("End Date")),
        "awarding_agency": _clean(raw.get("Awarding Agency")) or "",
        "awarding_sub_agency": _clean(raw.get("Awarding Sub Agency")) or "",
        "contract_award_type": _clean(raw.get("Contract Award Type")) or "",
        "internal_id": _clean(raw.get("generated_internal_id")) or "",
    }


class TenderStore:
    """Settings and the two upstream search calls."""

    def __init__(
        self,
        services: Any,
        *,
        fetcher: Fetcher | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._services = services
        self._fetcher = fetcher or urllib_fetch
        self._clock = clock
        self._settings = self._read_settings()

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULTS.items():
            try:
                value = settings.get(key, default)
            except Exception:  # noqa: BLE001
                continue
            if value is not None:
                out[key] = value
        return out

    def _timeout(self) -> float:
        value = _float_or_none(self._settings.get("request_timeout_seconds"))
        if value is None:
            value = 20.0
        return max(1.0, min(value, 120.0))

    def _ted_key(self) -> str:
        return str(self._settings.get("ted_api_key") or "").strip()

    def _limit(self, value: Any, default: int = 10) -> int:
        number = _int_or_none(value)
        if number is None:
            number = default
        return max(1, min(number, MAX_LIMIT))

    def _fetch(
        self,
        method: str,
        url: str,
        *,
        source: str,
        headers: dict[str, str] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        merged = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if headers:
            merged.update(headers)
        body = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            merged["Content-Type"] = "application/json"
        try:
            status, _resp_headers, raw = self._fetcher(
                method, url, headers=merged, body=body, timeout=self._timeout()
            )
        except TenderError:
            raise
        except Exception as exc:  # noqa: BLE001 - injected fetchers / transport failures
            raise TenderError(f"{source}: request failed ({type(exc).__name__})", reason="network") from exc
        data: Any = None
        if raw:
            try:
                data = json.loads(raw.decode("utf-8", "replace"))
            except (ValueError, TypeError):
                data = None
        return int(status), data

    # -- EU TED ------------------------------------------------------------

    def eu(self, *, query: str, country: str | None = None, cpv: str | None = None,
           limit: int = 10) -> dict[str, Any]:
        built = build_ted_query(query, country=country, cpv=cpv)
        limit = self._limit(limit)
        url = _safe_url(TED_SEARCH_URL, TED_SEARCH_URL)
        headers: dict[str, str] = {}
        key = self._ted_key()
        if key:
            headers["X-API-Key"] = key
        payload = {
            "query": built["expert_query"],
            "fields": list(TED_FIELDS),
            "limit": limit,
            "page": 1,
        }
        status, data = self._fetch("POST", url, source="TED notices", headers=headers, payload=payload)
        if status != 200:
            raise _upstream_error("TED notices", status, data)
        if not isinstance(data, dict):
            raise TenderError("TED notices: unexpected response shape", reason="parse")
        rows = data.get("notices") if isinstance(data.get("notices"), list) else []
        notices = [_ted_notice(row) for row in rows if isinstance(row, dict)]
        total = _int_or_none(data.get("totalNoticeCount"))
        return {
            "source": "ted",
            "query": {
                "text": built["text"],
                "country": built["country"],
                "cpv": built["cpv"],
                "expert_query": built["expert_query"],
            },
            "limit": limit,
            "page": 1,
            "total": total if total is not None else len(notices),
            "count": len(notices),
            "timed_out": bool(data.get("timedOut")),
            "notices": notices,
        }

    # -- USAspending -------------------------------------------------------

    def us(self, *, keyword: str, limit: int = 10) -> dict[str, Any]:
        text = str(keyword or "").strip()
        if not text:
            raise TenderError("keyword is required", reason="invalid_arguments")
        if len(text) > 200:
            raise TenderError("keyword is too long (max 200 characters)", reason="invalid_arguments")
        limit = self._limit(limit)
        url = _safe_url(USASPENDING_URL, USASPENDING_URL)
        payload = {
            "filters": {
                "keywords": [text],
                "award_type_codes": ["A", "B", "C", "D"],
            },
            "fields": list(US_FIELDS),
            "page": 1,
            "limit": limit,
            "sort": "Award Amount",
            "order": "desc",
            "subawards": False,
        }
        status, data = self._fetch("POST", url, source="USAspending", payload=payload)
        if status != 200:
            raise _upstream_error("USAspending", status, data)
        if not isinstance(data, dict):
            raise TenderError("USAspending: unexpected response shape", reason="parse")
        rows = data.get("results") if isinstance(data.get("results"), list) else []
        awards = [_us_award(row) for row in rows if isinstance(row, dict)]
        meta = data.get("page_metadata") if isinstance(data.get("page_metadata"), dict) else {}
        return {
            "source": "usaspending",
            "keyword": text,
            "limit": limit,
            "count": len(awards),
            "has_more": bool(meta.get("hasNext")),
            "awards": awards,
            "note": "USAspending spending_by_award covers awarded federal contracts (award types A-D), not open solicitations.",
        }

    # -- status ------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        key = bool(self._ted_key())
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "sources": {
                "ted": {
                    "url": TED_SEARCH_URL,
                    "method": "POST",
                    "api_key_required": False,
                    "api_key_configured": key,
                    "note": "TED Search API v3 is publicly accessible (verified 2027-01-02); an optional X-API-Key header is sent when the ted_api_key setting is set.",
                },
                "usaspending": {
                    "url": USASPENDING_URL,
                    "method": "POST",
                    "api_key_required": False,
                    "note": "Awarded federal contract spending (award types A-D); not open solicitations.",
                },
            },
            "limits": {"max_limit": MAX_LIMIT, "request_timeout_seconds": self._timeout()},
            "settings": {
                "request_timeout_seconds": self._timeout(),
                "ted_api_key_configured": key,
            },
        }
