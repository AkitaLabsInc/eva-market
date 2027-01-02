"""Core service for the court-desk plugin.

U.S. court records through the CourtListener REST API v4 (Free Law Project):

- ``GET /api/rest/v4/search/`` — case-law opinion search (``type=o``, default)
  and RECAP/PACER docket search (``type=r``). Requires an API token.
- ``GET /api/rest/v4/clusters/{id}/`` — opinion-cluster metadata (case name,
  citations, judges, syllabus, sub-opinion links). Requires a token.
- ``GET /api/rest/v4/opinions/{id}/`` — opinion text (``html_with_citations``
  preferred, then ``plain_text``/``html``). Requires a token.
- ``GET /api/rest/v4/dockets/{id}/`` — docket metadata (court, docket number,
  dates, linked clusters). Requires a token.
- ``GET /api/rest/v4/courts/`` and ``/api/rest/v4/courts/{id}/`` — court
  registry; keyless (verified live).

Live probes on 2027-01-02: the API root and ``/courts/`` answer HTTP 200
without credentials; ``/search/``, ``/opinions/{id}/``, ``/dockets/{id}/`` and
``/clusters/{id}/`` answer HTTP 401 ``Authentication credentials were not
provided.`` Docs (https://www.courtlistener.com/help/api/rest/search, now
served from wiki.free.law) document ``Authorization: Token <token>`` and a
default authenticated throttle of 5 requests/minute, 50/hour and 125/day;
keyless ``/courts/`` probes from this host hit the same 5/min throttle.

Production uses only the Python standard library (urllib) with HTTPS-only
requests, a descriptive User-Agent, a per-request timeout and a response size
cap. The optional token comes from the ``courtlistener_api_key`` setting or the
COURTLISTENER_API_KEY environment variable, is sent only to
www.courtlistener.com in the Authorization header, and is never logged or
echoed. No telemetry, subprocesses, extra dependencies or disk writes.
"""

from __future__ import annotations

import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from typing import Any, Mapping

from hermes_sdk import Services

PLUGIN_NAME = "court-desk"
VERSION = "0.1.0"
TOOLSET = "court-desk"
VERIFIED_ON = "2027-01-02"
API_NAME = "CourtListener"

DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 60
MAX_BODY_BYTES = 4 * 1024 * 1024
USER_AGENT = (
    "Eva Court Desk/0.1 (+https://github.com/AkitaLabsInc/eva-market) "
    "(contact@example.invalid)"
)
ATTRIBUTION = (
    "Source: CourtListener REST API v4 (Free Law Project, "
    "https://www.courtlistener.com/) — U.S. court opinions and PACER/RECAP "
    "dockets. Cite CourtListener and the case URL. Not legal advice; verify "
    "against official court records."
)

KEY_SETTING = "courtlistener_api_key"
KEY_ENV = "COURTLISTENER_API_KEY"
TOKEN_URL = "https://www.courtlistener.com/profile/api-token/"

DEFAULT_LIMIT = 10
MAX_LIMIT = 20
DEFAULT_COURTS_LIMIT = 10
MAX_COURTS_LIMIT = 20
COURTS_PER_PAGE = 20
MAX_QUERY_CHARS = 300
MAX_COURTS_QUERY_CHARS = 100
MAX_PAGE = 200
DEFAULT_PAGE = 1
TEXT_EXCERPT_CHARS = 3000
SUMMARY_SHORT_CHARS = 300
MAX_SYLLABUS_CHARS = 1200

DEFAULT_ORDER_BY = "dateFiled desc"
ORDER_BY_CHOICES = {
    "relevance": "score desc",
    "score": "score desc",
    "score desc": "score desc",
    "newest": "dateFiled desc",
    "date": "dateFiled desc",
    "datefiled desc": "dateFiled desc",
    "date desc": "dateFiled desc",
    "oldest": "dateFiled asc",
    "datefiled asc": "dateFiled asc",
    "date asc": "dateFiled asc",
}

SEARCH_TYPES = {
    "opinions": "opinions",
    "opinion": "opinions",
    "o": "opinions",
    "dockets": "dockets",
    "docket": "dockets",
    "r": "dockets",
}

DETAIL_KINDS = {
    "opinion": "opinion",
    "opinions": "opinion",
    "cluster": "opinion",
    "clusters": "opinion",
    "o": "opinion",
    "docket": "docket",
    "dockets": "docket",
    "d": "docket",
    "r": "docket",
}

JURISDICTIONS = {
    "F": "Federal Appellate",
    "FD": "Federal District",
    "FB": "Federal Bankruptcy",
    "FBP": "Federal Bankruptcy Panel",
    "FS": "Federal Special",
    "S": "State Supreme",
    "SA": "State Appellate",
    "ST": "State Trial",
    "SS": "State Special",
    "TRS": "Tribal Supreme",
    "TRA": "Tribal Appellate",
    "TRT": "Tribal Trial",
    "TRX": "Tribal Special",
    "TS": "Territory Supreme",
    "TA": "Territory Appellate",
    "TT": "Territory Trial",
    "TSP": "Territory Special",
    "SAG": "State Attorney General",
    "MA": "Military Appellate",
    "MT": "Military Trial",
    "C": "Committee",
    "I": "International",
    "T": "Testing",
}

# ── endpoints ──────────────────────────────────────────────────────────────────

API_ROOT = "https://www.courtlistener.com/api/rest/v4"
SEARCH_URL = f"{API_ROOT}/search/"
COURTS_URL = f"{API_ROOT}/courts/"
CLUSTERS_URL = f"{API_ROOT}/clusters/"
OPINIONS_URL = f"{API_ROOT}/opinions/"
DOCKETS_URL = f"{API_ROOT}/dockets/"
SITE_ROOT = "https://www.courtlistener.com"
API_DOCS_URL = "https://www.courtlistener.com/help/api/rest/search"
REST_DOCS_URL = "https://www.courtlistener.com/help/api/rest/v4/"
COVERAGE_URL = "https://www.courtlistener.com/help/coverage/"

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_COURT_ID_RE = re.compile(r"^[a-z0-9]{1,32}$")
_ID_URL_RE = re.compile(r"/(?:opinions|dockets|clusters)/(\d+)/?$")
_COURT_URL_RE = re.compile(r"/courts/([a-z0-9]{1,32})/?$")
_BLOCK_TAG_RE = re.compile(r"<(?:br|/p|/div|/li|/h[1-6]|/tr|/blockquote)[^>]*>", re.I)
_TAG_RE = re.compile(r"<[^>]+>")

OPINION_TEXT_FIELDS = (
    "html_with_citations",
    "plain_text",
    "html",
    "html_lawbox",
    "html_columbia",
    "html_anon_2020",
    "xml_harvard",
    "xml_scan",
)


class CourtDeskError(RuntimeError):
    """One CourtListener request or input that could not be answered."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        status: int | None = None,
        payload: Any = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status
        self.payload = payload
        self.retry_after = retry_after


# ── settings and small helpers ─────────────────────────────────────────────────


def _setting(services: Services, key: str, default: Any = None) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def timeout_seconds(services: Services) -> int:
    raw = _setting(services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_SECONDS
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value))


def _api_key_info(services: Services) -> tuple[str, str]:
    """Return ``(token, source)``; the token itself is never returned in output."""
    setting = str(_setting(services, KEY_SETTING, "") or "").strip()
    if setting:
        return setting, "settings"
    try:
        env = str(os.environ.get(KEY_ENV) or "").strip()
    except Exception:
        env = ""
    if env:
        return env, "env"
    return "", "none"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clip(value: Any, limit: int = 500) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _safe_url(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text or len(text) > 700:
        return None
    if not text.lower().startswith(("http://", "https://")):
        return None
    return text


def _abs_url(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.lower().startswith(("http://", "https://")):
        return _safe_url(text)
    if text.startswith("/"):
        return _safe_url(SITE_ROOT + text)
    return None


def _date_text(value: Any) -> str | None:
    text = _text(value)
    if not text:
        return None
    match = re.match(r"^(\d{4}-\d{2}-\d{2})", text)
    return match.group(1) if match else _clip(text, 40)


def _strip_html(value: Any) -> str:
    if value is None:
        return ""
    text = str(value)
    if "<" in text or "&" in text:
        text = _BLOCK_TAG_RE.sub(" ", text)
        text = _TAG_RE.sub("", text)
        text = html.unescape(text)
    return " ".join(text.split())


def _excerpt(text: str, limit: int = TEXT_EXCERPT_CHARS) -> tuple[str | None, bool]:
    if not text:
        return None, False
    if len(text) <= limit:
        return text, False
    return text[: limit - 1].rstrip() + "…", True


def redact(text: Any, *keys: str) -> str:
    """Remove secret values (raw and URL-encoded) from a message."""
    out = str(text)
    for key in keys:
        if not key:
            continue
        out = out.replace(key, "[redacted]")
        encoded = urllib.parse.quote(key, safe="")
        if encoded != key:
            out = out.replace(encoded, "[redacted]")
    return out


def _numeric_id_from_url(value: Any) -> int | None:
    text = str(value or "").strip()
    if not text:
        return None
    match = _ID_URL_RE.search(text)
    return int(match.group(1)) if match else None


def _court_slug_from_url(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    match = _COURT_URL_RE.search(text)
    return match.group(1) if match else None


def _citation_text(item: Any) -> str | None:
    if isinstance(item, Mapping):
        volume = _text(item.get("volume"))
        reporter = _text(item.get("reporter"))
        page = _text(item.get("page"))
        if volume and reporter and page:
            return " ".join((volume, reporter, page))
        return _text(item.get("cite")) or _text(item.get("citation"))
    return _text(item)


def _citations(value: Any) -> list[str]:
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else [value]
    seen: list[str] = []
    for item in items:
        text = _citation_text(item)
        if text and text not in seen:
            seen.append(text)
    return seen


# ── HTTP ───────────────────────────────────────────────────────────────────────


def _error_message(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    try:
        data = json.loads(text)
    except Exception:
        data = None
    if isinstance(data, dict):
        for key in ("detail", "message", "error", "msg"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value, 300)
            if isinstance(value, (dict, list)) and value:
                try:
                    return _clip(json.dumps(value, ensure_ascii=False), 300)
                except Exception:
                    return _clip(str(value), 300)
        parts: list[str] = []
        for field, value in data.items():
            if field == "unknown_params" and isinstance(value, list):
                parts.append("unknown_params: " + ", ".join(str(v) for v in value))
            elif isinstance(value, list):
                parts.append(f"{field}: " + ", ".join(str(v) for v in value))
            elif isinstance(value, str):
                parts.append(f"{field}: {value}")
        if parts:
            return _clip("; ".join(parts), 300)
    if text.startswith("<"):
        match = re.search(r"<title[^>]*>(.*?)</title>", text, flags=re.S | re.I)
        if match:
            title = " ".join(re.sub(r"<[^>]+>", " ", match.group(1)).split())
            if title:
                return _clip(title, 300)
        return _clip(re.sub(r"<[^>]+>", " ", text), 300)
    return _clip(text, 300)


def _json_or_none(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw[:262144].decode("utf-8", "replace"))
    except Exception:
        return None


def fetch_json(
    method: str,
    url: str,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    headers: Mapping[str, str] | None = None,
    api_name: str = API_NAME,
    secret: str = "",
) -> Any:
    """Send one HTTPS request and return parsed JSON, or raise :class:`CourtDeskError`."""
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise CourtDeskError(
            f"Refusing a request that is not HTTPS ({api_name}).",
            reason="invalid_url",
        )
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
    request = urllib.request.Request(
        url, headers=request_headers, method=method.upper()
    )
    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        try:
            error_raw = exc.read(262144)
        except Exception:
            error_raw = b""
        status = int(exc.code)
        detail = redact(
            _error_message(error_raw)
            or str(getattr(exc, "reason", "") or "request failed"),
            secret,
        )
        retry_after: int | None = None
        try:
            header = exc.headers.get("Retry-After") if exc.headers else None
            if header is not None and str(header).strip().isdigit():
                retry_after = int(str(header).strip())
        except Exception:
            retry_after = None
        if status in (401, 403):
            reason = "auth_required"
        elif status == 404:
            reason = "not_found"
        elif status == 429:
            reason = "rate_limited"
        else:
            reason = "http_error"
        message = f"{api_name} request failed (HTTP {status}): {detail}"
        if status == 429 and retry_after is not None:
            message += f" (retry after {retry_after}s)"
        raise CourtDeskError(
            message,
            reason=reason,
            status=status,
            payload=_json_or_none(error_raw),
            retry_after=retry_after,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = redact(
            str(getattr(exc, "reason", exc) or type(exc).__name__), secret
        )
        raise CourtDeskError(
            f"{api_name} request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise CourtDeskError(
            f"{api_name} response exceeded the size cap.",
            reason="response_too_large",
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CourtDeskError(
            f"{api_name} returned invalid JSON.", reason="invalid_response"
        ) from exc


# ── validation ─────────────────────────────────────────────────────────────────


def _clean_query(value: Any) -> str:
    if value is None:
        raise CourtDeskError("query must not be empty.", reason="invalid_query")
    text = " ".join(str(value).split())
    if not text:
        raise CourtDeskError("query must not be empty.", reason="invalid_query")
    if len(text) > MAX_QUERY_CHARS:
        raise CourtDeskError(
            f"query must be {MAX_QUERY_CHARS} characters or fewer.",
            reason="invalid_query",
        )
    return text


def _clean_courts_query(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    if not text:
        return None
    if len(text) > MAX_COURTS_QUERY_CHARS:
        raise CourtDeskError(
            f"query must be {MAX_COURTS_QUERY_CHARS} characters or fewer.",
            reason="invalid_query",
        )
    return text


def _clean_type(value: Any) -> str:
    text = str(value if value is not None else "opinions").strip().lower()
    if text not in SEARCH_TYPES:
        raise CourtDeskError(
            "type must be 'opinions' (case law, default) or 'dockets' "
            "(PACER/RECAP dockets).",
            reason="invalid_type",
        )
    return SEARCH_TYPES[text]


def _clean_kind(value: Any) -> str:
    text = str(value if value is not None else "opinion").strip().lower()
    if text not in DETAIL_KINDS:
        raise CourtDeskError(
            "kind must be 'opinion' (an opinion-cluster id, default) or "
            "'docket' (a docket id).",
            reason="invalid_kind",
        )
    return DETAIL_KINDS[text]


def _clean_court_id(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    if not _COURT_ID_RE.match(text):
        raise CourtDeskError(
            "court must be a CourtListener court id (lowercase letters and "
            "digits, e.g. 'scotus', 'ca9', 'nysd'); find ids with court_courts.",
            reason="invalid_court",
        )
    return text


def _clean_date(value: Any, name: str) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if not _DATE_RE.match(text):
        raise CourtDeskError(
            f"{name} must be a date in YYYY-MM-DD format (e.g. 2024-01-31).",
            reason="invalid_date",
        )
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise CourtDeskError(
            f"{name} must be a valid calendar date in YYYY-MM-DD format.",
            reason="invalid_date",
        ) from exc
    return text


def _clean_order_by(value: Any) -> str:
    if value is None:
        return DEFAULT_ORDER_BY
    text = " ".join(str(value).split()).lower()
    if not text:
        return DEFAULT_ORDER_BY
    if text not in ORDER_BY_CHOICES:
        raise CourtDeskError(
            "order_by must be one of: relevance, newest (default), oldest.",
            reason="invalid_order_by",
        )
    return ORDER_BY_CHOICES[text]


def _clean_limit(value: Any, *, default: int = DEFAULT_LIMIT, maximum: int = MAX_LIMIT) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise CourtDeskError(
            f"limit must be an integer between 1 and {maximum}.",
            reason="invalid_limit",
        )
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise CourtDeskError(
            f"limit must be an integer between 1 and {maximum}.",
            reason="invalid_limit",
        ) from exc
    if number < 1 or number > maximum:
        raise CourtDeskError(
            f"limit must be between 1 and {maximum}.",
            reason="invalid_limit",
        )
    return number


def _clean_page(value: Any) -> int:
    if value is None:
        return DEFAULT_PAGE
    if isinstance(value, bool):
        raise CourtDeskError(
            f"page must be an integer between 1 and {MAX_PAGE}.",
            reason="invalid_page",
        )
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise CourtDeskError(
            f"page must be an integer between 1 and {MAX_PAGE}.",
            reason="invalid_page",
        ) from exc
    if number < 1 or number > MAX_PAGE:
        raise CourtDeskError(
            f"page must be between 1 and {MAX_PAGE}.",
            reason="invalid_page",
        )
    return number


def _clean_jurisdiction(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().upper()
    if not text:
        return None
    if text not in JURISDICTIONS:
        raise CourtDeskError(
            "jurisdiction must be one of: "
            + ", ".join(f"{code} ({label})" for code, label in JURISDICTIONS.items())
            + ".",
            reason="invalid_jurisdiction",
        )
    return text


def _clean_id(value: Any) -> int:
    if isinstance(value, bool):
        raise CourtDeskError(
            "id must be a positive integer CourtListener id.", reason="invalid_id"
        )
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise CourtDeskError(
            "id must be a positive integer CourtListener id.",
            reason="invalid_id",
        ) from exc
    if number < 1:
        raise CourtDeskError(
            "id must be a positive integer CourtListener id.", reason="invalid_id"
        )
    return number


# ── auth helpers ───────────────────────────────────────────────────────────────


def _auth_headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Token {key}"}


def _token_missing_error() -> CourtDeskError:
    return CourtDeskError(
        "CourtListener API token not configured: set "
        f"{KEY_SETTING} in plugin settings or {KEY_ENV} in the environment "
        f"(create a free token at {TOKEN_URL}). court_status and court_courts "
        "work without a token; court_search and court_detail require one.",
        reason="auth_required",
    )


def _require_key(services: Services) -> str:
    key, _source = _api_key_info(services)
    if not key:
        raise _token_missing_error()
    return key


def _token_rejected(exc: CourtDeskError) -> CourtDeskError:
    return CourtDeskError(
        f"{exc} CourtListener rejected the API token: check {KEY_SETTING} / "
        f"{KEY_ENV} (tokens are shown at {TOKEN_URL}; remove the token if you "
        "only need the keyless courts registry).",
        reason="auth_required",
        status=exc.status,
        payload=exc.payload,
    )


def _raise_for(exc: CourtDeskError, *, ident: int, kind: str) -> None:
    if exc.reason == "auth_required":
        raise _token_rejected(exc) from exc
    if exc.reason == "not_found":
        if kind == "opinion":
            message = (
                f"No opinion cluster found for id {ident}. kind='opinion' expects "
                "a cluster id — the id returned by court_search for type=opinions "
                "and the id used in CourtListener /opinion/<id>/ URLs — not an "
                "individual opinion id."
            )
        else:
            message = (
                f"No docket found for id {ident}. kind='docket' expects a docket "
                "id — the id returned by court_search for type=dockets."
            )
        raise CourtDeskError(message, reason="not_found", status=exc.status) from exc
    raise exc


# ── status ─────────────────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    timeout = timeout_seconds(services)
    key, source = _api_key_info(services)
    return {
        "ok": True,
        "plugin": PLUGIN_NAME,
        "version": VERSION,
        "toolset": TOOLSET,
        "tools": ["court_status", "court_search", "court_detail", "court_courts"],
        "verified_on": VERIFIED_ON,
        "keyless": False,
        "key_required": True,
        "auth_required": True,
        "auth_configured": bool(key),
        "auth_source": source,
        "auth": {
            "token_setting": KEY_SETTING,
            "token_env_var": KEY_ENV,
            "configured": bool(key),
            "source": source,
            "header": "Authorization: Token <redacted>",
            "token_url": TOKEN_URL,
            "token_required_for": ["court_search", "court_detail"],
            "keyless_for": ["court_status", "court_courts"],
            "note": (
                "A CourtListener API token is required for /search/, /clusters/, "
                "/opinions/ and /dockets/ (HTTP 401 keyless, live 2027-01-02). "
                "The courts registry (/courts/) and the API root answer HTTP 200 "
                "without credentials."
            ),
        },
        "source": (
            "CourtListener REST API v4 (Free Law Project) — U.S. federal and "
            "state court opinions plus PACER/RECAP dockets"
        ),
        "endpoints": {
            "api_root": API_ROOT + "/",
            "search": SEARCH_URL + "?q=&type=o|r&court=&filed_after=&filed_before=&order_by=dateFiled+desc",
            "cluster": CLUSTERS_URL + "{id}/",
            "opinion": OPINIONS_URL + "{id}/",
            "docket": DOCKETS_URL + "{id}/",
            "courts": COURTS_URL + "?id=&jurisdiction=&parent_court=&page=",
            "court": COURTS_URL + "{id}/",
            "site": SITE_ROOT + "/",
            "api_docs": API_DOCS_URL,
            "rest_docs": REST_DOCS_URL,
            "coverage": COVERAGE_URL,
            "token_page": TOKEN_URL,
        },
        "coverage": (
            "U.S. case law (federal and state court opinions, including Harvard "
            "Caselaw Access Project, Lawbox, Columbia, public.resource.org and "
            "the Free Law Project scanning project) and PACER/RECAP federal "
            "dockets plus Supreme Court filings, as indexed by CourtListener. "
            "Coverage is broad but not complete: state trial courts vary, RECAP "
            "dockets are incomplete (only what users have fetched or donated), "
            "and dockets may lack documents."
        ),
        "limits": {
            "default_search_limit": DEFAULT_LIMIT,
            "max_search_limit": MAX_LIMIT,
            "default_courts_limit": DEFAULT_COURTS_LIMIT,
            "max_courts_limit": MAX_COURTS_LIMIT,
            "courts_per_page": COURTS_PER_PAGE,
            "max_query_chars": MAX_QUERY_CHARS,
            "max_courts_query_chars": MAX_COURTS_QUERY_CHARS,
            "default_page": DEFAULT_PAGE,
            "max_page": MAX_PAGE,
            "text_excerpt_chars": TEXT_EXCERPT_CHARS,
            "search_types": ["opinions", "dockets"],
            "detail_kinds": ["opinion", "docket"],
            "order_by_choices": {
                "relevance": "score desc",
                "newest": "dateFiled desc (default)",
                "oldest": "dateFiled asc",
            },
        },
        "rate_limits": {
            "authenticated_default": "5 requests/minute, 50/hour, 125/day",
            "anonymous_live_observed": "5 requests/minute (HTTP 429 throttle)",
            "expandable_via": "Free Law Project membership",
            "detail_request_budget": (
                "court_detail kind='opinion' makes up to 4 requests (cluster, "
                "first sub-opinion, docket, court); kind='docket' makes up to 2 "
                "(docket, court)."
            ),
        },
        "timeout_seconds": timeout,
        "attribution": ATTRIBUTION,
        "caveats": [
            "Not legal advice and no attorney-client relationship. Court records "
            "are provided for research only; verify every citation, docket and "
            "holding against official court records or a licensed attorney "
            "before relying on it, and check subsequent history (reversed, "
            "overruled, amended).",
            "Opinion search (type=opinions) returns only published (precedential) "
            "statuses by default. Unpublished, errata, separate, in-chambers, "
            "relating-to and unknown-status opinions need explicit stat_* "
            "parameters, which this plugin does not send — a missing case is not "
            "proof it does not exist.",
            "PACER/RECAP docket coverage is incomplete: a docket appears only if "
            "someone fetched or donated it, and many dockets carry no documents. "
            "State trial court coverage varies widely. Dockets search includes "
            "Supreme Court filings alongside PACER content, and type=r nests at "
            "most three documents per docket (more_docs is true when more exist).",
            "Docket search totals (type=r) use cardinality aggregation and have "
            "an error of about ±6% above 2,000 results per the API docs; treat "
            "total_results for dockets as approximate.",
            "summary_short is a search-engine snippet (at most 500 characters, "
            "HTML <mark> highlight tags removed by the plugin), not the court's "
            "holding. text_excerpt in court_detail is capped at 3,000 characters "
            "and comes from the first sub-opinion listed on the cluster (a "
            "cluster may also contain concurrences or dissents that are not "
            "included).",
            "Opinion URLs use cluster ids, not individual opinion ids. "
            "court_search returns the cluster id as `id` for type=opinions, and "
            "court_detail kind='opinion' expects that cluster id; the first "
            "opinion actually read is returned separately as opinion_id.",
            "filed_after / filed_before are sent as YYYY-MM-DD. The public search "
            "front end displays MM/DD/YYYY but accepted YYYY-MM-DD and filtered "
            "correctly (live 2027-01-02); the /search/ API endpoint itself could "
            "not be called keyless, so date handling on the authenticated API "
            "rests on the documented 'same GET parameters as the front end'.",
            "Rate limits are tight: the documented default for authenticated "
            "users is 5 requests/minute, 50/hour and 125/day (expandable with a "
            "Free Law Project membership). Live keyless /courts/ probes hit HTTP "
            "429 'Rate limit exceeded: 5/min' after five calls, so anonymous "
            "requests appear to share the 5/min throttle. Avoid retry loops; "
            "budget one court_detail(kind='opinion') call at up to 4 requests.",
            "Search queries are logged by CourtListener per its privacy policy "
            "(logging can be turned off in the account profile); do not put "
            "confidential or sensitive information into queries. Results are "
            "cached by CourtListener for ten minutes.",
            "The API token is sent only to www.courtlistener.com in the "
            "Authorization header and is never echoed; status output shows only "
            "whether a token is configured and its source.",
        ],
        "notes": [
            "Live 2027-01-02: GET https://www.courtlistener.com/api/rest/v4/ "
            "returned HTTP 200 JSON listing the v4 endpoints (search, dockets, "
            "courts, clusters, opinions, people, ...); no credentials needed.",
            "Live 2027-01-02: GET /api/rest/v4/courts/?id=scotus returned HTTP "
            "200 {count:1, next:null, previous:null, results:[{id:'scotus', "
            "short_name:'Supreme Court', full_name:'Supreme Court of the United "
            "States', jurisdiction:'F', citation_string:'SCOTUS', url:'http://"
            "supremecourt.gov/', resource_uri:'https://www.courtlistener.com/"
            "api/rest/v4/courts/scotus/', ...}]}.",
            "Live 2027-01-02: GET /api/rest/v4/search/?q=copyright&type=o "
            "keyless returned HTTP 401 {'detail':'Authentication credentials "
            "were not provided.'} with WWW-Authenticate: Bearer realm=\"api\". "
            "GET /api/rest/v4/opinions/1/, /dockets/1/ and /clusters/1/ also "
            "returned HTTP 401 keyless. Docs show the header 'Authorization: "
            "Token <token>'.",
            "Live 2027-01-02: /api/rest/v4/courts/?jurisdiction=F returned "
            "count 127 (20 rows, next page link); jurisdiction=F&jurisdiction=FD "
            "returned count 252; parent_court=calctapp returned 6; "
            "id=nosuchcourt returned count 0 with results:[]; unfiltered "
            "/courts/ returned count 3365.",
            "Live 2027-01-02: /api/rest/v4/courts/?short_name__istartswith="
            "supreme returned 28 courts; short_name__iexact=Supreme%20Court "
            "returned 1 (scotus); full_name__icontains=supreme returned HTTP 400 "
            "{'detail':'Unknown filter parameters are not allowed.',"
            "'unknown_params':['full_name__icontains']}; jurisdiction=ZZ "
            "returned HTTP 400 {'jurisdiction':['Select a valid choice. ZZ is "
            "not one of the available choices.']}; jurisdiction=F,FD also "
            "returned HTTP 400; page_size=25 was ignored (still 20 rows).",
            "Live 2027-01-02: anonymous calls to /courts/ after five requests in "
            "a minute returned HTTP 429 {'detail':'Request was throttled. Rate "
            "limit exceeded: 5/min. Expected available in N seconds.'} — the "
            "same 5/min figure the docs list for authenticated users by default.",
            "Live 2027-01-02: the public search front end "
            "https://www.courtlistener.com/?q=copyright&type=o&order_by="
            "dateFiled+desc&filed_after=2024-01-01 returned 1,483 results with "
            "2024-2026 filing dates, and the form echoed filed_after as "
            "01/01/2024; ISO YYYY-MM-DD is accepted at the search layer. The "
            "authenticated /search/ endpoint could not be exercised without a "
            "token, so its exact response was verified against the docs and the "
            "API client docs instead.",
            "Docs 2027-01-02 (https://www.courtlistener.com/help/api/rest/"
            "search now redirects to https://wiki.free.law/c/courtlistener/help/"
            "api/rest/v4/search): /search/ takes q, type (o default case-law "
            "clusters, r RECAP dockets with up to three nested documents, rd, d, "
            "p, oa), court (parent ids include child courts), filed_after, "
            "filed_before, order_by ('dateFiled desc' etc.). type=o results "
            "carry caseName, court, court_id, dateFiled, citation[], cluster_id, "
            "docket_id, opinions[].snippet, absolute_url; type=r results carry "
            "docket fields (caseName, court, court_id, dateFiled, docketNumber, "
            "docket_id, recap_documents[], docket_absolute_url, meta.more_docs).",
            "Docs 2027-01-02: /clusters/{id}/ returns case_name, date_filed, "
            "judges, citations [{volume, reporter, page, type}], syllabus, "
            "docket_id, sub_opinions (URLs) and absolute_url; /opinions/{id}/ "
            "returns the text in html_with_citations (preferred) or plain_text "
            "plus cluster_id; /dockets/{id}/ returns case_name, court (URL), "
            "court_id, date_filed, docket_number, assigned_to_str, "
            "absolute_url and clusters (URLs). These endpoints return HTTP 401 "
            "keyless, so their live JSON shapes come from the official "
            "serializers and docs, not from an authenticated live call.",
            "Docs 2027-01-02: default authenticated rate limits are 5 requests/"
            "minute, 50/hour and 125/day (https://wiki.free.law/c/courtlistener/"
            "help/api/rest/v4/rest-api-v4.7); tokens are shown at "
            "https://www.courtlistener.com/profile/api-token/; queries are "
            "logged per the privacy policy and results cached for ten minutes.",
            "Live 2027-01-02: https://www.courtlistener.com/court/scotus/ "
            "returned HTTP 404, so there is no public court page; court rows use "
            "the API resource_uri as url and the court's own homepage in "
            "homepage.",
            "Read-only HTTPS GET requests only, with a response size cap, no "
            "telemetry, no subprocesses and no disk writes.",
        ],
    }


# ── normalization ──────────────────────────────────────────────────────────────


def _snippet_from_opinions(value: Any) -> str | None:
    if not isinstance(value, (list, tuple)):
        return None
    for opinion in value:
        if not isinstance(opinion, Mapping):
            continue
        snippet = _strip_html(opinion.get("snippet"))
        if snippet:
            return _clip(snippet, SUMMARY_SHORT_CHARS)
    return None


def _snippet_from_documents(value: Any) -> str | None:
    if not isinstance(value, (list, tuple)):
        return None
    for doc in value:
        if not isinstance(doc, Mapping):
            continue
        for field in ("snippet", "short_description", "description"):
            text = _strip_html(doc.get(field))
            if text:
                return _clip(text, SUMMARY_SHORT_CHARS)
    return None


def _normalize_opinion_result(item: Mapping[str, Any]) -> dict[str, Any]:
    cluster_id = _int(item.get("cluster_id"))
    citations = _citations(item.get("citation"))
    summary = _snippet_from_opinions(item.get("opinions")) or _clip(
        _strip_html(item.get("syllabus")), SUMMARY_SHORT_CHARS
    ) or None
    return {
        "id": cluster_id,
        "kind": "opinion",
        "case_name": _text(item.get("caseName")) or _text(item.get("caseNameFull")),
        "court": _text(item.get("court")),
        "court_id": _text(item.get("court_id")),
        "date_filed": _date_text(item.get("dateFiled")),
        "citations": citations,
        "citation": "; ".join(citations) if citations else None,
        "summary_short": summary,
        "docket_number": _text(item.get("docketNumber")),
        "docket_id": _int(item.get("docket_id")),
        "url": _abs_url(item.get("absolute_url")),
        "source": "CourtListener",
    }


def _normalize_docket_result(item: Mapping[str, Any]) -> dict[str, Any]:
    docket_id = _int(item.get("docket_id"))
    if docket_id is None:
        docket_id = _int(item.get("id"))
    return {
        "id": docket_id,
        "kind": "docket",
        "case_name": _text(item.get("caseName")) or _text(item.get("case_name")),
        "court": _text(item.get("court")),
        "court_id": _text(item.get("court_id")),
        "date_filed": _date_text(item.get("dateFiled")),
        "citations": [],
        "citation": None,
        "summary_short": _snippet_from_documents(item.get("recap_documents")),
        "docket_number": _text(item.get("docketNumber")),
        "date_terminated": _date_text(item.get("dateTerminated")),
        "suit_nature": _text(item.get("suitNature")),
        # Docket search results (type=r) carry docket_absolute_url, not
        # absolute_url; accept absolute_url defensively.
        "url": _abs_url(item.get("docket_absolute_url"))
        or _abs_url(item.get("absolute_url")),
        "source": "CourtListener",
    }


def _normalize_court(item: Mapping[str, Any]) -> dict[str, Any]:
    code = _text(item.get("jurisdiction"))
    is_in_use = item.get("in_use")
    return {
        "id": _text(item.get("id")),
        "short_name": _text(item.get("short_name")),
        "full_name": _text(item.get("full_name")),
        "jurisdiction": code,
        "jurisdiction_label": JURISDICTIONS.get(code) if code else None,
        "citation_string": _text(item.get("citation_string")),
        "in_use": is_in_use if isinstance(is_in_use, bool) else None,
        "url": _safe_url(item.get("resource_uri")),
        "homepage": _safe_url(item.get("url")),
    }


# ── search ─────────────────────────────────────────────────────────────────────


def search(
    services: Services,
    *,
    query: Any,
    type: Any = "opinions",
    court: Any = None,
    filed_after: Any = None,
    filed_before: Any = None,
    order_by: Any = None,
    limit: Any = DEFAULT_LIMIT,
) -> dict[str, Any]:
    q = _clean_query(query)
    kind = _clean_type(type)
    court_id = _clean_court_id(court)
    after = _clean_date(filed_after, "filed_after")
    before = _clean_date(filed_before, "filed_before")
    if after and before and after > before:
        raise CourtDeskError(
            "filed_after must be on or before filed_before.",
            reason="invalid_date_range",
        )
    order = _clean_order_by(order_by)
    lim = _clean_limit(limit)
    key = _require_key(services)
    timeout = timeout_seconds(services)

    params: dict[str, Any] = {
        "q": q,
        "type": "o" if kind == "opinions" else "r",
        "order_by": order,
    }
    if court_id:
        params["court"] = court_id
    if after:
        params["filed_after"] = after
    if before:
        params["filed_before"] = before
    url = SEARCH_URL + "?" + urllib.parse.urlencode(params)

    try:
        data = fetch_json(
            "GET",
            url,
            timeout=timeout,
            headers=_auth_headers(key),
            api_name=API_NAME,
            secret=key,
        )
    except CourtDeskError as exc:
        if exc.reason == "auth_required":
            raise _token_rejected(exc) from exc
        raise
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise CourtDeskError(
            "CourtListener returned an unexpected search response shape.",
            reason="invalid_response",
        )

    raw = [item for item in data["results"] if isinstance(item, Mapping)]
    normalizer = (
        _normalize_opinion_result if kind == "opinions" else _normalize_docket_result
    )
    rows = [normalizer(item) for item in raw]
    results = rows[:lim]
    total_results = _int(data.get("count"))
    if total_results is None:
        total_results = 0

    notes: list[str] = []
    if not results:
        notes.append("No cases matched the search.")
    if len(rows) > lim:
        notes.append(
            f"CourtListener returned {len(rows)} results on this page; trimmed "
            f"to limit {lim}."
        )
    if kind == "opinions":
        notes.append(
            "Only published (precedential) statuses are searched by default; "
            "unpublished and other statuses are excluded."
        )
    else:
        notes.append(
            "Docket totals come from cardinality aggregation (±6% error above "
            "2,000 results), and PACER/RECAP docket coverage is incomplete."
        )

    return {
        "ok": True,
        "query": q,
        "type": kind,
        "court": court_id,
        "filed_after": after,
        "filed_before": before,
        "order_by": order,
        "limit": lim,
        "count": len(results),
        "total_results": total_results,
        "has_more": bool(data.get("next")),
        "results": results,
        "notes": notes,
        "attribution": ATTRIBUTION,
        "fetched_at": _utc_now_iso(),
    }


# ── detail ─────────────────────────────────────────────────────────────────────


def _pick_opinion_text(opinion: Mapping[str, Any]) -> tuple[str, str | None]:
    for field in OPINION_TEXT_FIELDS:
        value = opinion.get(field)
        if isinstance(value, str) and value.strip():
            return value, field
    return "", None


def _subrequest_note(what: str, exc: CourtDeskError) -> str:
    if exc.reason == "auth_required":
        detail = (
            f"token rejected (HTTP {exc.status or 401}); check "
            f"{KEY_SETTING} / {KEY_ENV}"
        )
    elif exc.reason == "rate_limited":
        detail = f"rate limited ({exc})"
    else:
        detail = str(exc)
    return _clip(f"{what} was not fetched: {detail}", 360)


def _resolve_court_name(
    court_id: str, *, timeout: float, notes: list[str]
) -> tuple[str | None, str | None]:
    if not court_id or not _COURT_ID_RE.match(court_id):
        return None, None
    try:
        court = fetch_json(
            "GET",
            f"{COURTS_URL}{urllib.parse.quote(court_id)}/",
            timeout=timeout,
            api_name=API_NAME,
        )
    except CourtDeskError as exc:
        notes.append(_subrequest_note(f"Court name for '{court_id}'", exc))
        return None, None
    if not isinstance(court, dict):
        notes.append("CourtListener returned an unexpected court record.")
        return None, None
    name = _text(court.get("full_name")) or _text(court.get("short_name"))
    return name, _safe_url(court.get("url"))


def _opinion_detail(ident: int, *, key: str, timeout: float) -> dict[str, Any]:
    headers = _auth_headers(key)
    try:
        cluster = fetch_json(
            "GET",
            f"{CLUSTERS_URL}{ident}/",
            timeout=timeout,
            headers=headers,
            api_name=API_NAME,
            secret=key,
        )
    except CourtDeskError as exc:
        _raise_for(exc, ident=ident, kind="opinion")
        raise  # pragma: no cover - _raise_for always raises
    if not isinstance(cluster, dict) or not any(
        key in cluster
        for key in ("case_name", "case_name_full", "case_name_short", "sub_opinions")
    ):
        raise CourtDeskError(
            "CourtListener returned an unexpected opinion-cluster response shape.",
            reason="invalid_response",
        )

    notes: list[str] = []
    case_name = (
        _text(cluster.get("case_name"))
        or _text(cluster.get("case_name_full"))
        or _text(cluster.get("case_name_short"))
    )
    date_filed = _date_text(cluster.get("date_filed"))
    citations = _citations(cluster.get("citations"))
    judges = _text(cluster.get("judges"))
    syllabus_text = _strip_html(cluster.get("syllabus"))
    syllabus = _clip(syllabus_text, MAX_SYLLABUS_CHARS) if syllabus_text else None
    docket_id = _int(cluster.get("docket_id")) or _numeric_id_from_url(
        cluster.get("docket")
    )

    sub_urls = [url for url in (cluster.get("sub_opinions") or []) if isinstance(url, str)]
    text_excerpt: str | None = None
    text_source: str | None = None
    text_chars = 0
    text_truncated = False
    opinion_id: int | None = None
    if sub_urls:
        first = sub_urls[0].strip()
        if first.startswith(OPINIONS_URL):
            opinion_id = _numeric_id_from_url(first)
            try:
                opinion = fetch_json(
                    "GET",
                    first,
                    timeout=timeout,
                    headers=headers,
                    api_name=API_NAME,
                    secret=key,
                )
            except CourtDeskError as exc:
                notes.append(_subrequest_note("Opinion text", exc))
            else:
                if isinstance(opinion, dict):
                    opinion_id = _int(opinion.get("id")) or opinion_id
                    raw_text, text_source = _pick_opinion_text(opinion)
                    plain = _strip_html(raw_text)
                    text_chars = len(plain)
                    text_excerpt, text_truncated = _excerpt(plain)
                    if not plain:
                        notes.append(
                            "The fetched opinion record contained no text "
                            "(text fields empty or absent)."
                        )
                else:
                    notes.append(
                        "CourtListener returned an unexpected opinion record; "
                        "text excerpt unavailable."
                    )
        else:
            notes.append(
                "The cluster's sub-opinion link was not a CourtListener "
                "opinions API URL; text was not fetched."
            )
    else:
        notes.append(
            "This opinion cluster lists no sub-opinions, so no opinion text "
            "excerpt is available."
        )

    docket_number: str | None = None
    court_id: str | None = None
    if docket_id:
        try:
            docket = fetch_json(
                "GET",
                f"{DOCKETS_URL}{docket_id}/",
                timeout=timeout,
                headers=headers,
                api_name=API_NAME,
                secret=key,
            )
        except CourtDeskError as exc:
            notes.append(_subrequest_note(f"Docket {docket_id} metadata", exc))
        else:
            if isinstance(docket, dict):
                court_id = _text(docket.get("court_id")) or _court_slug_from_url(
                    docket.get("court")
                )
                docket_number = _text(docket.get("docket_number"))
                if not case_name:
                    case_name = _text(docket.get("case_name")) or _text(
                        docket.get("case_name_full")
                    )
                if not date_filed:
                    date_filed = _date_text(docket.get("date_filed"))
            else:
                notes.append(
                    "CourtListener returned an unexpected docket record; court "
                    "metadata unavailable."
                )
    else:
        notes.append(
            "The cluster does not link a docket id; court_id could not be resolved."
        )

    court_name, court_homepage = _resolve_court_name(
        court_id or "", timeout=timeout, notes=notes
    )
    if not court_id:
        notes.append("Court name unavailable because no court id was resolved.")
    elif not court_name:
        notes.append(f"Court name unavailable; court_id is '{court_id}'.")

    return {
        "ok": True,
        "id": ident,
        "kind": "opinion",
        "case_name": case_name,
        "court": court_name,
        "court_id": court_id,
        "court_homepage": court_homepage,
        "date_filed": date_filed,
        "citations": citations,
        "citation": "; ".join(citations) if citations else None,
        "judges": judges,
        "precedential_status": _text(cluster.get("precedential_status")),
        "citation_count": _int(cluster.get("citation_count")),
        "syllabus": syllabus,
        "text_excerpt": text_excerpt,
        "text_truncated": text_truncated,
        "text_chars": text_chars,
        "text_source": text_source,
        "opinion_id": opinion_id,
        "docket_id": docket_id,
        "docket_number": docket_number,
        "url": _abs_url(cluster.get("absolute_url")),
        "notes": notes,
        "attribution": ATTRIBUTION,
        "fetched_at": _utc_now_iso(),
    }


def _docket_detail(ident: int, *, key: str, timeout: float) -> dict[str, Any]:
    headers = _auth_headers(key)
    try:
        docket = fetch_json(
            "GET",
            f"{DOCKETS_URL}{ident}/",
            timeout=timeout,
            headers=headers,
            api_name=API_NAME,
            secret=key,
        )
    except CourtDeskError as exc:
        _raise_for(exc, ident=ident, kind="docket")
        raise  # pragma: no cover - _raise_for always raises
    if not isinstance(docket, dict) or not any(
        key in docket for key in ("case_name", "docket_number", "court_id")
    ):
        raise CourtDeskError(
            "CourtListener returned an unexpected docket response shape.",
            reason="invalid_response",
        )

    notes: list[str] = []
    court_id = _text(docket.get("court_id")) or _court_slug_from_url(
        docket.get("court")
    )
    court_name, court_homepage = _resolve_court_name(
        court_id or "", timeout=timeout, notes=notes
    )
    if not court_id:
        notes.append(
            "The docket does not include a court id; court name unavailable."
        )
    elif not court_name:
        notes.append(f"Court name unavailable; court_id is '{court_id}'.")

    cluster_ids = [
        cid
        for cid in (_numeric_id_from_url(url) for url in (docket.get("clusters") or []))
        if cid
    ]
    if cluster_ids:
        notes.append(
            "A docket record carries no opinion text; call court_detail with "
            "kind='opinion' and one of cluster_ids to read an opinion."
        )
    else:
        notes.append(
            "A docket record carries no opinion text, and this docket links no "
            "opinion clusters (common for PACER dockets without a merits opinion)."
        )

    return {
        "ok": True,
        "id": ident,
        "kind": "docket",
        "case_name": _text(docket.get("case_name"))
        or _text(docket.get("case_name_full")),
        "court": court_name,
        "court_id": court_id,
        "court_homepage": court_homepage,
        "date_filed": _date_text(docket.get("date_filed")),
        "date_terminated": _date_text(docket.get("date_terminated")),
        "docket_number": _text(docket.get("docket_number")),
        "judges": _text(docket.get("assigned_to_str"))
        or _text(docket.get("panel_str")),
        "nature_of_suit": _text(docket.get("nature_of_suit")),
        "cause": _text(docket.get("cause")),
        "pacer_case_id": _text(docket.get("pacer_case_id")),
        "cluster_ids": cluster_ids,
        "text_excerpt": None,
        "url": _abs_url(docket.get("absolute_url")),
        "notes": notes,
        "attribution": ATTRIBUTION,
        "fetched_at": _utc_now_iso(),
    }


def detail(services: Services, *, id: Any, kind: Any = "opinion") -> dict[str, Any]:
    ident = _clean_id(id)
    resolved_kind = _clean_kind(kind)
    key = _require_key(services)
    timeout = float(timeout_seconds(services))
    if resolved_kind == "docket":
        return _docket_detail(ident, key=key, timeout=timeout)
    return _opinion_detail(ident, key=key, timeout=timeout)


# ── courts ─────────────────────────────────────────────────────────────────────


def _courts_page(params: Mapping[str, Any], timeout: float) -> dict[str, Any]:
    url = COURTS_URL + "?" + urllib.parse.urlencode(dict(params))
    data = fetch_json("GET", url, timeout=timeout, api_name=API_NAME)
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise CourtDeskError(
            "CourtListener returned an unexpected courts response shape.",
            reason="invalid_response",
        )
    return data


def courts(
    services: Services,
    *,
    query: Any = None,
    jurisdiction: Any = None,
    limit: Any = DEFAULT_COURTS_LIMIT,
    page: Any = DEFAULT_PAGE,
) -> dict[str, Any]:
    q = _clean_courts_query(query)
    code = _clean_jurisdiction(jurisdiction)
    lim = _clean_limit(limit, default=DEFAULT_COURTS_LIMIT, maximum=MAX_COURTS_LIMIT)
    pg = _clean_page(page)
    timeout = float(timeout_seconds(services))

    base: dict[str, Any] = {"page": pg}
    if code:
        base["jurisdiction"] = code

    notes: list[str] = []
    if q:
        rows: dict[str, dict[str, Any]] = {}
        api_counts: dict[str, int | None] = {}
        for field in ("short_name", "full_name"):
            params = dict(base)
            params[f"{field}__istartswith"] = q
            data = _courts_page(params, timeout)
            api_counts[field] = _int(data.get("count"))
            for item in data["results"]:
                if not isinstance(item, Mapping):
                    continue
                row = _normalize_court(item)
                key = row["id"] if row["id"] else f"__row{len(rows)}"
                rows.setdefault(key, row)
        merged = list(rows.values())
        results = merged[:lim]
        notes.append(
            "Name search ran two prefix queries (short_name__istartswith and "
            f"full_name__istartswith) and merged {len(merged)} unique courts; "
            f"API totals: short_name={api_counts['short_name']}, "
            f"full_name={api_counts['full_name']}."
        )
        if len(merged) > lim:
            notes.append(f"Trimmed to limit {lim}.")
        if not results:
            notes.append("No courts matched the query.")
        return {
            "ok": True,
            "query": q,
            "jurisdiction": code,
            "page": pg,
            "limit": lim,
            "count": len(results),
            "total_results": None,
            "api_counts": api_counts,
            "results": results,
            "notes": notes,
            "attribution": ATTRIBUTION,
            "fetched_at": _utc_now_iso(),
        }

    data = _courts_page(base, timeout)
    raw = [item for item in data["results"] if isinstance(item, Mapping)]
    results = [_normalize_court(item) for item in raw[:lim]]
    total_results = _int(data.get("count"))
    if total_results is None:
        total_results = 0
    if not results:
        notes.append("No courts matched the query." if code else "No courts were returned.")
    if len(raw) > lim:
        notes.append(
            f"CourtListener returned {len(raw)} courts on this page; trimmed to "
            f"limit {lim}."
        )
    return {
        "ok": True,
        "query": None,
        "jurisdiction": code,
        "page": pg,
        "limit": lim,
        "count": len(results),
        "total_results": total_results,
        "api_counts": None,
        "results": results,
        "notes": notes,
        "attribution": ATTRIBUTION,
        "fetched_at": _utc_now_iso(),
    }
