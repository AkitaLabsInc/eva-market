"""OSINT evidence sources for the osint-desk plugin (stdlib only).

Sources (all fixed HTTPS hosts; tool arguments never carry URLs):

- Web search: DuckDuckGo Lite HTML (``lite.duckduckgo.com/lite/``) with a
  keyless Bing HTML fallback when DuckDuckGo yields no rows, plus Brave
  Search and Tavily when their optional keys are configured.
- News: GDELT DOC 2.0 artlist (``api.gdeltproject.org``) and Google News RSS
  (``news.google.com/rss/search``), deduplicated by URL.
- Wiki: Wikipedia API search/extracts on ``en.wikipedia.org`` plus Wikidata
  ``wbsearchentities`` and ``Special:EntityData`` on ``www.wikidata.org``,
  with bounded rabbit-hole expansion.
- Gov data: Canada CKAN ``package_search``/``package_show`` on
  ``open.canada.ca``. The ``catalog.data.gov`` CKAN API returned HTTP 404 on
  2027-01-02 (retired); the US portal therefore uses the replacement JSON
  search at ``catalog.data.gov/search?_format=json``, verified live that day.
- Archive: Wayback CDX and availability APIs plus Internet Archive
  ``advancedsearch.php``. The availability and advancedsearch endpoints were
  live-verified on 2027-01-02; CDX timed out during verification and is
  implemented from its documented response shape, tested offline.
- GitHub: repository and code search on ``api.github.com`` (code search
  requires authentication; an optional token setting/env var is supported).

Transport mirrors the HttpService pattern used by other first-party plugins:
when ``services.http`` is available (the normal Eva path) requests go through
``HttpService.request`` after an allow-list check; otherwise a guarded stdlib
``urllib`` fallback is used for the same fixed hosts. Tests inject a
``fetcher(method, url, headers, body)`` callable instead, so nothing touches
the network. Keys come from plugin settings or profile secrets
(``BRAVE_API_KEY`` / ``TAVILY_API_KEY`` / ``GITHUB_TOKEN``), are never echoed,
and are redacted from error messages.
"""
from __future__ import annotations

import base64
import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Mapping

from hermes_sdk import HttpError

VERSION = "0.1.0"
USER_AGENT = "EvaOsintDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 4 * 1024 * 1024
VERIFIED_AT = "2027-01-02"

DDG_LITE_URL = "https://lite.duckduckgo.com/lite/"
BING_SEARCH_URL = "https://www.bing.com/search"
BING_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
BRAVE_WEB_URL = "https://api.search.brave.com/res/v1/web/search"
TAVILY_URL = "https://api.tavily.com/search"
GDELT_DOC_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
GOOGLE_NEWS_RSS_URL = "https://news.google.com/rss/search"
WIKI_API_URL = "https://en.wikipedia.org/w/api.php"
WIKIDATA_API_URL = "https://www.wikidata.org/w/api.php"
WIKIDATA_ENTITYDATA_PREFIX = "https://www.wikidata.org/wiki/Special:EntityData/"
CANADA_CKAN_BASE = "https://open.canada.ca/data/api/3/action"
US_CATALOG_SEARCH_URL = "https://catalog.data.gov/search"
US_CATALOG_DATASET_PREFIX = "https://catalog.data.gov/dataset/"
WAYBACK_CDX_URL = "https://web.archive.org/cdx/search/cdx"
WAYBACK_AVAILABLE_URL = "https://archive.org/wayback/available"
IA_ADVANCEDSEARCH_URL = "https://archive.org/advancedsearch.php"
GITHUB_API_BASE = "https://api.github.com"

ALLOWED_HOSTS = frozenset(
    {
        "lite.duckduckgo.com",
        "duckduckgo.com",
        "www.bing.com",
        "api.search.brave.com",
        "api.tavily.com",
        "api.gdeltproject.org",
        "news.google.com",
        "en.wikipedia.org",
        "www.wikidata.org",
        "open.canada.ca",
        "catalog.data.gov",
        "web.archive.org",
        "archive.org",
        "api.github.com",
    }
)

DEFAULT_LIMIT = 10
MAX_LIMIT = 20
WIKI_DEFAULT_LIMIT = 5
WIKI_MAX_LIMIT = 10
DEEP_DEFAULT_LIMIT = 5
DEEP_MAX_LIMIT = 10
MAX_DEPTH = 2
MAX_RELATED_PER_ENTITY = 5
MAX_WIKI_ENTITIES = 12
MAX_QUERY_LENGTH = 500
MAX_WIKI_QUERY_LENGTH = 300
MAX_GOVDATA_QUERY_LENGTH = 300
MAX_TITLE_LENGTH = 300
MAX_SNIPPET_LENGTH = 600
MAX_SUMMARY_LENGTH = 800

ALLOWED_SEARCH_PROVIDERS = ("auto", "duckduckgo", "bing", "brave", "tavily")
ALLOWED_NEWS_SOURCES = ("auto", "gdelt", "google")
ALLOWED_TIMESPANS = ("15min", "1h", "24h", "7d")
DEFAULT_TIMESPAN = "24h"
ALLOWED_GOV_PORTALS = ("auto", "canada", "us")
ALLOWED_ARCHIVE_MODES = ("cdx", "availability", "ia")
ALLOWED_GITHUB_MODES = ("repositories", "code")
ALLOWED_GITHUB_SORTS = ("best-match", "stars", "forks", "updated")
DEFAULT_GITHUB_SORT = "best-match"

SECRET_SOURCES = {
    "brave": ("brave_api_key", "BRAVE_API_KEY"),
    "tavily": ("tavily_api_key", "TAVILY_API_KEY"),
    "github": ("github_token", "GITHUB_TOKEN"),
}

DEFAULTS: dict[str, Any] = {
    "brave_api_key": "",
    "tavily_api_key": "",
    "github_token": "",
    "request_timeout_seconds": 20,
}

CAVEATS = [
    "OSINT results come from public third-party indexes and are not fact-checked: coverage is incomplete, rankings are opaque, and absence of a result is not evidence that nothing exists. Verify claims against primary sources.",
    "Queries are sent over HTTPS to the fixed provider hosts named in status; avoid putting sensitive personal details in queries you would not share with those providers.",
    "DuckDuckGo Lite is HTML parsing, not an official API: markup changes or rate limits can break or empty it without notice. Brave and Tavily are only used when their keys are configured.",
    "GDELT is a public news index (duplicates, syndication, paywalls and sensational coverage are possible) and asks for at most one request every 5 seconds; Google News RSS links are Google redirect URLs, not the publisher URLs.",
    "Wikipedia/Wikidata content is user-edited: summaries and entity relations can be wrong or stale. Rabbit-hole expansion is capped (depth and entity count) and relation values are Wikidata item IDs, labelled only for the root entity searched.",
    "catalog.data.gov retired its CKAN API (HTTP 404 verified 2027-01-02); the US govdata portal uses its replacement /search?_format=json endpoint, whose shape may change independently of CKAN. Canada still uses CKAN package_search/package_show.",
    "Web Archive captures can be incomplete, robots-excluded or replay-shifted, and the CDX endpoint could not be verified live on 2027-01-02 (timeouts); treat capture lists as leads, not proof of exact historical content.",
    "GitHub code search requires authentication (HTTP 401 without a token, verified 2027-01-02); unauthenticated repository search is tightly rate-limited. Optional keys/tokens are read from settings or profile secrets and are never shown in results.",
    "No cache, database, telemetry, subprocesses or background polling: every tool call is a live read-only HTTPS request to fixed hosts with a timeout and a descriptive User-Agent.",
]

Fetcher = Callable[[str, str, dict[str, str], bytes | None], Any]


class OsintError(RuntimeError):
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


def _clip(value: Any, limit: int) -> str:
    text = _clean(value) or ""
    if len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


def _clean_title(value: Any, *, max_length: int = MAX_TITLE_LENGTH) -> str | None:
    """Strip HTML tags/entities, collapse whitespace and cap the length."""
    if value is None:
        return None
    text = re.sub(r"<[^>]*>", " ", str(value))
    text = html.unescape(text)
    text = " ".join(text.split())
    if not text:
        return None
    if len(text) > max_length:
        text = text[: max_length - 1].rstrip() + "…"
    return text


def _strip_html(value: Any) -> str:
    if value is None:
        return ""
    text = re.sub(r"<[^>]*>", " ", str(value))
    return " ".join(html.unescape(text).split())


def _valid_http_url(value: Any) -> str | None:
    text = _clean(value)
    if not text or any(ord(ch) <= 32 for ch in text):
        return None
    try:
        parsed = urllib.parse.urlsplit(text)
        _ = parsed.port
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    if parsed.username or parsed.password:
        return None
    return text


def _dedupe_key(url: str) -> str:
    parts = urllib.parse.urlsplit(url.strip())
    return urllib.parse.urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            parts.path.rstrip("/") or "/",
            parts.query,
            "",
        )
    )


def _redact(text: Any, *keys: str) -> str:
    out = str(text or "")
    for key in keys:
        if key:
            out = out.replace(key, "[REDACTED]")
    return out


def _short(text: Any, limit: int = 200) -> str:
    value = " ".join(str(text or "").split())
    if len(value) > limit:
        return value[: limit - 1].rstrip() + "…"
    return value


def _error_detail_from_body(body: bytes, *keys: str) -> str:
    """Short, key-redacted detail from an upstream error body (JSON or text)."""
    if not body:
        return ""
    text = body.decode("utf-8", "replace")
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        payload = None
    if isinstance(payload, dict):
        parts: list[str] = []
        err = payload.get("error")
        if isinstance(err, dict):
            parts = [
                part
                for part in (
                    _clean(err.get("code")),
                    _clean(err.get("message")),
                    _clean(err.get("detail")),
                )
                if part
            ]
        elif isinstance(err, str):
            parts = [_clean(err) or ""]
        if not parts:
            for field in ("message", "detail", "title", "reason"):
                cleaned = _clean(payload.get(field))
                if cleaned:
                    parts = [cleaned]
                    break
        return _short(_redact(": ".join(p for p in parts if p), *keys))
    return _short(_redact(_clean_title(text) or "", *keys))


def _host_of(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _bing_unwrap(href: Any) -> str | None:
    """Resolve a Bing result href to its destination URL.

    Bing HTML often wraps result links as www.bing.com/ck/a?u=a1<base64url>;
    decode that token back to the target, pass direct URLs through.
    """
    text = _valid_http_url(html.unescape(str(href or "")))
    if not text:
        return None
    parsed = urllib.parse.urlsplit(text)
    if parsed.hostname == "www.bing.com" and parsed.path.startswith("/ck/a"):
        token = (urllib.parse.parse_qs(parsed.query).get("u") or [""])[0]
        if token.startswith("a1"):
            token = token[2:]
            token += "=" * (-len(token) % 4)
            try:
                decoded = base64.urlsafe_b64decode(token).decode("utf-8", "ignore")
            except Exception:  # noqa: BLE001 - fall back to the redirect URL itself
                return text
            return _valid_http_url(decoded) or text
    return text


def _normalize_ddg_href(href: Any) -> str | None:
    """Resolve a DuckDuckGo Lite redirect href to its target http/https URL."""
    text = _clean(href)
    if not text:
        return None
    if text.startswith("//"):
        text = f"https:{text}"
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if host.endswith("duckduckgo.com") and parsed.path.startswith("/l/"):
        targets = urllib.parse.parse_qs(parsed.query).get("uddg")
        if targets:
            return _valid_http_url(urllib.parse.unquote(targets[0]))
        return None
    return _valid_http_url(text)


def _normalize_gdelt_seendate(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    compact = text.upper()
    if len(compact) == 16 and compact.endswith("Z"):
        try:
            parsed = datetime.strptime(compact, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
            return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
    return text


def _normalize_rfc822_date(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return text
    if parsed is None:
        return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _title_text(value: Any) -> str | None:
    """Titles may be plain strings or localized dicts with an ``en`` entry."""
    if isinstance(value, dict):
        for key in ("en", "en-US", "value"):
            cleaned = _clean_title(value.get(key))
            if cleaned:
                return cleaned
        for item in value.values():
            cleaned = _clean_title(item)
            if cleaned:
                return cleaned
        return None
    return _clean_title(value)


class OsintStore:
    """Live read-only OSINT lookups across the fixed public sources above."""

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

    # -- settings and secrets --------------------------------------------------

    def _setting(self, key: str) -> Any:
        default = DEFAULTS[key]
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return default
        try:
            value = settings.get(key, default)
        except Exception:  # noqa: BLE001 - settings must never break status
            return default
        return default if value is None else value

    def _timeout(self) -> float:
        value = self._setting("request_timeout_seconds")
        try:
            if isinstance(value, bool):
                raise ValueError
            number = int(value)
        except (TypeError, ValueError):
            number = 20
        return float(max(1, min(number, 120)))

    def _settings_errors(self) -> list[str]:
        errors: list[str] = []
        raw = self._setting("request_timeout_seconds")
        try:
            if isinstance(raw, bool):
                raise ValueError
            int(raw)
        except (TypeError, ValueError):
            errors.append(
                "request_timeout_seconds is not an integer; default 20s is used."
            )
        return errors

    def _secret_for(self, name: str) -> tuple[str, str | None]:
        setting_key, env_name = SECRET_SOURCES[name]
        value = str(self._setting(setting_key) or "").strip()
        if value:
            return value, "settings"
        secrets = getattr(self._services, "secrets", None)
        if secrets is not None:
            try:
                env_value = secrets.get(env_name)
            except Exception:  # noqa: BLE001 - unavailable scopes simply mean no key
                env_value = None
            if isinstance(env_value, str) and env_value.strip():
                return env_value.strip(), "environment"
        return "", None

    def _key_values(self) -> list[str]:
        values: list[str] = []
        for name in SECRET_SOURCES:
            value, _ = self._secret_for(name)
            if value:
                values.append(value)
        return values

    def _redact_all(self, text: Any) -> str:
        return _redact(text, *self._key_values())

    # -- transport (HttpService primary, urllib fallback) ----------------------

    def _check_allowed(self, url: str) -> str:
        try:
            parsed = urllib.parse.urlsplit(url)
            _ = parsed.port
        except ValueError as exc:
            raise OsintError("Refusing a malformed request URL.", reason="refused") from exc
        host = (parsed.hostname or "").lower().rstrip(".")
        if (
            parsed.scheme.lower() != "https"
            or parsed.username
            or parsed.password
            or host not in ALLOWED_HOSTS
        ):
            raise OsintError(
                "Refusing a request outside the fixed OSINT source hosts.",
                reason="refused",
            )
        return host

    def _http_service(self) -> Any | None:
        http = getattr(self._services, "http", None)
        if http is None:
            return None
        # FakeServices guards wrap the supplied service (or an offline stub
        # whose calls raise). Unwrap one layer purely to detect the stub.
        if type(http).__name__ == "_GuardedProxy":
            try:
                target = object.__getattribute__(http, "_target")
            except Exception:  # noqa: BLE001 - fall back to using the proxy
                return http
            if type(target).__name__ == "_Offline":
                return None
        return http

    @property
    def uses_sdk_http(self) -> bool:
        return self._http_service() is not None

    def _normalize_fetch_payload(self, source: str, payload: Any) -> tuple[int, bytes]:
        if isinstance(payload, tuple) and len(payload) == 3:
            status, _headers, body = payload
            if isinstance(body, (bytes, bytearray)):
                return int(status), bytes(body)
            if isinstance(body, str):
                return int(status), body.encode("utf-8")
            return int(status), json.dumps(body, ensure_ascii=False).encode("utf-8")
        status_attr = getattr(payload, "status", None)
        body_attr = getattr(payload, "body", None)
        if status_attr is not None and body_attr is not None:
            if isinstance(body_attr, (bytes, bytearray)):
                return int(status_attr), bytes(body_attr)
            return int(status_attr), str(body_attr).encode("utf-8", "replace")
        if isinstance(payload, (bytes, bytearray)):
            return 200, bytes(payload)
        if isinstance(payload, str):
            return 200, payload.encode("utf-8")
        if isinstance(payload, (dict, list)):
            return 200, json.dumps(payload, ensure_ascii=False).encode("utf-8")
        raise OsintError(
            f"{source}: unexpected transport response.", reason="bad_upstream_response"
        )

    def _request(
        self,
        source: str,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> tuple[int, bytes]:
        self._check_allowed(url)
        merged: dict[str, str] = {"User-Agent": USER_AGENT, "Accept": "*/*"}
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items()})

        if self._fetcher is not None:
            try:
                payload = self._fetcher(method, url, merged, body)
            except OsintError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise OsintError(
                    f"{source}: request failed ({type(exc).__name__}).",
                    reason="network",
                ) from exc
            status, data = self._normalize_fetch_payload(source, payload)
        elif (http := self._http_service()) is not None:
            try:
                response = http.request(
                    method,
                    url,
                    headers=merged,
                    content=body,
                    timeout=self._timeout(),
                )
            except HttpError as exc:
                reason = "refused" if getattr(exc, "reason", "failed") == "refused" else "network"
                detail = _short(self._redact_all(str(exc)))
                raise OsintError(
                    f"{source}: {detail or 'request refused by network policy'}.",
                    reason=reason,
                ) from exc
            except Exception as exc:  # noqa: BLE001 - host transport boundary
                raise OsintError(
                    f"{source}: request failed ({type(exc).__name__}).",
                    reason="network",
                ) from exc
            status = int(getattr(response, "status", 0) or 0)
            raw = getattr(response, "body", b"") or b""
            data = bytes(raw) if isinstance(raw, (bytes, bytearray)) else str(raw).encode("utf-8")
        else:
            request = urllib.request.Request(url, headers=merged, data=body, method=method)
            try:
                with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                    data = response.read(MAX_BODY_BYTES + 1)
                    status = int(getattr(response, "status", 200) or 200)
            except urllib.error.HTTPError as exc:
                try:
                    data = exc.read(MAX_BODY_BYTES + 1) or b""
                except Exception:  # noqa: BLE001 - best-effort error body
                    data = b""
                status = int(getattr(exc, "code", 0) or 0)
            except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
                raise OsintError(
                    f"{source}: network error ({type(exc).__name__}).", reason="network"
                ) from exc

        if len(data) > MAX_BODY_BYTES:
            raise OsintError(f"{source}: response too large.", reason="too_large")
        if 200 <= status < 300:
            return status, data
        detail = _error_detail_from_body(data, *self._key_values())
        message = f"{source}: HTTP {status}."
        if detail:
            message += f" {detail}"
        if status == 429:
            reason = "rate_limited"
        elif status in (401, 403):
            reason = "auth"
        elif status == 404:
            reason = "not_found"
        else:
            reason = "http"
        raise OsintError(self._redact_all(message), reason=reason)

    def _fetch_json(
        self,
        source: str,
        url: str,
        *,
        method: str = "GET",
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        allow_empty: bool = False,
    ) -> Any:
        _status, data = self._request(source, method, url, headers=headers, body=body)
        text = data.decode("utf-8", "replace")
        if not text.strip():
            if allow_empty:
                return None
            raise OsintError(
                f"{source}: empty response.", reason="bad_upstream_response"
            )
        try:
            return json.loads(text)
        except (ValueError, TypeError) as exc:
            raise OsintError(
                f"{source}: response was not valid JSON.", reason="bad_upstream_response"
            ) from exc

    def _fetch_text(
        self,
        source: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        allow_empty: bool = False,
    ) -> str:
        _status, data = self._request(source, "GET", url, headers=headers)
        text = data.decode("utf-8", "replace")
        if not text.strip() and not allow_empty:
            raise OsintError(
                f"{source}: empty response.", reason="bad_upstream_response"
            )
        return text

    # -- validation ------------------------------------------------------------

    def _validate_query(self, value: Any, *, max_len: int = MAX_QUERY_LENGTH) -> str:
        if not isinstance(value, str):
            raise OsintError("query must be a string.", reason="invalid_query")
        if any(ord(ch) < 32 for ch in value):
            raise OsintError(
                "query must not contain control characters.", reason="invalid_query"
            )
        text = " ".join(value.split())
        if not text:
            raise OsintError("query is required and must not be blank.", reason="invalid_query")
        if len(text) > max_len:
            raise OsintError(
                f"query must be at most {max_len} characters.", reason="invalid_query"
            )
        return text

    def _validate_limit(self, value: Any, default: int, maximum: int) -> int:
        if value is None or value == "":
            return default
        if isinstance(value, bool):
            raise OsintError("limit must be an integer.", reason="invalid_limit")
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise OsintError("limit must be an integer.", reason="invalid_limit") from exc
        return max(1, min(number, maximum))

    def _validate_choice(
        self, value: Any, allowed: tuple[str, ...], default: str, *, reason: str, field: str
    ) -> str:
        text = str(value if value is not None else default).strip().lower()
        if not text:
            text = default
        if text not in allowed:
            raise OsintError(
                f"{field} must be one of: {', '.join(allowed)}.", reason=reason
            )
        return text

    def _validate_depth(self, value: Any) -> int:
        if value is None or value == "":
            return 1
        if isinstance(value, bool):
            raise OsintError("depth must be an integer 0-2.", reason="invalid_depth")
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise OsintError("depth must be an integer 0-2.", reason="invalid_depth") from exc
        return max(0, min(number, MAX_DEPTH))

    def _validate_year(self, value: Any, field: str) -> int | None:
        if value is None or value == "":
            return None
        if isinstance(value, bool):
            raise OsintError(f"{field} must be a 4-digit year.", reason="invalid_year")
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise OsintError(f"{field} must be a 4-digit year.", reason="invalid_year") from exc
        if number < 1900 or number > 2100:
            raise OsintError(f"{field} must be between 1900 and 2100.", reason="invalid_year")
        return number

    def _validate_urlish(self, value: Any) -> str:
        text = self._validate_query(value, max_len=500)
        if not re.fullmatch(
            r"(?:https?://)?[A-Za-z0-9.-]+(?::[0-9]{1,5})?(?:/[^\s]*)?", text
        ):
            raise OsintError(
                "query must look like a host or URL (e.g. example.com or example.com/page).",
                reason="invalid_query",
            )
        host_part = re.sub(r"^https?://", "", text).split("/")[0].split(":")[0]
        if "." not in host_part and host_part.lower() != "localhost":
            raise OsintError(
                "query must look like a host or URL with a dotted host.",
                reason="invalid_query",
            )
        return text

    def _validate_dataset_id(self, value: Any) -> str:
        text = _clean(value) or ""
        if not text or len(text) > 200 or not re.fullmatch(r"[A-Za-z0-9._-]+", text):
            raise OsintError(
                "dataset_id must be a CKAN id/name or dataset slug (letters, digits, . _ -).",
                reason="invalid_dataset_id",
            )
        return text

    # -- web search --------------------------------------------------------------

    def _search_duckduckgo(self, query: str, limit: int) -> list[dict[str, Any]]:
        source = "DuckDuckGo Lite"
        url = f"{DDG_LITE_URL}?{urllib.parse.urlencode({'q': query})}"
        text = self._fetch_text(source, url, headers={"Accept": "text/html"})
        snippets = [
            _strip_html(m)
            for m in re.findall(
                r"<td[^>]*class=['\"]result-snippet['\"][^>]*>(.*?)</td>",
                text,
                flags=re.S | re.I,
            )
        ]
        rows: list[dict[str, Any]] = []
        anchors = re.findall(r"<a\s+([^>]*)>(.*?)</a>", text, flags=re.S | re.I)
        snippet_index = 0
        for attrs, inner in anchors:
            class_match = re.search(r"class=(['\"])(.*?)\1", attrs, flags=re.S | re.I)
            if not class_match or "result-link" not in class_match.group(2):
                continue
            href_match = re.search(r"href=(['\"])(.*?)\1", attrs, flags=re.S | re.I)
            snippet = snippets[snippet_index] if snippet_index < len(snippets) else ""
            snippet_index += 1
            target = _normalize_ddg_href(href_match.group(2) if href_match else None)
            if not target:
                continue
            title = _clean_title(inner) or target
            rows.append(
                {
                    "provider": "duckduckgo",
                    "title": title,
                    "url": target,
                    "snippet": _clip(snippet, MAX_SNIPPET_LENGTH),
                }
            )
            if len(rows) >= limit:
                break
        return rows


    def _search_bing(self, query: str, limit: int) -> list[dict[str, Any]]:
        """Keyless Bing HTML fallback (used when DuckDuckGo returns no rows,
        e.g. its 202 anomaly challenge from some egress IPs)."""
        source = "Bing"
        url = f"{BING_SEARCH_URL}?{urllib.parse.urlencode({'q': query})}"
        text = self._fetch_text(
            source, url, headers={"Accept": "text/html", "User-Agent": BING_UA}
        )
        rows: list[dict[str, Any]] = []
        blocks = re.split(r'<li[^>]*class="[^"]*\bb_algo\b', text)
        for block in blocks[1:]:
            m = re.search(
                r"<h2[^>]*>\s*<a[^>]+href=(['\"])(.*?)\1[^>]*>(.*?)</a>",
                block,
                flags=re.S | re.I,
            )
            if not m:
                continue
            target = _bing_unwrap(m.group(2))
            if not target:
                continue
            snippet = ""
            sm = re.search(r"<p[^>]*>(.*?)</p>", block, flags=re.S | re.I)
            if sm:
                snippet = _strip_html(sm.group(1))
            rows.append(
                {
                    "provider": "bing",
                    "title": _clean_title(m.group(3)) or target,
                    "url": target,
                    "snippet": _clip(snippet, MAX_SNIPPET_LENGTH),
                }
            )
            if len(rows) >= limit:
                break
        return rows

    def _search_brave(self, query: str, limit: int, key: str) -> list[dict[str, Any]]:
        source = "Brave Search"
        url = f"{BRAVE_WEB_URL}?{urllib.parse.urlencode({'q': query, 'count': str(limit)})}"
        payload = self._fetch_json(
            source,
            url,
            headers={
                "Accept": "application/json",
                "X-Subscription-Token": key,
            },
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("web"), dict):
            raise OsintError(
                f"{source}: unexpected response (missing web results).",
                reason="bad_upstream_response",
            )
        raw_results = payload["web"].get("results")
        if not isinstance(raw_results, list):
            raise OsintError(
                f"{source}: unexpected response (missing web.results list).",
                reason="bad_upstream_response",
            )
        rows: list[dict[str, Any]] = []
        for raw in raw_results:
            if not isinstance(raw, dict):
                continue
            url_text = _valid_http_url(raw.get("url"))
            if not url_text:
                continue
            row: dict[str, Any] = {
                "provider": "brave",
                "title": _clean_title(raw.get("title")) or url_text,
                "url": url_text,
                "snippet": _clip(raw.get("description"), MAX_SNIPPET_LENGTH),
            }
            rows.append(row)
        return rows[:limit]

    def _search_tavily(self, query: str, limit: int, key: str) -> list[dict[str, Any]]:
        source = "Tavily"
        body = json.dumps(
            {
                "query": query,
                "topic": "general",
                "max_results": limit,
                "include_answer": False,
            }
        ).encode("utf-8")
        payload = self._fetch_json(
            source,
            TAVILY_URL,
            method="POST",
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {key}",
            },
            body=body,
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise OsintError(
                f"{source}: unexpected response (missing results list).",
                reason="bad_upstream_response",
            )
        rows: list[dict[str, Any]] = []
        for raw in payload["results"]:
            if not isinstance(raw, dict):
                continue
            url_text = _valid_http_url(raw.get("url"))
            if not url_text:
                continue
            row: dict[str, Any] = {
                "provider": "tavily",
                "title": _clean_title(raw.get("title")) or url_text,
                "url": url_text,
                "snippet": _clip(raw.get("content"), MAX_SNIPPET_LENGTH),
            }
            score = raw.get("score")
            if isinstance(score, (int, float)) and not isinstance(score, bool):
                row["score"] = score
            published = _clean(raw.get("published_date"))
            if published:
                row["published"] = published
            rows.append(row)
        return rows[:limit]

    @staticmethod
    def _merge_web_rows(
        per_provider: list[tuple[str, list[dict[str, Any]]]], limit: int
    ) -> list[dict[str, Any]]:
        merged: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for provider_name, rows in per_provider:
            for row in rows:
                url_text = row.get("url")
                if not url_text:
                    continue
                key = _dedupe_key(url_text)
                if key not in merged:
                    entry = {
                        "provider": provider_name,
                        "providers": [provider_name],
                        "title": row.get("title") or url_text,
                        "url": url_text,
                        "snippet": row.get("snippet") or "",
                    }
                    if row.get("score") is not None:
                        entry["score"] = row["score"]
                    if row.get("published"):
                        entry["published"] = row["published"]
                    merged[key] = entry
                    order.append(key)
                else:
                    entry = merged[key]
                    if provider_name not in entry["providers"]:
                        entry["providers"].append(provider_name)
                    if len(row.get("snippet") or "") > len(entry.get("snippet") or ""):
                        entry["snippet"] = row.get("snippet") or ""
                    if not entry.get("published") and row.get("published"):
                        entry["published"] = row["published"]
                    score = row.get("score")
                    if score is not None:
                        current = entry.get("score")
                        entry["score"] = score if current is None else max(current, score)
        out: list[dict[str, Any]] = []
        for key in order[:limit]:
            entry = merged[key]
            result = {
                "provider": entry["provider"],
                "providers": list(entry["providers"]),
                "title": entry["title"],
                "url": entry["url"],
                "snippet": entry["snippet"],
            }
            if entry.get("score") is not None:
                result["score"] = entry["score"]
            if entry.get("published"):
                result["published"] = entry["published"]
            out.append(result)
        return out

    def search(
        self,
        query: Any,
        *,
        provider: Any = "auto",
        limit: Any = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        text = self._validate_query(query, max_len=MAX_QUERY_LENGTH)
        requested = self._validate_choice(
            provider,
            ALLOWED_SEARCH_PROVIDERS,
            "auto",
            reason="invalid_provider",
            field="provider",
        )
        lim = self._validate_limit(limit, DEFAULT_LIMIT, MAX_LIMIT)

        if requested == "auto":
            run = ["duckduckgo", "bing"]
            for name in ("brave", "tavily"):
                value, _src = self._secret_for(name)
                if value:
                    run.append(name)
        else:
            run = [requested]
            if requested in ("brave", "tavily"):
                value, _src = self._secret_for(requested)
                if not value:
                    setting_key, env_name = SECRET_SOURCES[requested]
                    raise OsintError(
                        f"{requested} API key not configured (set {setting_key} or {env_name}).",
                        reason="missing_key",
                    )

        per_provider: list[tuple[str, list[dict[str, Any]]]] = []
        errors: list[dict[str, Any]] = []
        for name in run:
            if name == "bing" and any(rows for _n, rows in per_provider):
                continue  # keyless fallback only when earlier providers found nothing
            try:
                if name == "duckduckgo":
                    rows = self._search_duckduckgo(text, lim)
                elif name == "bing":
                    rows = self._search_bing(text, lim)
                elif name == "brave":
                    key, _src = self._secret_for("brave")
                    rows = self._search_brave(text, lim, key)
                else:
                    key, _src = self._secret_for("tavily")
                    rows = self._search_tavily(text, lim, key)
            except OsintError as exc:
                errors.append(
                    {
                        "provider": name,
                        "reason": exc.reason,
                        "message": self._redact_all(str(exc)),
                    }
                )
                continue
            per_provider.append((name, rows))

        if not per_provider:
            first = errors[0] if errors else {"message": "no provider ran", "reason": "error"}
            raise OsintError(str(first["message"]), reason=str(first["reason"]))

        results = self._merge_web_rows(per_provider, lim)
        providers_ok = [name for name, _rows in per_provider]
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": ("DuckDuckGo Lite" if run == ["duckduckgo"]
                else "Bing" if run == ["bing"]
                else "web search (multi-provider)"),
            "query": text,
            "provider": requested,
            "providers_requested": run,
            "providers_ok": providers_ok,
            "partial": bool(errors),
            "errors": errors,
            "limit": lim,
            "count": len(results),
            "results": results,
            "note": (
                "Results are deduplicated by URL (provider order preserved). "
                "DuckDuckGo Lite is parsed HTML, not an official API."
            ),
            "caveats": list(CAVEATS),
        }

    # -- news --------------------------------------------------------------------

    def _news_gdelt(self, query: str, limit: int, timespan: str) -> list[dict[str, Any]]:
        source = "GDELT DOC API"
        params = {
            "query": query,
            "mode": "artlist",
            "format": "json",
            "maxrecords": str(limit),
            "timespan": timespan,
            "sort": "hybridrel",
        }
        url = f"{GDELT_DOC_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json(
            source, url, headers={"Accept": "application/json"}, allow_empty=True
        )
        if payload is None:
            return []
        if not isinstance(payload, dict):
            raise OsintError(
                f"{source}: unexpected response (expected a JSON object).",
                reason="bad_upstream_response",
            )
        if isinstance(payload.get("articles"), list):
            raw_articles = payload["articles"]
        elif payload.get("error") or payload.get("message"):
            message = _clean_title(payload.get("error") or payload.get("message")) or "upstream error"
            raise OsintError(f"{source}: {message}.", reason="upstream_error")
        else:
            raise OsintError(
                f"{source}: unexpected response (missing articles list).",
                reason="bad_upstream_response",
            )
        rows: list[dict[str, Any]] = []
        for raw in raw_articles:
            if not isinstance(raw, dict):
                continue
            url_text = _valid_http_url(raw.get("url"))
            if not url_text:
                continue
            domain = _clean(raw.get("domain"))
            domain = domain.lower() if domain else (_host_of(url_text) or None)
            rows.append(
                {
                    "source": "gdelt",
                    "title": _clean_title(raw.get("title")) or "(untitled)",
                    "url": url_text,
                    "domain": domain,
                    "published": _normalize_gdelt_seendate(raw.get("seendate")),
                    "language": _clean(raw.get("language")),
                    "sourcecountry": _clean(raw.get("sourcecountry")),
                }
            )
        return rows

    def _news_google(self, query: str, limit: int) -> list[dict[str, Any]]:
        source = "Google News RSS"
        params = {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
        url = f"{GOOGLE_NEWS_RSS_URL}?{urllib.parse.urlencode(params)}"
        text = self._fetch_text(source, url, headers={"Accept": "application/rss+xml, text/xml"})
        try:
            root = ET.fromstring(text.encode("utf-8"))
        except ET.ParseError as exc:
            raise OsintError(
                f"{source}: response was not valid RSS/XML.", reason="bad_upstream_response"
            ) from exc
        rows: list[dict[str, Any]] = []
        for item in root.iter("item"):
            link_el = item.find("link")
            url_text = _valid_http_url(link_el.text if link_el is not None else None)
            if not url_text:
                continue
            title_el = item.find("title")
            pub_el = item.find("pubDate")
            desc_el = item.find("description")
            source_el = item.find("source")
            rows.append(
                {
                    "source": "google_news",
                    "title": _clean_title(title_el.text if title_el is not None else None)
                    or "(untitled)",
                    "url": url_text,
                    "domain": _host_of(url_text) or None,
                    "published": _normalize_rfc822_date(pub_el.text if pub_el is not None else None),
                    "snippet": _clip(_strip_html(desc_el.text if desc_el is not None else None), MAX_SNIPPET_LENGTH),
                    "outlet": _clean(source_el.text if source_el is not None else None),
                }
            )
            if len(rows) >= limit:
                break
        return rows

    def news(
        self,
        query: Any,
        *,
        source: Any = "auto",
        limit: Any = DEFAULT_LIMIT,
        timespan: Any = DEFAULT_TIMESPAN,
    ) -> dict[str, Any]:
        text = self._validate_query(query, max_len=MAX_QUERY_LENGTH)
        requested = self._validate_choice(
            source, ALLOWED_NEWS_SOURCES, "auto", reason="invalid_source", field="source"
        )
        span = self._validate_choice(
            timespan, ALLOWED_TIMESPANS, DEFAULT_TIMESPAN, reason="invalid_timespan", field="timespan"
        )
        lim = self._validate_limit(limit, DEFAULT_LIMIT, MAX_LIMIT)
        run = ["gdelt", "google"] if requested == "auto" else [requested]

        collected: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        sources_ok: list[str] = []
        for name in run:
            try:
                if name == "gdelt":
                    rows = self._news_gdelt(text, lim, span)
                else:
                    rows = self._news_google(text, lim)
            except OsintError as exc:
                errors.append(
                    {"source": name, "reason": exc.reason, "message": self._redact_all(str(exc))}
                )
                continue
            sources_ok.append(name)
            collected.extend(rows)

        if not sources_ok:
            first = errors[0] if errors else {"message": "no news source ran", "reason": "error"}
            raise OsintError(str(first["message"]), reason=str(first["reason"]))

        articles: list[dict[str, Any]] = []
        seen: set[str] = set()
        duplicates = 0
        for row in collected:
            key = _dedupe_key(row["url"])
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
            articles.append(row)
        articles = articles[:lim]

        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "GDELT DOC 2.0 API + Google News RSS" if requested == "auto" else requested,
            "query": text,
            "timespan": span,
            "requested_source": requested,
            "sources_ok": sources_ok,
            "partial": bool(errors),
            "errors": errors,
            "limit": lim,
            "count": len(articles),
            "duplicates": duplicates,
            "articles": articles,
            "note": (
                "GDELT uses timespan/sort=hybridrel; Google News RSS has no timespan filter, "
                "so its recency is whatever the feed returns. Deduplicated by URL."
            ),
            "caveats": list(CAVEATS),
        }

    # -- wiki / wikidata -----------------------------------------------------------

    def _wiki_search(self, query: str, limit: int) -> list[dict[str, Any]]:
        source = "Wikipedia API"
        params = {
            "action": "query",
            "list": "search",
            "srsearch": query,
            "srlimit": str(limit),
            "format": "json",
        }
        url = f"{WIKI_API_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json(source, url, headers={"Accept": "application/json"})
        if not isinstance(payload, dict) or not isinstance(payload.get("query"), dict):
            raise OsintError(
                f"{source}: unexpected response (missing query object).",
                reason="bad_upstream_response",
            )
        raw = payload["query"].get("search")
        if not isinstance(raw, list):
            raise OsintError(
                f"{source}: unexpected response (missing query.search list).",
                reason="bad_upstream_response",
            )
        rows: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            title = _clean_title(item.get("title"))
            if not title:
                continue
            pageid = item.get("pageid")
            rows.append(
                {
                    "title": title,
                    "pageid": pageid if isinstance(pageid, int) else None,
                    "snippet": _clip(_strip_html(item.get("snippet")), MAX_SNIPPET_LENGTH),
                    "url": "https://en.wikipedia.org/wiki/"
                    + urllib.parse.quote(title.replace(" ", "_"), safe="/:()"),
                    "timestamp": _clean(item.get("timestamp")),
                }
            )
        return rows

    def _wiki_summaries(self, titles: list[str]) -> dict[str, dict[str, Any]]:
        """Batch intro extracts + pageprops (wikibase_item) keyed by title."""
        source = "Wikipedia API"
        params = {
            "action": "query",
            "prop": "extracts|pageprops",
            "explaintext": "1",
            "exintro": "1",
            "exsentences": "3",
            "titles": "|".join(titles),
            "format": "json",
        }
        url = f"{WIKI_API_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json(source, url, headers={"Accept": "application/json"})
        out: dict[str, dict[str, Any]] = {}
        if not isinstance(payload, dict) or not isinstance(payload.get("query"), dict):
            return out
        pages = payload["query"].get("pages")
        if not isinstance(pages, dict):
            return out
        for page in pages.values():
            if not isinstance(page, dict):
                continue
            title = _clean(page.get("title"))
            if not title:
                continue
            entry: dict[str, Any] = {}
            extract = _clean(page.get("extract"))
            if extract:
                entry["summary"] = _clip(extract, MAX_SUMMARY_LENGTH)
            props = page.get("pageprops")
            if isinstance(props, dict):
                qid = _clean(props.get("wikibase_item"))
                if qid and re.fullmatch(r"Q[0-9]+", qid):
                    entry["wikidata_id"] = qid
            out[title] = entry
        return out

    def _wikidata_search(self, query: str) -> str | None:
        source = "Wikidata API"
        params = {
            "action": "wbsearchentities",
            "search": query,
            "language": "en",
            "format": "json",
            "limit": "1",
        }
        url = f"{WIKIDATA_API_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json(source, url, headers={"Accept": "application/json"})
        if not isinstance(payload, dict):
            return None
        hits = payload.get("search")
        if not isinstance(hits, list) or not hits or not isinstance(hits[0], dict):
            return None
        qid = _clean(hits[0].get("id"))
        if qid and re.fullmatch(r"Q[0-9]+", qid):
            return qid
        return None

    def _wikidata_entity(self, qid: str) -> dict[str, Any]:
        source = "Wikidata EntityData"
        url = f"{WIKIDATA_ENTITYDATA_PREFIX}{qid}.json"
        payload = self._fetch_json(source, url, headers={"Accept": "application/json"})
        if not isinstance(payload, dict) or not isinstance(payload.get("entities"), dict):
            raise OsintError(
                f"{source}: unexpected response (missing entities object).",
                reason="bad_upstream_response",
            )
        entity = payload["entities"].get(qid)
        if not isinstance(entity, dict):
            raise OsintError(
                f"{source}: entity {qid} missing from response.",
                reason="bad_upstream_response",
            )
        label = None
        labels = entity.get("labels")
        if isinstance(labels, dict) and isinstance(labels.get("en"), dict):
            label = _clean(labels["en"].get("value"))
        description = None
        descriptions = entity.get("descriptions")
        if isinstance(descriptions, dict) and isinstance(descriptions.get("en"), dict):
            description = _clean(descriptions["en"].get("value"))
        relations: list[dict[str, str]] = []
        seen_rel: set[tuple[str, str]] = set()
        claims = entity.get("claims")
        if isinstance(claims, dict):
            for prop, statements in claims.items():
                if not isinstance(statements, list):
                    continue
                for statement in statements:
                    if not isinstance(statement, dict):
                        continue
                    snak = statement.get("mainsnak")
                    if not isinstance(snak, dict):
                        continue
                    datavalue = snak.get("datavalue")
                    if not isinstance(datavalue, dict):
                        continue
                    value = datavalue.get("value")
                    if not isinstance(value, dict):
                        continue
                    value_id = _clean(value.get("id"))
                    if not value_id or not re.fullmatch(r"Q[0-9]+", value_id):
                        continue
                    rel_key = (str(prop), value_id)
                    if rel_key in seen_rel:
                        continue
                    seen_rel.add(rel_key)
                    relations.append({"property": str(prop), "value_id": value_id})
        relations.sort(key=lambda r: (r["property"], r["value_id"]))
        return {
            "id": qid,
            "label": label,
            "description": description,
            "url": f"https://www.wikidata.org/wiki/{qid}",
            "relations": relations,
        }

    def wiki(
        self,
        query: Any,
        *,
        limit: Any = WIKI_DEFAULT_LIMIT,
        depth: Any = 1,
    ) -> dict[str, Any]:
        text = self._validate_query(query, max_len=MAX_WIKI_QUERY_LENGTH)
        lim = self._validate_limit(limit, WIKI_DEFAULT_LIMIT, WIKI_MAX_LIMIT)
        dep = self._validate_depth(depth)

        warnings: list[dict[str, Any]] = []
        results = self._wiki_search(text, lim)

        summaries: dict[str, dict[str, Any]] = {}
        if results:
            try:
                summaries = self._wiki_summaries([r["title"] for r in results])
            except OsintError as exc:
                warnings.append(
                    {"section": "wikipedia_summaries", "reason": exc.reason,
                     "message": self._redact_all(str(exc))}
                )
        for row in results:
            extra = summaries.get(row["title"]) or {}
            if extra.get("summary"):
                row["summary"] = extra["summary"]
            if extra.get("wikidata_id"):
                row["wikidata_id"] = extra["wikidata_id"]

        wikidata: dict[str, Any] | None = None
        try:
            root_id = self._wikidata_search(text)
        except OsintError as exc:
            root_id = None
            warnings.append(
                {"section": "wikidata_search", "reason": exc.reason,
                 "message": self._redact_all(str(exc))}
            )
        if root_id:
            try:
                root = self._wikidata_entity(root_id)
            except OsintError as exc:
                root = None
                warnings.append(
                    {"section": "wikidata_entity", "reason": exc.reason,
                     "message": self._redact_all(str(exc))}
                )
            if root is not None:
                root_relations = root["relations"][:50]
                wikidata = {
                    "entity": {
                        "id": root["id"],
                        "label": root["label"],
                        "description": root["description"],
                        "url": root["url"],
                        "relations": root_relations,
                        "relations_count": len(root["relations"]),
                        "relations_truncated": len(root["relations"]) > 50,
                    },
                    "expanded": [],
                }
                if dep > 0:
                    visited: set[str] = {root["id"]}
                    # BFS frontier: (qid, via_from, via_property)
                    frontier: list[tuple[str, str, str]] = []
                    for rel in root["relations"][:MAX_RELATED_PER_ENTITY]:
                        if rel["value_id"] not in visited:
                            visited.add(rel["value_id"])
                            frontier.append((rel["value_id"], root["id"], rel["property"]))
                    expanded: list[dict[str, Any]] = []
                    level = 1
                    while frontier and level <= dep and len(visited) <= MAX_WIKI_ENTITIES:
                        next_frontier: list[tuple[str, str, str]] = []
                        for qid, via_from, via_prop in frontier:
                            if len(visited) > MAX_WIKI_ENTITIES:
                                break
                            try:
                                node = self._wikidata_entity(qid)
                            except OsintError as exc:
                                warnings.append(
                                    {"section": "wikidata_entity", "reason": exc.reason,
                                     "message": self._redact_all(str(exc))}
                                )
                                continue
                            expanded.append(
                                {
                                    "id": node["id"],
                                    "label": node["label"],
                                    "description": node["description"],
                                    "url": node["url"],
                                    "depth": level,
                                    "via": {"from_id": via_from, "property": via_prop},
                                    "relations": node["relations"][:10],
                                    "relations_count": len(node["relations"]),
                                }
                            )
                            if level < dep:
                                for rel in node["relations"][:MAX_RELATED_PER_ENTITY]:
                                    if rel["value_id"] not in visited:
                                        visited.add(rel["value_id"])
                                        next_frontier.append(
                                            (rel["value_id"], node["id"], rel["property"])
                                        )
                                        if len(visited) > MAX_WIKI_ENTITIES:
                                            break
                        frontier = next_frontier
                        level += 1
                    wikidata["expanded"] = expanded

        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "Wikipedia + Wikidata",
            "query": text,
            "limit": lim,
            "depth": dep,
            "count": len(results),
            "results": results,
            "wikidata": wikidata,
            "warnings": warnings,
            "caps": {
                "max_depth": MAX_DEPTH,
                "max_related_per_entity": MAX_RELATED_PER_ENTITY,
                "max_entities": MAX_WIKI_ENTITIES,
            },
            "note": (
                "Summaries are intro extracts (up to 3 sentences). Wikidata relations are "
                "item-valued claims labelled by property ID; rabbit-hole expansion is "
                "breadth-first, cycle-safe and capped."
            ),
            "caveats": list(CAVEATS),
        }

    # -- gov data ------------------------------------------------------------------

    def _canada_normalize(self, raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, dict):
            return None
        dataset_id = _clean(raw.get("id")) or _clean(raw.get("name"))
        title = _title_text(raw.get("title")) or dataset_id or "(untitled)"
        org = raw.get("organization")
        org_name = None
        if isinstance(org, dict):
            org_name = _title_text(org.get("title")) or _clean(org.get("name"))
        elif isinstance(org, str):
            org_name = org
        url_text = _valid_http_url(raw.get("url"))
        if not url_text and dataset_id:
            url_text = f"https://open.canada.ca/data/en/dataset/{dataset_id}"
        num_resources = raw.get("num_resources")
        return {
            "portal": "canada",
            "title": title,
            "name": _clean(raw.get("name")) or dataset_id,
            "id": dataset_id,
            "description": _clip(_strip_html(raw.get("notes")), 500) or None,
            "organization": org_name,
            "url": url_text,
            "resources_count": num_resources if isinstance(num_resources, int) else None,
            "modified": _clean(raw.get("metadata_modified")),
        }

    def _canada_search(self, query: str, limit: int, start: int) -> tuple[list[dict[str, Any]], int | None]:
        source = "Canada CKAN"
        url = f"{CANADA_CKAN_BASE}/package_search?{urllib.parse.urlencode({'q': query, 'rows': str(limit), 'start': str(start)})}"
        payload = self._fetch_json(source, url, headers={"Accept": "application/json"})
        return self._canada_payload_datasets(source, payload)

    def _canada_payload_datasets(
        self, source: str, payload: Any
    ) -> tuple[list[dict[str, Any]], int | None]:
        if not isinstance(payload, dict):
            raise OsintError(
                f"{source}: unexpected response (expected a JSON object).",
                reason="bad_upstream_response",
            )
        if payload.get("success") is False:
            err = payload.get("error")
            message = ""
            if isinstance(err, dict):
                message = _clean(err.get("message")) or ""
            raise OsintError(
                f"{source}: {message or 'upstream error'}.", reason="upstream_error"
            )
        result = payload.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("results"), list):
            raise OsintError(
                f"{source}: unexpected response (missing result.results list).",
                reason="bad_upstream_response",
            )
        rows = [r for r in (self._canada_normalize(x) for x in result["results"]) if r]
        total = result.get("count")
        return rows, total if isinstance(total, int) else None

    def _canada_detail(self, dataset_id: str) -> dict[str, Any]:
        source = "Canada CKAN"
        url = f"{CANADA_CKAN_BASE}/package_show?{urllib.parse.urlencode({'id': dataset_id})}"
        payload = self._fetch_json(source, url, headers={"Accept": "application/json"})
        if not isinstance(payload, dict):
            raise OsintError(
                f"{source}: unexpected response (expected a JSON object).",
                reason="bad_upstream_response",
            )
        if payload.get("success") is False:
            err = payload.get("error")
            message = ""
            if isinstance(err, dict):
                message = _clean(err.get("message")) or ""
            raise OsintError(
                f"{source}: {message or 'dataset not found'}.", reason="not_found"
            )
        result = payload.get("result")
        dataset = self._canada_normalize(result)
        if dataset is None:
            raise OsintError(
                f"{source}: unexpected response (missing result object).",
                reason="bad_upstream_response",
            )
        resources: list[dict[str, Any]] = []
        raw_resources = result.get("resources") if isinstance(result, dict) else None
        if isinstance(raw_resources, list):
            for res in raw_resources[:20]:
                if not isinstance(res, dict):
                    continue
                resources.append(
                    {
                        "name": _clean(res.get("name")),
                        "format": _clean(res.get("format")),
                        "url": _valid_http_url(res.get("url")),
                    }
                )
        dataset["resources"] = resources
        return dataset

    def _us_normalize(self, raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, dict):
            return None
        slug = _clean(raw.get("slug"))
        title = _title_text(raw.get("title")) or slug or "(untitled)"
        dcat = raw.get("dcat") if isinstance(raw.get("dcat"), dict) else {}
        description = raw.get("description") or dcat.get("description")
        org_name = None
        org = raw.get("organization")
        if isinstance(org, dict):
            org_name = _title_text(org.get("title")) or _clean(org.get("slug")) or _clean(org.get("name"))
        elif isinstance(org, str):
            org_name = org
        publisher = raw.get("publisher")
        if isinstance(publisher, dict):
            publisher = _title_text(publisher.get("name")) or _title_text(publisher.get("title"))
        elif not isinstance(publisher, str):
            publisher = None
        else:
            publisher = _clean(publisher)
        distribution = dcat.get("distribution")
        url_text = None
        if slug:
            url_text = f"{US_CATALOG_DATASET_PREFIX}{slug}"
        return {
            "portal": "us",
            "title": title,
            "name": slug,
            "id": _clean(raw.get("identifier")) or slug,
            "description": _clip(_strip_html(description), 500) or None,
            "organization": org_name or publisher,
            "url": url_text,
            "resources_count": len(distribution) if isinstance(distribution, list) else None,
            "modified": _clean(dcat.get("modified")),
        }

    def _us_search_raw(self, query: str, limit: int) -> list[dict[str, Any]]:
        source = "catalog.data.gov"
        params = [("_format", "json"), ("q", query), ("per_page", str(limit))]
        url = f"{US_CATALOG_SEARCH_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json(source, url, headers={"Accept": "application/json"})
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise OsintError(
                f"{source}: unexpected response (missing results list).",
                reason="bad_upstream_response",
            )
        return [r for r in (self._us_normalize(x) for x in payload["results"]) if r]

    def _us_detail(self, dataset_id: str) -> dict[str, Any]:
        rows = self._us_search_raw(dataset_id, 5)
        for row in rows:
            if row.get("name") == dataset_id or row.get("id") == dataset_id:
                row["resources"] = []
                return row
        raise OsintError(
            f"catalog.data.gov: no dataset with slug/id {dataset_id!r} found "
            f"(dataset pages live under {US_CATALOG_DATASET_PREFIX}<slug>).",
            reason="not_found",
        )

    def govdata(
        self,
        query: Any = None,
        *,
        portal: Any = "auto",
        limit: Any = DEFAULT_LIMIT,
        dataset_id: Any = None,
        start: Any = 0,
    ) -> dict[str, Any]:
        requested = self._validate_choice(
            portal, ALLOWED_GOV_PORTALS, "auto", reason="invalid_portal", field="portal"
        )
        lim = self._validate_limit(limit, DEFAULT_LIMIT, MAX_LIMIT)
        if isinstance(start, bool):
            raise OsintError("start must be a non-negative integer.", reason="invalid_start")
        try:
            start_num = int(start) if start is not None else 0
        except (TypeError, ValueError) as exc:
            raise OsintError(
                "start must be a non-negative integer.", reason="invalid_start"
            ) from exc
        start_num = max(0, start_num)

        warnings: list[dict[str, Any]] = []
        if dataset_id:
            detail_id = self._validate_dataset_id(dataset_id)
            if requested not in ("canada", "us"):
                raise OsintError(
                    "portal must be canada or us when dataset_id is given.",
                    reason="invalid_portal",
                )
            if requested == "canada":
                dataset = self._canada_detail(detail_id)
            else:
                dataset = self._us_detail(detail_id)
            return {
                "ok": True,
                "fetched_at": iso_utc(self._clock()),
                "source": "Canada CKAN" if requested == "canada" else "catalog.data.gov",
                "mode": "detail",
                "portal": requested,
                "query": None,
                "dataset_id": detail_id,
                "start": start_num,
                "limit": lim,
                "count": 1,
                "total": 1,
                "datasets": [dataset],
                "portals_ok": [requested],
                "partial": False,
                "errors": [],
                "warnings": warnings,
                "note": (
                    "Canada detail uses CKAN package_show. US detail searches the catalog "
                    "JSON endpoint for an exact slug/id because the former CKAN package_show "
                    "endpoint was retired (HTTP 404, verified 2027-01-02)."
                ),
                "caveats": list(CAVEATS),
            }

        text = self._validate_query(query, max_len=MAX_GOVDATA_QUERY_LENGTH)
        run = ["canada", "us"] if requested == "auto" else [requested]
        datasets: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        portals_ok: list[str] = []
        total: int | None = None
        for name in run:
            try:
                if name == "canada":
                    rows, ca_total = self._canada_search(text, lim, start_num)
                    if requested == "canada":
                        total = ca_total
                else:
                    rows = self._us_search_raw(text, lim)
                    if start_num:
                        warnings.append(
                            {"portal": "us", "message": "start is ignored for the us portal "
                             "(cursor pagination is not exposed by this tool)."}
                        )
            except OsintError as exc:
                errors.append(
                    {"portal": name, "reason": exc.reason, "message": self._redact_all(str(exc))}
                )
                continue
            portals_ok.append(name)
            datasets.extend(rows)

        if not portals_ok:
            first = errors[0] if errors else {"message": "no govdata portal ran", "reason": "error"}
            raise OsintError(str(first["message"]), reason=str(first["reason"]))

        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "open.canada.ca CKAN + catalog.data.gov" if requested == "auto" else requested,
            "mode": "search",
            "portal": requested,
            "query": text,
            "dataset_id": None,
            "start": start_num,
            "limit": lim,
            "count": len(datasets),
            "total": total,
            "datasets": datasets[: lim * 2] if requested == "auto" else datasets[:lim],
            "portals_ok": portals_ok,
            "partial": bool(errors),
            "errors": errors,
            "warnings": warnings,
            "note": (
                "Canada: CKAN package_search (rows/start). US: catalog.data.gov replacement "
                "JSON search (the CKAN API there returns HTTP 404 since its retirement, "
                "verified 2027-01-02); per_page=limit and start is ignored for US."
            ),
            "caveats": list(CAVEATS),
        }

    # -- archive ---------------------------------------------------------------------

    def _archive_cdx(
        self, urlish: str, limit: int, from_year: int | None, to_year: int | None
    ) -> list[dict[str, Any]]:
        source = "Wayback CDX API"
        params: list[tuple[str, str]] = [
            ("url", urlish),
            ("output", "json"),
            ("limit", str(limit)),
        ]
        if from_year is not None:
            params.append(("from", str(from_year)))
        if to_year is not None:
            params.append(("to", str(to_year)))
        url = f"{WAYBACK_CDX_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json(
            source, url, headers={"Accept": "application/json"}, allow_empty=True
        )
        if payload is None:
            return []
        if not isinstance(payload, list):
            raise OsintError(
                f"{source}: unexpected response (expected a JSON array).",
                reason="bad_upstream_response",
            )
        if not payload:
            return []
        header = payload[0]
        if not isinstance(header, list) or not all(isinstance(h, str) for h in header):
            raise OsintError(
                f"{source}: unexpected response (missing CDX header row).",
                reason="bad_upstream_response",
            )
        rows: list[dict[str, Any]] = []
        for raw in payload[1:]:
            if not isinstance(raw, list):
                continue
            record = {
                str(h): (raw[i] if i < len(raw) else None) for i, h in enumerate(header)
            }
            timestamp = _clean(record.get("timestamp"))
            original = _clean(record.get("original"))
            capture_url = None
            if timestamp and original:
                capture_url = f"https://web.archive.org/web/{timestamp}/{original}"
            rows.append(
                {
                    "timestamp": timestamp,
                    "original": original,
                    "url": capture_url,
                    "statuscode": _clean(record.get("statuscode")),
                    "mimetype": _clean(record.get("mimetype")),
                    "digest": _clean(record.get("digest")),
                    "length": _clean(record.get("length")),
                }
            )
        return rows[:limit]

    def _archive_availability(
        self, urlish: str, timestamp: str | None
    ) -> dict[str, Any] | None:
        source = "Wayback availability API"
        params = [("url", urlish)]
        if timestamp:
            params.append(("timestamp", timestamp))
        url = f"{WAYBACK_AVAILABLE_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json(source, url, headers={"Accept": "application/json"})
        if not isinstance(payload, dict):
            raise OsintError(
                f"{source}: unexpected response (expected a JSON object).",
                reason="bad_upstream_response",
            )
        snapshots = payload.get("archived_snapshots")
        if not isinstance(snapshots, dict):
            return None
        closest = snapshots.get("closest")
        if not isinstance(closest, dict) or not closest:
            return None
        return {
            "available": bool(closest.get("available")),
            "url": _valid_http_url(closest.get("url")),
            "timestamp": _clean(closest.get("timestamp")),
            "status": _clean(closest.get("status")),
        }

    def _archive_ia(self, query: str, limit: int) -> tuple[list[dict[str, Any]], int | None]:
        source = "Internet Archive advancedsearch"
        params: list[tuple[str, str]] = [
            ("q", query),
            ("fl[]", "identifier"),
            ("fl[]", "title"),
            ("fl[]", "description"),
            ("fl[]", "year"),
            ("fl[]", "mediatype"),
            ("rows", str(limit)),
            ("page", "1"),
            ("output", "json"),
        ]
        url = f"{IA_ADVANCEDSEARCH_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json(source, url, headers={"Accept": "application/json"})
        if not isinstance(payload, dict) or not isinstance(payload.get("response"), dict):
            raise OsintError(
                f"{source}: unexpected response (missing response object).",
                reason="bad_upstream_response",
            )
        response = payload["response"]
        docs = response.get("docs")
        if not isinstance(docs, list):
            raise OsintError(
                f"{source}: unexpected response (missing response.docs list).",
                reason="bad_upstream_response",
            )
        rows: list[dict[str, Any]] = []
        for raw in docs:
            if not isinstance(raw, dict):
                continue
            identifier = _clean(raw.get("identifier"))
            if not identifier:
                continue
            rows.append(
                {
                    "identifier": identifier,
                    "title": _clean_title(raw.get("title")) or identifier,
                    "description": _clip(_strip_html(raw.get("description")), 500) or None,
                    "year": _clean(raw.get("year")),
                    "mediatype": _clean(raw.get("mediatype")),
                    "url": f"https://archive.org/details/{identifier}",
                }
            )
        total = response.get("numFound")
        return rows, total if isinstance(total, int) else None

    def archive(
        self,
        query: Any,
        *,
        mode: Any = "cdx",
        limit: Any = DEFAULT_LIMIT,
        from_year: Any = None,
        to_year: Any = None,
        timestamp: Any = None,
    ) -> dict[str, Any]:
        requested = self._validate_choice(
            mode, ALLOWED_ARCHIVE_MODES, "cdx", reason="invalid_mode", field="mode"
        )
        lim = self._validate_limit(limit, DEFAULT_LIMIT, MAX_LIMIT)
        from_y = self._validate_year(from_year, "from_year")
        to_y = self._validate_year(to_year, "to_year")
        if from_y is not None and to_y is not None and from_y > to_y:
            raise OsintError("from_year must not be after to_year.", reason="invalid_year")

        warnings: list[dict[str, Any]] = []
        if requested == "ia":
            if from_y is not None or to_y is not None or timestamp:
                warnings.append({"message": "from_year/to_year/timestamp are ignored for ia mode."})
            text = self._validate_query(query, max_len=MAX_QUERY_LENGTH)
            rows, total = self._archive_ia(text, lim)
            return {
                "ok": True,
                "fetched_at": iso_utc(self._clock()),
                "source": "Internet Archive advancedsearch",
                "mode": requested,
                "query": text,
                "limit": lim,
                "count": len(rows),
                "total": total,
                "documents": rows,
                "warnings": warnings,
                "note": "Internet Archive advancedsearch (fl[] identifier/title/description/year/mediatype, page 1).",
                "caveats": list(CAVEATS),
            }

        urlish = self._validate_urlish(query)
        if requested == "cdx":
            if timestamp:
                warnings.append({"message": "timestamp is ignored for cdx mode."})
            captures = self._archive_cdx(urlish, lim, from_y, to_y)
            return {
                "ok": True,
                "fetched_at": iso_utc(self._clock()),
                "source": "Wayback CDX API",
                "mode": requested,
                "query": urlish,
                "limit": lim,
                "from_year": from_y,
                "to_year": to_y,
                "count": len(captures),
                "total": None,
                "captures": captures,
                "warnings": warnings,
                "note": (
                    "Wayback CDX capture list (output=json). CDX could not be verified live "
                    "on 2027-01-02 (timeouts); response handling follows the documented "
                    "header-row JSON shape and is covered by offline fixtures."
                ),
                "caveats": list(CAVEATS),
            }

        # availability
        if from_y is not None or to_y is not None:
            warnings.append({"message": "from_year/to_year are ignored for availability mode."})
        ts_text: str | None = None
        if timestamp:
            ts_text = str(timestamp).strip()
            if not re.fullmatch(r"[0-9]{4,14}", ts_text):
                raise OsintError(
                    "timestamp must be 4-14 digits (YYYYMMDDhhmmss style).",
                    reason="invalid_timestamp",
                )
        snapshot = self._archive_availability(urlish, ts_text)
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "Wayback availability API",
            "mode": requested,
            "query": urlish,
            "timestamp": ts_text,
            "count": 1 if snapshot else 0,
            "snapshot": snapshot,
            "warnings": warnings,
            "note": "Nearest Wayback snapshot to the requested URL (and optional timestamp), if any.",
            "caveats": list(CAVEATS),
        }

    # -- github ------------------------------------------------------------------------

    def _github_headers(self) -> tuple[dict[str, str], bool]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        token, _src = self._secret_for("github")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers, bool(token)

    def github(
        self,
        query: Any,
        *,
        mode: Any = "repositories",
        limit: Any = DEFAULT_LIMIT,
        sort: Any = DEFAULT_GITHUB_SORT,
        language: Any = None,
    ) -> dict[str, Any]:
        text = self._validate_query(query, max_len=MAX_QUERY_LENGTH)
        requested_mode = self._validate_choice(
            mode, ALLOWED_GITHUB_MODES, "repositories", reason="invalid_mode", field="mode"
        )
        requested_sort = self._validate_choice(
            sort, ALLOWED_GITHUB_SORTS, DEFAULT_GITHUB_SORT, reason="invalid_sort", field="sort"
        )
        lim = self._validate_limit(limit, DEFAULT_LIMIT, MAX_LIMIT)
        lang = _clean(language)
        if lang is not None and not re.fullmatch(r"[A-Za-z0-9+#._-]{1,30}", lang):
            raise OsintError(
                "language must be a GitHub language name token (letters, digits, + # . _ -).",
                reason="invalid_language",
            )
        effective_query = f"{text} language:{lang}" if lang else text

        headers, token_configured = self._github_headers()
        source = "GitHub API"
        if requested_mode == "repositories":
            params = {"q": effective_query, "per_page": str(lim)}
            if requested_sort != "best-match":
                params["sort"] = requested_sort
                params["order"] = "desc"
            url = f"{GITHUB_API_BASE}/search/repositories?{urllib.parse.urlencode(params)}"
        else:
            params = {"q": effective_query, "per_page": str(lim)}
            url = f"{GITHUB_API_BASE}/search/code?{urllib.parse.urlencode(params)}"

        payload = self._fetch_json(source, url, headers=headers)
        if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
            message = ""
            if isinstance(payload, dict):
                message = _clean(payload.get("message")) or ""
            raise OsintError(
                f"{source}: {message or 'unexpected response (missing items list)'}.",
                reason="bad_upstream_response",
            )

        results: list[dict[str, Any]] = []
        if requested_mode == "repositories":
            for raw in payload["items"]:
                if not isinstance(raw, dict):
                    continue
                url_text = _valid_http_url(raw.get("html_url"))
                if not url_text:
                    continue
                owner = raw.get("owner")
                owner_login = _clean(owner.get("login")) if isinstance(owner, dict) else None
                stars = raw.get("stargazers_count")
                forks = raw.get("forks_count")
                results.append(
                    {
                        "full_name": _clean(raw.get("full_name")),
                        "name": _clean(raw.get("name")),
                        "url": url_text,
                        "description": _clip(raw.get("description"), 500) or None,
                        "stars": stars if isinstance(stars, int) else None,
                        "forks": forks if isinstance(forks, int) else None,
                        "language": _clean(raw.get("language")),
                        "updated_at": _clean(raw.get("updated_at")),
                        "owner": owner_login,
                    }
                )
        else:
            for raw in payload["items"]:
                if not isinstance(raw, dict):
                    continue
                url_text = _valid_http_url(raw.get("html_url"))
                if not url_text:
                    continue
                repo = raw.get("repository")
                repo_full = _clean(repo.get("full_name")) if isinstance(repo, dict) else None
                fragments: list[str] = []
                text_matches = raw.get("text_matches")
                if isinstance(text_matches, list):
                    for match in text_matches[:3]:
                        if isinstance(match, dict):
                            frag = _clip(_strip_html(match.get("fragment")), 300)
                            if frag:
                                fragments.append(frag)
                results.append(
                    {
                        "name": _clean(raw.get("name")),
                        "path": _clean(raw.get("path")),
                        "url": url_text,
                        "repository": repo_full,
                        "fragments": fragments,
                    }
                )

        total = payload.get("total_count")
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "GitHub API",
            "mode": requested_mode,
            "query": text,
            "effective_query": effective_query,
            "language": lang,
            "sort": requested_sort if requested_mode == "repositories" else None,
            "limit": lim,
            "count": len(results),
            "total_count": total if isinstance(total, int) else None,
            "incomplete_results": bool(payload.get("incomplete_results")),
            "token_configured": token_configured,
            "results": results,
            "note": (
                "Repository search works unauthenticated (tightly rate-limited). Code search "
                "requires authentication: without github_token/GITHUB_TOKEN GitHub answers "
                "HTTP 401, surfaced here as an auth error."
            ),
            "caveats": list(CAVEATS),
        }

    # -- deep dossier -------------------------------------------------------------------

    def deep(
        self,
        query: Any,
        *,
        limit: Any = DEEP_DEFAULT_LIMIT,
        depth: Any = 1,
    ) -> dict[str, Any]:
        text = self._validate_query(query, max_len=MAX_QUERY_LENGTH)
        lim = self._validate_limit(limit, DEEP_DEFAULT_LIMIT, DEEP_MAX_LIMIT)
        dep = self._validate_depth(depth)

        sections: dict[str, Any] = {}
        errors: list[dict[str, Any]] = []
        sources: list[dict[str, Any]] = []

        attempts: list[tuple[str, Callable[[], dict[str, Any]]]] = [
            ("wiki", lambda: self.wiki(text, limit=lim, depth=dep)),
            ("news", lambda: self.news(text, source="auto", limit=lim, timespan=DEFAULT_TIMESPAN)),
            ("web", lambda: self.search(text, provider="auto", limit=lim)),
            ("govdata", lambda: self.govdata(text, portal="auto", limit=lim)),
        ]
        for section_name, attempt in attempts:
            try:
                result = attempt()
            except OsintError as exc:
                sections[section_name] = None
                errors.append(
                    {"section": section_name, "reason": exc.reason,
                     "message": self._redact_all(str(exc))}
                )
                continue
            except Exception as exc:  # noqa: BLE001 - per-section boundary for the dossier
                sections[section_name] = None
                errors.append(
                    {"section": section_name, "reason": "error",
                     "message": self._redact_all(f"{section_name} failed ({type(exc).__name__}).")}
                )
                continue
            sections[section_name] = result
            count_key = {
                "wiki": "count",
                "news": "count",
                "web": "count",
                "govdata": "count",
            }[section_name]
            sources.append(
                {
                    "section": section_name,
                    "source": result.get("source"),
                    "fetched_at": result.get("fetched_at"),
                    "count": result.get(count_key),
                }
            )

        if not sources:
            first = errors[0] if errors else {"message": "all sources failed", "reason": "error"}
            detail = "; ".join(
                f"{e.get('section')} ({e.get('reason')}): {e.get('message')}" for e in errors
            )
            raise OsintError(
                f"OSINT deep dossier failed for every source. {detail or first['message']}",
                reason="all_sources_failed",
            )

        def _count(section: str) -> Any:
            value = sections.get(section)
            return value.get("count") if isinstance(value, dict) else None

        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "OSINT deep dossier (Wikipedia/Wikidata + GDELT/Google News + web search + govdata)",
            "query": text,
            "limit_per_section": lim,
            "depth": dep,
            "partial": bool(errors),
            "errors": errors,
            "sections": sections,
            "counts": {
                "wiki_results": _count("wiki"),
                "news_articles": _count("news"),
                "web_results": _count("web"),
                "gov_datasets": _count("govdata"),
            },
            "sources": sources,
            "note": (
                "Evidence bundle only: each section is the live result of its own tool. "
                "A failed or empty section is reported in errors/counts, never filled in."
            ),
            "caveats": list(CAVEATS),
        }

    # -- status ---------------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        brave_value, brave_source = self._secret_for("brave")
        tavily_value, tavily_source = self._secret_for("tavily")
        github_value, github_source = self._secret_for("github")
        return {
            "ok": True,
            "plugin": "osint-desk",
            "version": VERSION,
            "checked_at": iso_utc(self._clock()),
            "source": "OSINT desk (multi-source)",
            "verified": True,
            "verified_at": VERIFIED_AT,
            "timeout_seconds": self._timeout(),
            "uses_sdk_http": self.uses_sdk_http,
            "sources": {
                "duckduckgo_lite": {
                    "configured": True,
                    "key_required": False,
                    "key_source": None,
                    "host": "lite.duckduckgo.com",
                    "endpoint": DDG_LITE_URL,
                    "verified": True,
                    "verification": "GET lite.duckduckgo.com/lite/?q=... returned HTTP 200 HTML on 2027-01-02; result-link/result-snippet structure inspected live. Some egress IPs receive a 202 anomaly challenge (no result-link rows) — the Bing HTML fallback then runs automatically in auto mode.",
                },
                "bing": {
                    "configured": True,
                    "key_required": False,
                    "key_source": None,
                    "host": "www.bing.com",
                    "endpoint": "https://www.bing.com/search",
                    "verified": True,
                    "verification": "GET www.bing.com/search?q=... returned HTTP 200 HTML with b_algo blocks on 2027-01-02 from an egress where DuckDuckGo served its anomaly challenge; used as the automatic keyless fallback when DuckDuckGo yields no rows.",
                },
                "brave": {
                    "configured": bool(brave_value),
                    "key_required": True,
                    "key_source": brave_source,
                    "setting": "brave_api_key",
                    "env_var": "BRAVE_API_KEY",
                    "host": "api.search.brave.com",
                    "endpoint": BRAVE_WEB_URL,
                    "verified": False,
                    "verification": "Unauthenticated probe on 2027-01-02 returned HTTP 422 VALIDATION (missing x-subscription-token header); no live keyed query was available, so the 200 shape follows Brave's documented web results and is tested offline.",
                },
                "tavily": {
                    "configured": bool(tavily_value),
                    "key_required": True,
                    "key_source": tavily_source,
                    "setting": "tavily_api_key",
                    "env_var": "TAVILY_API_KEY",
                    "host": "api.tavily.com",
                    "endpoint": TAVILY_URL,
                    "verified": False,
                    "verification": "Unauthenticated POST probe on 2027-01-02 returned HTTP 401 'Unauthorized: missing or invalid API key.'; no live keyed query was available, so the 200 shape follows Tavily's documented results and is tested offline.",
                },
                "gdelt": {
                    "configured": True,
                    "key_required": False,
                    "key_source": None,
                    "host": "api.gdeltproject.org",
                    "endpoint": GDELT_DOC_URL,
                    "verified": True,
                    "verification": "DOC 2.0 artlist shape live-verified by gdelt-desk on 2027-01-02; this plugin's own probes that day repeatedly received HTTP 429 (shared-egress rate limit, one request per 5 seconds), so treat live GDELT calls as rate-limit prone.",
                },
                "google_news_rss": {
                    "configured": True,
                    "key_required": False,
                    "key_source": None,
                    "host": "news.google.com",
                    "endpoint": GOOGLE_NEWS_RSS_URL,
                    "verified": True,
                    "verification": "GET news.google.com/rss/search?q=...&hl=en-US&gl=US&ceid=US:en returned HTTP 200 RSS on 2027-01-02 with channel/item title/link/pubDate/description/source.",
                },
                "wikipedia": {
                    "configured": True,
                    "key_required": False,
                    "key_source": None,
                    "host": "en.wikipedia.org",
                    "endpoint": WIKI_API_URL,
                    "verified": True,
                    "verification": "Wikipedia API list=search and prop=extracts|pageprops returned HTTP 200 JSON on 2027-01-02 (including pageprops.wikibase_item).",
                },
                "wikidata": {
                    "configured": True,
                    "key_required": False,
                    "key_source": None,
                    "host": "www.wikidata.org",
                    "endpoint": WIKIDATA_API_URL,
                    "entitydata_prefix": WIKIDATA_ENTITYDATA_PREFIX,
                    "verified": True,
                    "verification": "wbsearchentities and Special:EntityData/<QID>.json returned HTTP 200 JSON on 2027-01-02.",
                },
                "canada_ckan": {
                    "configured": True,
                    "key_required": False,
                    "key_source": None,
                    "host": "open.canada.ca",
                    "endpoint": f"{CANADA_CKAN_BASE}/package_search",
                    "verified": True,
                    "verification": "CKAN package_search and package_show returned HTTP 200 success=true JSON on 2027-01-02.",
                },
                "us_catalog": {
                    "configured": True,
                    "key_required": False,
                    "key_source": None,
                    "host": "catalog.data.gov",
                    "endpoint": US_CATALOG_SEARCH_URL,
                    "ckan_endpoint": "https://catalog.data.gov/api/3/action/package_search",
                    "verified": True,
                    "verification": "The legacy CKAN endpoint returned HTTP 404 'Not Found' on 2027-01-02 (retired); the replacement GET /search?_format=json&q=...&per_page=... returned HTTP 200 JSON with results[] that day and is what osint_govdata uses for the us portal.",
                },
                "wayback_availability": {
                    "configured": True,
                    "key_required": False,
                    "key_source": None,
                    "host": "archive.org",
                    "endpoint": WAYBACK_AVAILABLE_URL,
                    "verified": True,
                    "verification": "GET archive.org/wayback/available?url=example.com returned HTTP 200 archived_snapshots.closest on 2027-01-02.",
                },
                "wayback_cdx": {
                    "configured": True,
                    "key_required": False,
                    "key_source": None,
                    "host": "web.archive.org",
                    "endpoint": WAYBACK_CDX_URL,
                    "verified": False,
                    "verification": "CDX requests timed out on 2027-01-02 (two attempts, up to 40s); implemented from the documented output=json header-row shape and tested offline only. Do not treat CDX as live-verified.",
                },
                "internet_archive": {
                    "configured": True,
                    "key_required": False,
                    "key_source": None,
                    "host": "archive.org",
                    "endpoint": IA_ADVANCEDSEARCH_URL,
                    "verified": True,
                    "verification": "GET archive.org/advancedsearch.php?q=...&fl[]=identifier&output=json returned HTTP 200 response.docs/numFound on 2027-01-02.",
                },
                "github": {
                    "configured": bool(github_value),
                    "key_required": False,
                    "key_source": github_source,
                    "setting": "github_token",
                    "env_var": "GITHUB_TOKEN",
                    "host": "api.github.com",
                    "endpoint": f"{GITHUB_API_BASE}/search/repositories",
                    "verified": True,
                    "verification": "Unauthenticated repository search returned HTTP 200 total_count/items on 2027-01-02. Code search without a token returned HTTP 401 'Requires authentication' (verified); authenticated code-search 200 shape is tested offline only.",
                },
            },
            "allowed_hosts": sorted(ALLOWED_HOSTS),
            "limits": {
                "search": {"default": DEFAULT_LIMIT, "max": MAX_LIMIT,
                           "providers": list(ALLOWED_SEARCH_PROVIDERS)},
                "news": {"default": DEFAULT_LIMIT, "max": MAX_LIMIT,
                         "sources": list(ALLOWED_NEWS_SOURCES), "timespans": list(ALLOWED_TIMESPANS),
                         "default_timespan": DEFAULT_TIMESPAN},
                "wiki": {"default": WIKI_DEFAULT_LIMIT, "max": WIKI_MAX_LIMIT,
                         "max_depth": MAX_DEPTH, "max_related_per_entity": MAX_RELATED_PER_ENTITY,
                         "max_entities": MAX_WIKI_ENTITIES},
                "govdata": {"default": DEFAULT_LIMIT, "max": MAX_LIMIT,
                            "portals": list(ALLOWED_GOV_PORTALS)},
                "archive": {"default": DEFAULT_LIMIT, "max": MAX_LIMIT,
                            "modes": list(ALLOWED_ARCHIVE_MODES)},
                "github": {"default": DEFAULT_LIMIT, "max": MAX_LIMIT,
                           "modes": list(ALLOWED_GITHUB_MODES), "sorts": list(ALLOWED_GITHUB_SORTS)},
                "deep": {"default": DEEP_DEFAULT_LIMIT, "max": DEEP_MAX_LIMIT,
                         "max_depth": MAX_DEPTH},
            },
            "settings": {
                "request_timeout_seconds": self._timeout(),
                "brave_api_key_configured": bool(brave_value),
                "tavily_api_key_configured": bool(tavily_value),
                "github_token_configured": bool(github_value),
            },
            "settings_errors": self._settings_errors(),
            "caveats": list(CAVEATS),
            "notes": [
                "No network request is made by osint_status; every other tool fetches live from its fixed HTTPS host(s) only.",
                "Transport: services.http (HttpService) when available after an allow-list check, otherwise a guarded urllib fallback; tests inject a fetcher. No API keys are ever included in output.",
                "US govdata intentionally does not call the retired catalog.data.gov CKAN API (HTTP 404 verified 2027-01-02); it uses the replacement JSON search endpoint documented in the us_catalog source entry.",
            ],
        }

