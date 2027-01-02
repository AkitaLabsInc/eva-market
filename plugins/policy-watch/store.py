"""Federal Register, Congress.gov and GOV.UK policy search.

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

PLUGIN_NAME = "policy-watch"
USER_AGENT = "Eva Policy Watch/0.1 (+https://github.com/AkitaLabsInc/eva-market)"
MAX_LIMIT = 100
CONGRESS_PAGE_LIMIT = 250  # documented maximum for the Congress.gov bills list endpoint
MAX_BODY_BYTES = 12 * 1024 * 1024
DEFAULTS = {
    "request_timeout_seconds": 15,
    "congress_api_key": "",
}

FR_SEARCH_URL = "https://www.federalregister.gov/api/v1/documents.json"
CONGRESS_BILLS_URL = "https://api.congress.gov/v3/bill"
GOVUK_SEARCH_URL = "https://www.gov.uk/api/search.json"

SOURCE_ORDER = ("federal_register", "congress", "govuk")
SOURCE_ALIASES = {
    "federal_register": "federal_register",
    "federal-register": "federal_register",
    "federalregister": "federal_register",
    "fr": "federal_register",
    "congress": "congress",
    "congress.gov": "congress",
    "congressgov": "congress",
    "govuk": "govuk",
    "gov.uk": "govuk",
    "uk": "govuk",
}
CONGRESS_COVERAGE_NOTE = (
    "Congress.gov API v3 has no keyword search on /v3/bill; the latest bills are fetched "
    "and filtered by title locally."
)
CONGRESS_TYPE_SLUGS = {
    "HR": "house-bill",
    "S": "senate-bill",
    "HJRES": "house-joint-resolution",
    "SJRES": "senate-joint-resolution",
    "HCONRES": "house-concurrent-resolution",
    "SCONRES": "senate-concurrent-resolution",
    "HRES": "house-resolution",
    "SRES": "senate-resolution",
}

Fetcher = Callable[..., tuple[int, dict[str, str], bytes]]


class PolicyError(RuntimeError):
    """An expected policy-watch failure (bad input, missing key, upstream error)."""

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
    timeout: float = 15.0,
) -> tuple[int, dict[str, str], bytes]:
    """Perform one HTTPS request and return ``(status, headers, body)``."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise PolicyError("Refusing to fetch a non-HTTPS URL", reason="blocked_url")
    request = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
            if len(raw) > MAX_BODY_BYTES:
                raise PolicyError("Upstream response is too large", reason="too_large")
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
    except PolicyError:
        raise
    except urllib.error.URLError as exc:
        reason = "timeout" if isinstance(getattr(exc, "reason", None), TimeoutError) else "network"
        raise PolicyError(f"Request failed: {type(exc).__name__}", reason=reason) from exc
    except (TimeoutError, OSError) as exc:
        raise PolicyError(f"Request failed: {type(exc).__name__}", reason="network") from exc


def _safe_url(url: str, prefix: str) -> str:
    if not url.startswith(prefix):
        raise PolicyError("Refusing to fetch an unexpected URL", reason="blocked_url")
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


def _date_part(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    match = re.match(r"^(\d{4}-\d{2}-\d{2})", text)
    return match.group(1) if match else text


def _detail(data: Any) -> str:
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            for key in ("message", "code"):
                value = error.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()[:240]
        if isinstance(error, str) and error.strip():
            return error.strip()[:240]
        for key in ("message", "detail", "Message", "errors"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:240]
            if isinstance(value, (dict, list)) and value:
                return str(value)[:240]
        if data:
            return str(data)[:240]
    return ""


def _upstream_error(source: str, status: int, data: Any) -> PolicyError:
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
    return PolicyError(message, reason=reason, status=status)


def parse_sources(value: Any) -> list[str]:
    """Resolve a CSV of source names/aliases (or empty / 'all') into ordered source ids."""
    raw = str(value or "").strip()
    if not raw:
        return list(SOURCE_ORDER)
    out: list[str] = []
    for token in raw.split(","):
        key = token.strip().lower()
        if not key:
            continue
        if key == "all":
            for name in SOURCE_ORDER:
                if name not in out:
                    out.append(name)
            continue
        name = SOURCE_ALIASES.get(key)
        if name is None:
            raise PolicyError(
                f"unknown source '{token.strip()}'; use federal_register, congress, govuk or all",
                reason="invalid_arguments",
            )
        if name not in out:
            out.append(name)
    if not out:
        raise PolicyError(
            "sources must name at least one of federal_register, congress, govuk",
            reason="invalid_arguments",
        )
    return out


def _fr_item(row: dict[str, Any]) -> dict[str, Any]:
    agencies = row.get("agencies") if isinstance(row.get("agencies"), list) else []
    names: list[str] = []
    for agency in agencies:
        if isinstance(agency, dict):
            name = _clean(agency.get("name")) or _clean(agency.get("raw_name"))
            if name:
                names.append(name)
    return {
        "source": "federal_register",
        "id": _clean(row.get("document_number")) or "",
        "title": _clean(row.get("title")) or "",
        "date": _date_part(row.get("publication_date")),
        "type": _clean(row.get("type")) or "",
        "url": _clean(row.get("html_url")) or "",
        "summary": _clean(row.get("abstract")) or "",
        "meta": {"agencies": names},
    }


def _congress_item(row: dict[str, Any]) -> dict[str, Any]:
    congress = _int_or_none(row.get("congress"))
    number = _clean(row.get("number")) or ""
    bill_type = (_clean(row.get("type")) or "").upper()
    latest = row.get("latestAction") if isinstance(row.get("latestAction"), dict) else {}
    slug = CONGRESS_TYPE_SLUGS.get(bill_type)
    url = _clean(row.get("url")) or ""
    if slug and congress and number:
        url = f"https://www.congress.gov/bill/{congress}th-congress/{slug}/{number}"
    identifier = f"{bill_type} {number}".strip()
    if not identifier and congress:
        identifier = f"{congress}-{number}"
    return {
        "source": "congress",
        "id": identifier or url,
        "title": _clean(row.get("title")) or "",
        "date": _date_part(latest.get("actionDate"))
        or _date_part(row.get("introducedDate"))
        or _date_part(row.get("updateDate")),
        "type": "bill",
        "url": url,
        "summary": _clean(latest.get("text")) or "",
        "meta": {
            "congress": congress,
            "number": number,
            "bill_type": bill_type,
            "origin_chamber": _clean(row.get("originChamber")),
            "latest_action": _clean(latest.get("text")),
            "latest_action_date": _date_part(latest.get("actionDate")),
            "introduced_date": _date_part(row.get("introducedDate")),
            "update_date": _date_part(row.get("updateDate")),
        },
    }


def _govuk_item(row: dict[str, Any]) -> dict[str, Any]:
    link = _clean(row.get("link")) or ""
    if link.startswith("/") and not link.startswith("//"):
        url = f"https://www.gov.uk{link}"
    elif link.startswith("https://www.gov.uk/"):
        url = link
    else:
        url = ""
    organisations = row.get("organisations") if isinstance(row.get("organisations"), list) else []
    names: list[str] = []
    for org in organisations:
        if isinstance(org, dict):
            name = _clean(org.get("title")) or _clean(org.get("slug"))
        else:
            name = _clean(org)
        if name:
            names.append(name)
    return {
        "source": "govuk",
        "id": link or (_clean(row.get("title")) or ""),
        "title": _clean(row.get("title")) or "",
        "date": _date_part(row.get("public_timestamp")),
        "type": _clean(row.get("format")) or _clean(row.get("document_type")) or "",
        "url": url,
        "summary": _clean(row.get("description")) or "",
        "meta": {"organisations": names, "document_type": _clean(row.get("document_type"))},
    }


class PolicyStore:
    """Settings and the three policy source searches."""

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
        try:
            value = float(self._settings.get("request_timeout_seconds"))
        except (TypeError, ValueError):
            value = 15.0
        return max(1.0, min(value, 120.0))

    def _congress_key(self) -> str:
        return str(self._settings.get("congress_api_key") or "").strip()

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
    ) -> tuple[int, Any]:
        merged = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if headers:
            merged.update(headers)
        try:
            status, _resp_headers, raw = self._fetcher(
                method, url, headers=merged, body=None, timeout=self._timeout()
            )
        except PolicyError:
            raise
        except Exception as exc:  # noqa: BLE001 - injected fetchers / transport failures
            raise PolicyError(f"{source}: request failed ({type(exc).__name__})", reason="network") from exc
        data: Any = None
        if raw:
            try:
                data = json.loads(raw.decode("utf-8", "replace"))
            except (ValueError, TypeError):
                data = None
        return int(status), data

    # -- per-source searches ----------------------------------------------

    def _search_federal_register(self, query: str, limit: int) -> tuple[list[dict[str, Any]], int | None, str | None]:
        params = urllib.parse.urlencode(
            [("conditions[term]", query), ("per_page", limit), ("order", "newest")]
        )
        prefix = f"{FR_SEARCH_URL}?"
        url = _safe_url(f"{prefix}{params}", prefix)
        status, data = self._fetch("GET", url, source="Federal Register")
        if status != 200:
            raise _upstream_error("Federal Register", status, data)
        if not isinstance(data, dict):
            raise PolicyError("Federal Register: unexpected response shape", reason="parse")
        rows = data.get("results") if isinstance(data.get("results"), list) else []
        items = [_fr_item(row) for row in rows if isinstance(row, dict)][:limit]
        return items, _int_or_none(data.get("count")), None

    def _search_congress(self, query: str, limit: int) -> tuple[list[dict[str, Any]], int | None, str | None]:
        key = self._congress_key()
        if not key:
            raise PolicyError(
                "congress: API key is not configured; set congress_api_key to a free key from "
                "api.congress.gov to search Congress.gov bills",
                reason="missing_api_key",
            )
        params = urllib.parse.urlencode([("format", "json"), ("limit", CONGRESS_PAGE_LIMIT)])
        prefix = f"{CONGRESS_BILLS_URL}?"
        url = _safe_url(f"{prefix}{params}", prefix)
        status, data = self._fetch("GET", url, source="Congress.gov", headers={"X-Api-Key": key})
        if status != 200:
            if status in (401, 403) and isinstance(data, dict) and isinstance(data.get("error"), dict):
                code = str(data["error"].get("code") or "")
                if "API_KEY" in code.upper():
                    raise PolicyError(
                        f"congress: API key rejected ({code}); check the congress_api_key setting",
                        reason="missing_api_key" if code == "API_KEY_MISSING" else "auth",
                        status=status,
                    )
            raise _upstream_error("Congress.gov", status, data)
        if not isinstance(data, dict):
            raise PolicyError("Congress.gov: unexpected response shape", reason="parse")
        rows = data.get("bills") if isinstance(data.get("bills"), list) else []
        tokens = [token for token in re.split(r"\s+", query.lower()) if token]
        matched: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            title = str(row.get("title") or "").lower()
            if tokens and not all(token in title for token in tokens):
                continue
            matched.append(_congress_item(row))
        pagination = data.get("pagination") if isinstance(data.get("pagination"), dict) else {}
        note = (
            f"{CONGRESS_COVERAGE_NOTE} Fetched {len(rows)} recent bill(s) "
            f"(API max {CONGRESS_PAGE_LIMIT}); {len(matched)} title match(es)."
        )
        return matched[:limit], _int_or_none(pagination.get("count")), note

    def _search_govuk(self, query: str, limit: int) -> tuple[list[dict[str, Any]], int | None, str | None]:
        params = urllib.parse.urlencode([("q", query), ("count", limit)])
        prefix = f"{GOVUK_SEARCH_URL}?"
        url = _safe_url(f"{prefix}{params}", prefix)
        status, data = self._fetch("GET", url, source="GOV.UK")
        if status != 200:
            raise _upstream_error("GOV.UK", status, data)
        if not isinstance(data, dict):
            raise PolicyError("GOV.UK: unexpected response shape", reason="parse")
        rows = data.get("results") if isinstance(data.get("results"), list) else []
        items = [_govuk_item(row) for row in rows if isinstance(row, dict)][:limit]
        return items, _int_or_none(data.get("total")), None

    # -- combined search ---------------------------------------------------

    def search(self, *, query: str, sources: str = "", limit: int = 10) -> dict[str, Any]:
        text = str(query or "").strip()
        if not text:
            raise PolicyError("query is required", reason="invalid_arguments")
        if len(text) > 200:
            raise PolicyError("query is too long (max 200 characters)", reason="invalid_arguments")
        selected = parse_sources(sources)
        limit = self._limit(limit)
        handlers = {
            "federal_register": self._search_federal_register,
            "congress": self._search_congress,
            "govuk": self._search_govuk,
        }
        results: list[dict[str, Any]] = []
        errors: dict[str, dict[str, str]] = {}
        totals: dict[str, int | None] = {}
        ok_sources: list[str] = []
        notes: dict[str, str] = {}
        for name in selected:
            try:
                items, total, note = handlers[name](text, limit)
            except PolicyError as exc:
                errors[name] = {"reason": exc.reason, "message": str(exc)}
                continue
            ok_sources.append(name)
            totals[name] = total
            if note:
                notes[name] = note
            results.extend(items)
        if not ok_sources:
            reasons = {entry["reason"] for entry in errors.values()}
            if len(errors) == 1:
                only = next(iter(errors.values()))
                raise PolicyError(only["message"], reason=only["reason"])
            reason = "missing_api_key" if "missing_api_key" in reasons else (
                sorted(reasons)[0] if reasons else "error"
            )
            message = "; ".join(f"{name}: {entry['message']}" for name, entry in errors.items())
            raise PolicyError(f"all sources failed — {message}", reason=reason)
        return {
            "query": text,
            "sources_requested": selected,
            "sources_ok": ok_sources,
            "limit_per_source": limit,
            "count": len(results),
            "results": results,
            "totals": totals,
            "errors": errors,
            "partial": bool(errors),
            "notes": notes,
        }

    # -- status ------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        key = bool(self._congress_key())
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "sources": {
                "federal_register": {
                    "url": FR_SEARCH_URL,
                    "api_key_required": False,
                    "status": "ready",
                },
                "congress": {
                    "url": CONGRESS_BILLS_URL,
                    "api_key_required": True,
                    "configured": key,
                    "status": "ready" if key else "missing_api_key",
                    "note": "Requires a free API key from api.congress.gov in the congress_api_key setting (sent as X-Api-Key). "
                            + CONGRESS_COVERAGE_NOTE,
                },
                "govuk": {
                    "url": GOVUK_SEARCH_URL,
                    "api_key_required": False,
                    "status": "ready",
                },
            },
            "limits": {
                "max_limit": MAX_LIMIT,
                "limit_applies_per_source": True,
                "congress_page_limit": CONGRESS_PAGE_LIMIT,
                "request_timeout_seconds": self._timeout(),
                "default_sources": list(SOURCE_ORDER),
            },
            "settings": {
                "request_timeout_seconds": self._timeout(),
                "congress_api_key_configured": key,
            },
        }
