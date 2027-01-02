"""UK Brief store: GOV.UK search, Companies House, EA flood-monitoring and UK Police API.

All four sources were probed on 2027-01-02:
- GOV.UK search API: HTTP 200 JSON (q, count, fields).
- Companies House search: endpoint exists; HTTP 401 without credentials (expected).
  HTTP Basic auth uses the API key as username and an empty password.
- Environment Agency flood-monitoring: HTTP 200 with ``min-severity=3`` and with
  ``lat=&long=&dist=``; parameter names are ``min-severity``, ``lat``, ``long``, ``dist``
  (``min_severity`` and ``limit`` are rejected with HTTP 400).
- UK Police API: HTTP 200 for ``crimes-street/all-crime?lat=&lng=&date=YYYY-MM``;
  responses are large, so the tool returns aggregated counts and a small sample.

Production HTTP uses ``urllib_fetch`` only (fixed HTTPS bases, timeout, 8 MB body cap,
no redirects). Tests inject a fake fetcher or monkeypatch ``urllib_fetch``.
"""

from __future__ import annotations

import base64
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import UTC, datetime
from typing import Any, Callable, Mapping

USER_AGENT = "EvaUkBrief/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
GOVUK_SEARCH = "https://www.gov.uk/api/search.json"
CH_SEARCH = "https://api.company-information.service.gov.uk/search/companies"
CH_COMPANY_PAGE = "https://find-and-update.company-information.service.gov.uk/company"
EA_FLOODS = "https://environment.data.gov.uk/flood-monitoring/id/floods"
POLICE_CRIMES = "https://data.police.uk/api/crimes-street/all-crime"
POLICE_FORCES = "https://data.police.uk/api/forces"
OGL_URL = "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
OGL_TEXT = "Contains public sector information licensed under the Open Government Licence v3.0."
DEFAULT_TIMEOUT = 20.0
MAX_BODY_BYTES = 8 * 1024 * 1024
DEFAULT_FLOOD_RADIUS_KM = 20.0
MAX_FLOOD_RADIUS_KM = 100.0
GOV_FIELDS = (
    "title,link,description,format,public_timestamp,organisations,content_store_document_type"
)
_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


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


def _clamp(value: Any, default: int, low: int, high: int) -> int:
    number = _int_or_none(value)
    return default if number is None else max(low, min(number, high))


def _clean(value: Any) -> str:
    if value is None:
        return ""
    text = _TAG_RE.sub(" ", str(value))
    return _WS_RE.sub(" ", text).strip()


def _clip(value: Any, limit: int = 300) -> str:
    text = _clean(value)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _dedupe(values: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        key = value.lower()
        if value and key not in seen:
            seen.add(key)
            out.append(value)
    return out


def _float_or_none(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None


class UkBriefStore:
    """UK public-data client for GOV.UK, Companies House, EA floods and police crime."""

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
        self._flood_radius = self._read_flood_radius()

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

    def _read_flood_radius(self) -> float:
        raw = self._setting("default_flood_radius_km", DEFAULT_FLOOD_RADIUS_KM)
        number = _float_or_none(raw)
        if number is None:
            return DEFAULT_FLOOD_RADIUS_KM
        return max(1.0, min(number, MAX_FLOOD_RADIUS_KM))

    def _api_key(self) -> str:
        raw = self._setting("companies_house_api_key", "")
        if not isinstance(raw, str) or not raw.strip():
            raise StoreError(
                "companies_house_api_key is not configured; add the Companies House API key "
                "in the uk-brief plugin settings (used as the HTTP Basic username with a blank password).",
                reason="missing_setting",
            )
        return raw.strip()

    def _scrub(self, text: str) -> str:
        key = self._setting("companies_house_api_key", "")
        if isinstance(key, str) and key.strip():
            text = text.replace(key.strip(), "[redacted]")
        return text

    def _now_iso(self) -> str:
        return datetime.fromtimestamp(float(self._clock()), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    # ── transport ──────────────────────────────────────────────────────────────

    def _request(self, url: str, headers: Mapping[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
        fetch = self._fetcher or urllib_fetch
        try:
            result = fetch(url, method="GET", headers=headers, body=None, timeout=self._timeout)
        except StoreError as exc:
            message = self._scrub(str(exc))
            raise StoreError(message, reason=exc.reason, status=exc.status) from None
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

    def _get_json(self, url: str, headers: Mapping[str, str] | None = None) -> Any:
        status, _resp_headers, raw = self._request(url, headers=headers)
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

    # ── GOV.UK search ──────────────────────────────────────────────────────────

    def gov_search(self, query: Any, limit: Any = 5) -> dict[str, Any]:
        text = " ".join(str(query or "").split())
        if not text:
            raise StoreError("query must not be empty", reason="invalid_arguments")
        if len(text) > 200:
            raise StoreError("query is too long (max 200 characters)", reason="invalid_arguments")
        lim = _clamp(limit, 5, 1, 25)
        url = GOVUK_SEARCH + "?" + urllib.parse.urlencode({"q": text, "count": lim, "fields": GOV_FIELDS})
        data = self._get_json(url)
        if not isinstance(data, dict):
            raise StoreError("GOV.UK search returned an unexpected response", reason="bad_response")
        rows = data.get("results") if isinstance(data.get("results"), list) else []
        results = []
        for row in rows[:lim]:
            if not isinstance(row, dict):
                continue
            link = str(row.get("link") or "").strip()
            if link.startswith("https://"):
                page_url: str | None = link
            elif link.startswith("/"):
                page_url = "https://www.gov.uk" + link
            elif link:
                page_url = "https://www.gov.uk/" + link
            else:
                page_url = None
            organisations: list[str] = []
            for org in (row.get("organisations") or [])[:8]:
                if isinstance(org, dict):
                    name = _clean(org.get("title") or org.get("name") or org.get("acronym") or org.get("slug") or "")
                else:
                    name = _clean(org)
                if name:
                    organisations.append(name)
            results.append({
                "title": _clean(row.get("title") or ""),
                "url": page_url,
                "description": _clip(row.get("description") or "", 300),
                "format": row.get("format"),
                "updated": row.get("public_timestamp"),
                "organisations": _dedupe(organisations)[:8],
                "document_type": row.get("content_store_document_type") or row.get("document_type"),
            })
        total = _int_or_none(data.get("total"))
        return {
            "query": text,
            "total": total if total is not None else len(results),
            "count": len(results),
            "results": results,
            "source": "GOV.UK search API",
            "source_url": "https://www.gov.uk/search",
            "attribution": OGL_TEXT,
            "licence_url": OGL_URL,
            "fetched_at": self._now_iso(),
            "notes": ["GOV.UK search results index guidance, publications, news and policies; open the URL for the current page."],
        }

    # ── Companies House ────────────────────────────────────────────────────────

    def company_search(self, query: Any, limit: Any = 5) -> dict[str, Any]:
        key = self._api_key()
        text = " ".join(str(query or "").split())
        if not text:
            raise StoreError("query must not be empty", reason="invalid_arguments")
        if len(text) > 200:
            raise StoreError("query is too long (max 200 characters)", reason="invalid_arguments")
        lim = _clamp(limit, 5, 1, 25)
        url = CH_SEARCH + "?" + urllib.parse.urlencode({"q": text, "items_per_page": lim})
        token = base64.b64encode((key + ":").encode("utf-8")).decode("ascii")
        data = self._get_json(url, headers={"Authorization": "Basic " + token, "Accept": "application/json"})
        if not isinstance(data, dict):
            raise StoreError("Companies House returned an unexpected response", reason="bad_response")
        rows = data.get("items") if isinstance(data.get("items"), list) else []
        results = []
        for row in rows[:lim]:
            if not isinstance(row, dict):
                continue
            number = str(row.get("company_number") or "").strip()
            results.append({
                "name": _clean(row.get("title") or row.get("company_name") or ""),
                "company_number": number,
                "status": row.get("company_status"),
                "type": row.get("company_type"),
                "created": row.get("date_of_creation"),
                "ceased": row.get("date_of_cessation"),
                "address": _clean(row.get("address_snippet") or ""),
                "description": _clip(row.get("description") or row.get("snippet") or row.get("address_snippet") or "", 300),
                "url": f"{CH_COMPANY_PAGE}/{urllib.parse.quote(number, safe='')}" if number else None,
            })
        total = _int_or_none(data.get("total_results"))
        return {
            "query": text,
            "total": total if total is not None else len(results),
            "count": len(results),
            "results": results,
            "source": "Companies House",
            "source_url": "https://find-and-update.company-information.service.gov.uk/search?q=" + urllib.parse.quote_plus(text),
            "attribution": OGL_TEXT + " Source: Companies House.",
            "licence_url": OGL_URL,
            "fetched_at": self._now_iso(),
            "notes": [
                "Requires the companies_house_api_key setting (HTTP Basic username, blank password); the key is never returned.",
                "Companies House data reflects filings and can lag; open the company URL for the authoritative record.",
            ],
        }

    # ── Environment Agency flood-monitoring ────────────────────────────────────

    def flood(
        self,
        lat: Any = None,
        lon: Any = None,
        radius_km: Any = None,
        min_severity: Any = None,
        limit: Any = None,
    ) -> dict[str, Any]:
        lat_value = _float_or_none(lat)
        lon_value = _float_or_none(lon)
        if (lat is None) != (lon is None):
            raise StoreError("lat and lon must be provided together (or both omitted)", reason="invalid_arguments")
        if lat is not None:
            if lat_value is None or lon_value is None:
                raise StoreError("lat and lon must be numbers", reason="invalid_arguments")
            if not -90 <= lat_value <= 90:
                raise StoreError("lat must be between -90 and 90", reason="invalid_arguments")
            if not -180 <= lon_value <= 180:
                raise StoreError("lon must be between -180 and 180", reason="invalid_arguments")
        if radius_km is None:
            radius = self._flood_radius
        else:
            radius_value = _float_or_none(radius_km)
            if radius_value is None:
                raise StoreError("radius_km must be a number", reason="invalid_arguments")
            radius = max(1.0, min(radius_value, MAX_FLOOD_RADIUS_KM))
        severity = _int_or_none(min_severity)
        if min_severity is not None and (severity is None or not 1 <= severity <= 4):
            raise StoreError("min_severity must be 1, 2, 3 or 4", reason="invalid_arguments")
        lim = _clamp(limit, 20, 1, 50)

        params: dict[str, str] = {}
        if lat_value is not None and lon_value is not None:
            params["lat"] = f"{lat_value:.5f}"
            params["long"] = f"{lon_value:.5f}"
            params["dist"] = f"{radius:g}"
        if severity is not None:
            params["min-severity"] = str(severity)
        url = EA_FLOODS + ("?" + urllib.parse.urlencode(params) if params else "")
        data = self._get_json(url)
        if not isinstance(data, dict):
            raise StoreError("Environment Agency returned an unexpected response", reason="bad_response")
        items = data.get("items") if isinstance(data.get("items"), list) else []
        rows = []
        for item in items:
            if not isinstance(item, dict):
                continue
            flood_area = item.get("floodArea") if isinstance(item.get("floodArea"), dict) else {}
            rows.append({
                "id": item.get("floodAreaID") or flood_area.get("notation"),
                "description": _clean(item.get("description") or ""),
                "severity": item.get("severity"),
                "severity_level": item.get("severityLevel"),
                "area": item.get("eaAreaName"),
                "region": item.get("eaRegionName"),
                "county": flood_area.get("county"),
                "river_or_sea": flood_area.get("riverOrSea"),
                "tidal": item.get("isTidal"),
                "raised": item.get("timeRaised"),
                "message_changed": item.get("timeMessageChanged"),
                "severity_changed": item.get("timeSeverityChanged"),
                "message": _clip(item.get("message") or "", 600),
                "url": item.get("@id"),
            })
        rows.sort(key=lambda row: (
            row["severity_level"] if isinstance(row["severity_level"], int) else 99,
            str(row.get("raised") or ""),
        ))
        total = len(rows)
        rows = rows[:lim]
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        location = None
        if lat_value is not None and lon_value is not None:
            location = {"lat": lat_value, "lon": lon_value, "radius_km": radius}
        return {
            "location": location,
            "min_severity": severity,
            "total": total,
            "count": len(rows),
            "flooded_areas": rows,
            "meta": {
                "publisher": meta.get("publisher"),
                "licence": meta.get("licence"),
                "documentation": meta.get("documentation"),
                "version": meta.get("version"),
            },
            "source": "Environment Agency flood-monitoring API",
            "source_url": "https://environment.data.gov.uk/flood-monitoring/doc/reference",
            "attribution": OGL_TEXT,
            "licence_url": meta.get("licence") or OGL_URL,
            "fetched_at": self._now_iso(),
            "notes": [
                "EA flood-monitoring covers England only (the service is labelled Beta).",
                "API parameter names are min-severity, lat, long and dist; the tool accepts lon and maps it to long.",
                "Flood warnings are ordered most severe first (severity_level 1 = most severe).",
            ],
        }

    # ── UK Police street-level crime ───────────────────────────────────────────

    def crime(self, lat: Any, lng: Any, month: Any = None, sample_limit: Any = None) -> dict[str, Any]:
        lat_value = _float_or_none(lat)
        lng_value = _float_or_none(lng)
        if lat_value is None or lng_value is None:
            raise StoreError("lat and lng must be numbers", reason="invalid_arguments")
        if not -90 <= lat_value <= 90:
            raise StoreError("lat must be between -90 and 90", reason="invalid_arguments")
        if not -180 <= lng_value <= 180:
            raise StoreError("lng must be between -180 and 180", reason="invalid_arguments")
        month_text = str(month).strip() if month is not None and str(month).strip() else None
        if month_text:
            match = _MONTH_RE.fullmatch(month_text)
            if not match:
                raise StoreError("month must be YYYY-MM", reason="invalid_arguments")
            now = datetime.fromtimestamp(float(self._clock()), tz=UTC)
            if (int(match.group(1)), int(match.group(2))) > (now.year, now.month):
                raise StoreError("month must not be in the future", reason="invalid_arguments")
        samples = _clamp(sample_limit, 3, 0, 10)
        params = {"lat": f"{lat_value:.6f}", "lng": f"{lng_value:.6f}"}
        if month_text:
            params["date"] = month_text
        url = POLICE_CRIMES + "?" + urllib.parse.urlencode(params)
        data = self._get_json(url)
        if not isinstance(data, list):
            raise StoreError("UK Police API returned an unexpected response", reason="bad_response")
        by_category: Counter[str] = Counter()
        by_street: Counter[str] = Counter()
        months: set[str] = set()
        sample: list[dict[str, Any]] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            category = str(item.get("category") or "unknown")
            by_category[category] += 1
            location = item.get("location") if isinstance(item.get("location"), dict) else {}
            street = location.get("street") if isinstance(location.get("street"), dict) else {}
            street_name = str(street.get("name") or "").strip()
            if street_name:
                by_street[street_name] += 1
            if item.get("month"):
                months.add(str(item.get("month")))
            if len(sample) < samples:
                outcome = item.get("outcome_status") if isinstance(item.get("outcome_status"), dict) else None
                sample.append({
                    "category": category,
                    "month": item.get("month"),
                    "street": street_name or None,
                    "latitude": location.get("latitude"),
                    "longitude": location.get("longitude"),
                    "outcome": outcome.get("category") if outcome else None,
                })
        total = len(data)
        sorted_months = sorted(months)
        notes = [
            "Street-level crime data covers England, Wales and Northern Ireland (not Scotland).",
            "The latest available month can lag by one to two months; without month the API returns its latest month.",
            "Summary only: counts by category, top streets and a small sample; no names or personal data are returned.",
        ]
        if total == 0:
            notes.append("No crimes were returned for this point and month; the API may not have data for that period yet.")
        return {
            "latitude": lat_value,
            "longitude": lng_value,
            "month": month_text or (sorted_months[-1] if sorted_months else None),
            "months": sorted_months[-6:],
            "total": total,
            "by_category": [{"category": name, "count": count} for name, count in by_category.most_common(25)],
            "top_streets": [{"street": name, "count": count} for name, count in by_street.most_common(10)],
            "sample": sample,
            "source": "data.police.uk (UK Police API)",
            "source_url": "https://data.police.uk/docs/method/crime-street/",
            "attribution": OGL_TEXT + " Data provided by data.police.uk.",
            "licence_url": OGL_URL,
            "fetched_at": self._now_iso(),
            "notes": notes,
        }

    # ── status ─────────────────────────────────────────────────────────────────

    def status(self, probe: bool = False) -> dict[str, Any]:
        key = self._setting("companies_house_api_key", "")
        key_configured = isinstance(key, str) and bool(key.strip())
        result: dict[str, Any] = {
            "ok": True,
            "plugin": "uk-brief",
            "version": "0.1.0",
            "sources": {
                "govuk_search": {
                    "base_url": GOVUK_SEARCH,
                    "auth": "none",
                    "verified": True,
                    "note": "Verified live 2027-01-02: HTTP 200 JSON with q, count and fields.",
                },
                "companies_house": {
                    "base_url": CH_SEARCH,
                    "auth": "HTTP Basic (API key as username, blank password)",
                    "verified": True,
                    "note": (
                        "Endpoint verified live 2027-01-02 (HTTP 401 without credentials, as expected); "
                        "requires the companies_house_api_key setting."
                    ),
                },
                "ea_flood_monitoring": {
                    "base_url": EA_FLOODS,
                    "auth": "none",
                    "verified": True,
                    "note": (
                        "Verified live 2027-01-02: HTTP 200 with min-severity=3 and lat/long/dist. "
                        "Parameter names are min-severity, lat, long, dist (min_severity and limit are rejected)."
                    ),
                },
                "uk_police": {
                    "base_url": POLICE_CRIMES,
                    "auth": "none",
                    "verified": True,
                    "note": (
                        "Verified live 2027-01-02: HTTP 200 for crimes-street/all-crime?lat=&lng=&date=YYYY-MM; "
                        "large result sets are summarized."
                    ),
                },
            },
            "tools": ["uk_status", "uk_gov_search", "uk_company", "uk_flood", "uk_crime"],
            "settings": {
                "timeout_seconds": self._timeout,
                "default_flood_radius_km": self._flood_radius,
                "companies_house_api_key_configured": key_configured,
            },
            "attribution": OGL_TEXT,
            "licence_url": OGL_URL,
            "notes": [
                "All four endpoints are keyless except Companies House, which needs an API key.",
                "EA flood warnings cover England; police crime covers England, Wales and Northern Ireland.",
            ],
        }
        if probe:
            probes: dict[str, Any] = {}

            def _probe(url: str, headers: Mapping[str, str] | None = None) -> dict[str, Any]:
                try:
                    self._get_json(url, headers=headers)
                    return {"reachable": True}
                except StoreError as exc:
                    return {"reachable": False, "error": self._scrub(str(exc)), "reason": exc.reason}

            probes["govuk_search"] = _probe(
                GOVUK_SEARCH + "?" + urllib.parse.urlencode({"q": "flood", "count": 1, "fields": "title,link"})
            )
            probes["ea_flood_monitoring"] = _probe(
                EA_FLOODS + "?" + urllib.parse.urlencode({"min-severity": "4"})
            )
            probes["uk_police"] = _probe(POLICE_FORCES)
            if key_configured:
                token = base64.b64encode((str(key).strip() + ":").encode("utf-8")).decode("ascii")
                probes["companies_house"] = _probe(
                    CH_SEARCH + "?" + urllib.parse.urlencode({"q": "test", "items_per_page": 1}),
                    headers={"Authorization": "Basic " + token, "Accept": "application/json"},
                )
            else:
                probes["companies_house"] = {"reachable": None, "configured": False, "skipped": True}
            result["probe"] = probes
        return result
