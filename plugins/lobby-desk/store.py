"""Core service for the lobby-desk plugin.

U.S. federal lobbying disclosures through the Senate Office of Public Records
(OPR) Lobbying Disclosure Act (LDA) REST API v1 at https://lda.gov/api/v1/:

- ``GET /filings/?filing_year=&client_name=&registrant_name=&lobbyist_name=&filing_type=&page=&page_size=&ordering=-dt_posted``
  — search LD1 registrations and LD2 quarterly/semiannual reports.
- ``GET /filings/{filing_uuid}/`` — one filing with client, registrant,
  lobbying activities, lobbyists, issues and amounts.
- ``GET /registrants/?registrant_name=&page=&page_size=`` — lobbying firms.

Live probes on 2027-01-02: the API answers keyless (no Authorization header)
with ``{count, next, previous, results}``; ``lda.senate.gov`` no longer
resolves (the OpenAPI documents its sunset on 2026-07-31 and names
https://lda.gov/api/v1/ as the successor). Anonymous requests are throttled at
15/minute (900/hour); an optional free API key sent as ``Authorization: Token
<key>`` raises the throttle to 120/minute (7,200/hour). ``page_size`` is capped
at 25. Filings beyond page 1 require at least one query filter.

Production uses only the Python standard library (urllib) with HTTPS-only
requests, a descriptive User-Agent, a per-request timeout and a response size
cap. The optional key comes from the ``lda_api_key`` setting or the LDA_API_KEY
environment variable, is sent only to lda.gov in the Authorization header, and
is never logged or echoed. No telemetry, subprocesses, extra dependencies or
disk writes.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from hermes_sdk import Services

PLUGIN_NAME = "lobby-desk"
VERSION = "0.1.0"
TOOLSET = "lobby-desk"
VERIFIED_ON = "2027-01-02"
API_NAME = "Senate LDA API"

DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 60
MAX_BODY_BYTES = 4 * 1024 * 1024
USER_AGENT = (
    "Eva Lobby Desk/0.1 (+https://github.com/AkitaLabsInc/eva-market) "
    "(contact@example.invalid)"
)
ATTRIBUTION = (
    "Source: U.S. Senate Office of Public Records (OPR), Lobbying Disclosure "
    "Act (LDA) REST API v1 — https://lda.gov/api/v1/. Filings are "
    "self-reported; verify the official filing document. Not legal advice."
)

KEY_SETTING = "lda_api_key"
KEY_ENV = "LDA_API_KEY"
REGISTER_URL = "https://lda.gov/api/register/"

DEFAULT_LIMIT = 10
MAX_LIMIT = 25
API_PAGE_SIZE_MAX = 25
MAX_QUERY_CHARS = 150
DEFAULT_PAGE = 1
MAX_PAGE = 100
MIN_YEAR = 2019
MATCH_VALUES = ("any", "client", "registrant", "lobbyist")
MATCH_FIELDS = {
    "client": "client_name",
    "registrant": "registrant_name",
    "lobbyist": "lobbyist_name",
}

# Live 2027-01-02 from GET /api/v1/constants/filing/filingtypes/ (50 codes).
FILING_TYPES = {
    "RR": "Registration",
    "RA": "Registration - Amendment",
    "Q1": "1st Quarter - Report",
    "Q1Y": "1st Quarter - Report (No Activity)",
    "1T": "1st Quarter - Termination",
    "1TY": "1st Quarter - Termination (No Activity)",
    "1A": "1st Quarter - Amendment",
    "1AY": "1st Quarter - Amendment (No Activity)",
    "1@": "1st Quarter - Termination Amendment",
    "1@Y": "1st Quarter - Termination Amendment (No Activity)",
    "Q2": "2nd Quarter - Report",
    "Q2Y": "2nd Quarter - Report (No Activity)",
    "2T": "2nd Quarter - Termination",
    "2TY": "2nd Quarter - Termination (No Activity)",
    "2A": "2nd Quarter - Amendment",
    "2AY": "2nd Quarter - Amendment (No Activity)",
    "2@": "2nd Quarter - Termination Amendment",
    "2@Y": "2nd Quarter - Termination Amendment (No Activity)",
    "Q3": "3rd Quarter - Report",
    "Q3Y": "3rd Quarter - Report (No Activity)",
    "3T": "3rd Quarter - Termination",
    "3TY": "3rd Quarter - Termination (No Activity)",
    "3A": "3rd Quarter - Amendment",
    "3AY": "3rd Quarter - Amendment (No Activity)",
    "3@": "3rd Quarter - Termination Amendment",
    "3@Y": "3rd Quarter - Termination Amendment (No Activity)",
    "Q4": "4th Quarter - Report",
    "Q4Y": "4th Quarter - Report (No Activity)",
    "4T": "4th Quarter - Termination",
    "4TY": "4th Quarter - Termination (No Activity)",
    "4A": "4th Quarter - Amendment",
    "4AY": "4th Quarter - Amendment (No Activity)",
    "4@": "4th Quarter - Termination Amendment",
    "4@Y": "4th Quarter - Termination Amendment (No Activity)",
    "MM": "Mid-Year Report",
    "MMY": "Mid-Year Report (No Activity)",
    "MT": "Mid-Year Termination",
    "MTY": "Mid-Year Termination (No Activity)",
    "MA": "Mid-Year Amendment",
    "MAY": "Mid-Year Amendment (No Activity)",
    "M@": "Mid-Year Termination Amendment",
    "M@Y": "Mid-Year Termination Amendment (No Activity)",
    "YY": "Year-End Report",
    "YYY": "Year-End Report (No Activity)",
    "YT": "Year-End Termination",
    "YTY": "Year-End Termination (No Activity)",
    "YA": "Year-End Amendment",
    "YAY": "Year-End Amendment (No Activity)",
    "Y@": "Year-End Termination Amendment",
    "Y@Y": "Year-End Termination Amendment (No Activity)",
}

# ── endpoints ──────────────────────────────────────────────────────────────────

API_ROOT = "https://lda.gov/api/v1"
FILINGS_URL = f"{API_ROOT}/filings/"
FILING_URL_TEMPLATE = f"{API_ROOT}/filings/{{filing_uuid}}/"
REGISTRANTS_URL = f"{API_ROOT}/registrants/"
CLIENTS_URL = f"{API_ROOT}/clients/"
LOBBYISTS_URL = f"{API_ROOT}/lobbyists/"
FILING_TYPES_URL = f"{API_ROOT}/constants/filing/filingtypes/"
OPENAPI_URL = "https://lda.gov/api/openapi/v1/"
TOS_URL = "https://lda.gov/api/tos/"
PUBLIC_FILING_TEMPLATE = (
    "https://lda.gov/filings/public/filing/{filing_uuid}/print/"
)

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
_TAG_RE = re.compile(r"<[^>]+>")


class LobbyDeskError(RuntimeError):
    """One Senate LDA request or input that could not be answered."""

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


def _key_info(services: Services) -> tuple[str, str]:
    """Return ``(key, source)``; the key itself is never returned in output."""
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


def _current_year() -> int:
    return datetime.now(timezone.utc).year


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


def _number(value: Any) -> int | float | None:
    """Parse a reported dollar amount without inventing precision."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite():
        return None
    if number == number.to_integral_value():
        return int(number)
    return float(number)


def _safe_url(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text or len(text) > 700:
        return None
    if not text.lower().startswith(("http://", "https://")):
        return None
    return text


def _strip_html(value: Any) -> str:
    if value is None:
        return ""
    text = str(value)
    if "<" in text:
        text = _TAG_RE.sub(" ", text)
    return " ".join(text.split())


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


def _person_name(person: Any) -> str | None:
    if not isinstance(person, Mapping):
        return None
    parts = [
        _text(person.get("first_name")) or _text(person.get("nickname")),
        _text(person.get("middle_name")),
        _text(person.get("last_name")),
        _text(person.get("suffix")),
    ]
    name = " ".join(part for part in parts if part)
    return name or None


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
            if isinstance(value, list):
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
    """Send one HTTPS request and return parsed JSON, or raise :class:`LobbyDeskError`."""
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise LobbyDeskError(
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
        elif status == 400:
            reason = "invalid_request"
        else:
            reason = "http_error"
        message = f"{api_name} request failed (HTTP {status}): {detail}"
        if status == 429 and retry_after is not None:
            message += f" (retry after {retry_after}s)"
        raise LobbyDeskError(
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
        raise LobbyDeskError(
            f"{api_name} request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise LobbyDeskError(
            f"{api_name} response exceeded the size cap.",
            reason="response_too_large",
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LobbyDeskError(
            f"{api_name} returned invalid JSON.", reason="invalid_response"
        ) from exc


def _auth_headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Token {key}"} if key else {}


def _for_request(exc: LobbyDeskError, key: str) -> LobbyDeskError:
    if exc.reason != "auth_required":
        return exc
    if key:
        message = (
            f"{exc} The Senate LDA API rejected the configured API key: check "
            f"{KEY_SETTING} / {KEY_ENV}, or clear the key to use anonymous "
            "access (15 requests/minute)."
        )
    else:
        message = (
            f"{exc} The Senate LDA API's public filings endpoints do not "
            f"require a key; check {KEY_SETTING} / {KEY_ENV} and retry."
        )
    return LobbyDeskError(
        message,
        reason="auth_required",
        status=exc.status,
        payload=exc.payload,
    )


def _get_json(url: str, *, timeout: float, key: str) -> Any:
    try:
        return fetch_json(
            "GET",
            url,
            timeout=timeout,
            headers=_auth_headers(key),
            api_name=API_NAME,
            secret=key,
        )
    except LobbyDeskError as exc:
        raise _for_request(exc, key) from exc


# ── validation ─────────────────────────────────────────────────────────────────


def _clean_query(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    if not text:
        return None
    if len(text) > MAX_QUERY_CHARS:
        raise LobbyDeskError(
            f"query must be {MAX_QUERY_CHARS} characters or fewer.",
            reason="invalid_query",
        )
    return text


def _clean_match(value: Any) -> str:
    text = str(value if value is not None else "any").strip().lower()
    if not text:
        return "any"
    if text not in MATCH_VALUES:
        raise LobbyDeskError(
            "match must be 'any' (default; merges client, registrant and "
            "lobbyist name searches), 'client', 'registrant' or 'lobbyist'.",
            reason="invalid_match",
        )
    return text


def _clean_year(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise LobbyDeskError(
            f"year must be an integer between {MIN_YEAR} and {_current_year()}.",
            reason="invalid_year",
        )
    try:
        year = int(value)
    except (TypeError, ValueError) as exc:
        raise LobbyDeskError(
            f"year must be an integer between {MIN_YEAR} and {_current_year()}.",
            reason="invalid_year",
        ) from exc
    latest = _current_year()
    if year < MIN_YEAR or year > latest:
        raise LobbyDeskError(
            f"year must be between {MIN_YEAR} and {latest} "
            "(filing years 2019 through the current year).",
            reason="invalid_year",
        )
    return year


def _clean_filing_type(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().upper()
    if not text:
        return None
    if text not in FILING_TYPES:
        raise LobbyDeskError(
            "filing_type must be an LDA filing type code such as RR "
            "(registration), RA (registration amendment), Q1-Q4 (quarterly "
            "reports), 1A-4A (amendments), MM/YY (mid-year/year-end) or the "
            "*Y / *T variants; lobby_status lists all codes.",
            reason="invalid_filing_type",
        )
    return text


def _clean_limit(value: Any) -> int:
    if value is None:
        return DEFAULT_LIMIT
    if isinstance(value, bool):
        raise LobbyDeskError(
            f"limit must be an integer between 1 and {MAX_LIMIT}.",
            reason="invalid_limit",
        )
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise LobbyDeskError(
            f"limit must be an integer between 1 and {MAX_LIMIT}.",
            reason="invalid_limit",
        ) from exc
    if number < 1 or number > MAX_LIMIT:
        raise LobbyDeskError(
            f"limit must be between 1 and {MAX_LIMIT} (the API page size cap).",
            reason="invalid_limit",
        )
    return number


def _clean_page(value: Any) -> int:
    if value is None:
        return DEFAULT_PAGE
    if isinstance(value, bool):
        raise LobbyDeskError(
            f"page must be an integer between 1 and {MAX_PAGE}.",
            reason="invalid_page",
        )
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise LobbyDeskError(
            f"page must be an integer between 1 and {MAX_PAGE}.",
            reason="invalid_page",
        ) from exc
    if number < 1 or number > MAX_PAGE:
        raise LobbyDeskError(
            f"page must be between 1 and {MAX_PAGE}.",
            reason="invalid_page",
        )
    return number


def _clean_uuid(value: Any) -> str:
    text = str(value if value is not None else "").strip().lower()
    if not _UUID_RE.match(text):
        raise LobbyDeskError(
            "id must be a filing UUID as returned by lobby_search (e.g. "
            "4f33e46d-4018-4899-8926-c03bb9977ae2).",
            reason="invalid_id",
        )
    return text


# ── status ─────────────────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    timeout = timeout_seconds(services)
    key, source = _key_info(services)
    mode = "token" if key else "anonymous"
    latest = _current_year()
    return {
        "ok": True,
        "plugin": PLUGIN_NAME,
        "version": VERSION,
        "toolset": TOOLSET,
        "tools": [
            "lobby_status",
            "lobby_search",
            "lobby_detail",
            "lobby_registrants",
        ],
        "verified_on": VERIFIED_ON,
        "keyless": True,
        "key_required": False,
        "auth_required": False,
        "auth_configured": bool(key),
        "auth_source": source,
        "auth": {
            "mode": mode,
            "key_required": False,
            "key_setting": KEY_SETTING,
            "key_env_var": KEY_ENV,
            "configured": bool(key),
            "source": source,
            "header": "Authorization: Token <redacted>",
            "register_url": REGISTER_URL,
            "anonymous_rate_limit": "15 requests/minute (900/hour)",
            "authenticated_rate_limit": "120 requests/minute (7,200/hour)",
            "note": (
                "Keyless access works for all four tools (live 2027-01-02); "
                "an optional free API key raises the throttle from 15/min to "
                "120/min. The key is never echoed."
            ),
        },
        "source": (
            "U.S. Senate Office of Public Records (OPR) Lobbying Disclosure "
            "Act (LDA) REST API v1 at https://lda.gov/api/v1/"
        ),
        "endpoints": {
            "root": API_ROOT + "/",
            "filings": (
                FILINGS_URL
                + "?filing_year=&client_name=&registrant_name=&lobbyist_name="
                "&filing_type=&page=&page_size=&ordering=-dt_posted"
            ),
            "filing": FILING_URL_TEMPLATE.format(filing_uuid="{filing_uuid}"),
            "registrants": REGISTRANTS_URL + "?registrant_name=&page=&page_size=",
            "clients": CLIENTS_URL + "?client_name=&registrant_name=&page=&page_size=",
            "lobbyists": LOBBYISTS_URL + "?lobbyist_name=&page=&page_size=",
            "filing_document": PUBLIC_FILING_TEMPLATE.format(
                filing_uuid="{filing_uuid}"
            ),
            "filing_types_constant": FILING_TYPES_URL,
            "openapi": OPENAPI_URL,
            "terms": TOS_URL,
            "register": REGISTER_URL,
        },
        "coverage": (
            "U.S. federal lobbying disclosure filings submitted under the "
            "Lobbying Disclosure Act (LD1 registrations, LD2 quarterly and "
            "mid-year/year-end reports and their amendments) as published by "
            "the Senate Office of Public Records. Not state or local lobbying "
            "registries, not FARA, not campaign finance."
        ),
        "limits": {
            "default_search_limit": DEFAULT_LIMIT,
            "max_search_limit": MAX_LIMIT,
            "api_page_size_max": API_PAGE_SIZE_MAX,
            "default_registrants_limit": DEFAULT_LIMIT,
            "max_registrants_limit": MAX_LIMIT,
            "max_query_chars": MAX_QUERY_CHARS,
            "default_page": DEFAULT_PAGE,
            "max_page": MAX_PAGE,
            "min_year": MIN_YEAR,
            "max_year_current": latest,
            "match_values": list(MATCH_VALUES),
            "filing_type_count": len(FILING_TYPES),
        },
        "rate_limits": {
            "anonymous": "15 requests/minute (900/hour), per IP",
            "authenticated": "120 requests/minute (7,200/hour)",
            "retry": "HTTP 429 with Retry-After header",
            "match_any_requests": 3,
            "constants_exempt": True,
        },
        "timeout_seconds": timeout,
        "attribution": ATTRIBUTION,
        "caveats": [
            "Self-reported data: filings are submitted by lobbyists and "
            "registrants under the Lobbying Disclosure Act. The Senate Office "
            "of Public Records publishes them but does not verify accuracy or "
            "completeness. Always read the official filing document (url) "
            "before relying on a figure or description.",
            "Amendments are common: registrations (RR) and reports can be "
            "amended (RA, 1A-4A, MA, YA and termination amendments such as "
            "1@). Several filings may cover the same registrant, client and "
            "period, and a later amendment may supersede earlier figures. The "
            "plugin does not deduplicate or resolve amendments — check type, "
            "year and period, and the official documents.",
            "Income and expenses: LD2 reports disclose either income or "
            "expenses depending on the filer's method (expenses may be "
            "'adjusted expenses'; see expenses_method). Null income or "
            "expenses means the amount was not reported on that filing (e.g. "
            "LD1 registrations, no-activity *Y reports) — never zero. Amounts "
            "are reported under LDA thresholds and may be rounded or estimated.",
            "Coverage is U.S. federal LDA filings only: not state or local "
            "lobbying registries, not FARA, not campaign finance. Filings "
            "appear as OPR posts them (2027 had zero filings on 2027-01-02); "
            "a year with no results may simply not be posted yet.",
            "Filing types: RR registration, RA registration amendment, Q1-Q4 "
            "quarterly reports (*Y no activity, *T termination, *A amendment), "
            "MM/YY mid-year and year-end reports, with termination amendments "
            "such as 1@. Labels are returned as filed (or from the live "
            "constants list when the display field is absent).",
            "Rate limits: anonymous requests are throttled at 15/minute "
            "(900/hour) per IP; an API key raises this to 120/minute "
            "(7,200/hour). Over-limit responses are HTTP 429 with Retry-After. "
            "A lobby_search with match='any' makes three requests (client, "
            "registrant and lobbyist name queries).",
            "match='any' merges three name-field queries by filing UUID. API "
            "totals are per field and can overlap, so total_results is null "
            "and api_counts reports each query's total (an upper bound on "
            "unique filings); merged rows are sorted newest-posted first.",
            "The API caps page_size at 25 (live: page_size=100 returned 25 "
            "rows). An explicit `page` parameter (even page=1) is rejected "
            "with HTTP 400 unless at least one filter is present — the plugin "
            "omits page for an unfiltered first page and rejects page > 1 "
            "without query, year or filing_type.",
            "lda.senate.gov is retired: the OpenAPI documents deprecation on "
            "2026-01-09 and sunset on 2026-07-31, and the old host no longer "
            "resolves (live 2027-01-02). The plugin uses https://lda.gov/api/v1/ "
            "only. Usage is subject to the LDA API Terms of Service.",
            "Not legal advice or a compliance determination. Lobbying "
            "disclosure rules are fact-specific; consult counsel and verify "
            "against official records at lda.gov before drawing conclusions.",
        ],
        "notes": [
            "Live 2027-01-02: GET https://lda.gov/api/v1/ returned HTTP 200 "
            "JSON listing filings, contributions, registrants, clients, "
            "lobbyists, constants/filing/filingtypes, constants/filing/"
            "lobbyingactivityissues, constants/filing/governmententities and "
            "other constants endpoints (keyless).",
            "Live 2027-01-02: lda.senate.gov failed DNS resolution. The "
            "OpenAPI at https://lda.gov/api/openapi/v1/ states the old API at "
            "lda.senate.gov was deprecated 2026-01-09 and sunset on "
            "2026-07-31, with successor https://lda.gov/api/v1/.",
            "Live 2027-01-02: GET /api/v1/filings/?filing_year=2025&page_size=2 "
            "returned HTTP 200 {count:109259, next:'...page=2&page_size=2', "
            "previous:null, results:[{url, filing_uuid, filing_type:'RR', "
            "filing_type_display:'Registration', filing_year:2025, "
            "filing_period:'first_quarter', filing_period_display:'1st Quarter "
            "(Jan 1 - Mar 31)', filing_document_url:'https://lda.gov/filings/"
            "public/filing/<uuid>/print/', income:null, expenses:null, "
            "dt_posted:'2025-01-01T12:03:08-05:00', registrant:{id, url, "
            "house_registrant_id, name, ...}, client:{id, url, client_id, "
            "name, general_description, ...}, lobbying_activities:[{"
            "general_issue_code:'BUD', general_issue_code_display:'Budget/"
            "Appropriations', description:'...', lobbyists:[{lobbyist:{id, "
            "first_name, last_name, ...}, covered_position, new}], "
            "government_entities:[]}], conviction_disclosures:[], "
            "foreign_entities:[], affiliated_organizations:[]}]}.",
            "Live 2027-01-02: GET /api/v1/filings/4f33e46d-4018-4899-8926-"
            "c03bb9977ae2/ returned HTTP 200 with the same 30-key Filing "
            "shape as list rows; an unknown UUID returned HTTP 404 {'detail':"
            "'No Filing matches the given query.'} and a malformed UUID "
            "returned HTTP 404 {'detail':'Not found.'}.",
            "Live 2027-01-02: keyless access works with no Authorization "
            "header. A burst of about 15 requests in a minute returned HTTP "
            "429 {'detail':'Request was throttled. Expected available in 8 "
            "seconds.'}; the OpenAPI documents 15/minute (900/hour) anonymous "
            "and 120/minute (7,200/hour) with a Token key, plus Retry-After.",
            "Live 2027-01-02: page_size=100 returned 25 rows, so the API caps "
            "page_size at 25; default order for /filings/?filing_year=2025 "
            "was oldest-posted first (dt_posted 2025-01-01T12:03:08-05:00), "
            "while ordering=-dt_posted returned newest-posted first "
            "(dt_posted 2026-12-29T16:09:27-05:00). The plugin sends "
            "ordering=-dt_posted.",
            "Live 2027-01-02: GET /api/v1/filings/ and /api/v1/filings/"
            "?page_size=2 returned HTTP 200 (count 2,005,868), but "
            "/api/v1/filings/?page=1 with no filter returned HTTP 400 "
            "{'detail':'You must pass at least one query string parameter to "
            "filter the results and be able to paginate the results.'} — an "
            "explicit page parameter requires a filter. filing_year=2025 with "
            "page=1 returned HTTP 200. The plugin therefore omits `page` for "
            "an unfiltered first page.",
            "Live 2027-01-02: filing_year=2019 returned count 80,047 and "
            "filing_year=2008 returned count 94,010 (the API accepts older "
            "years; the plugin validates 2019..current year by design); "
            "filing_year=2027 returned count 0.",
            "Live 2027-01-02: filing_type=Q1 (2025) returned count 19,912; "
            "client_name=Google returned 90; lobbyist_name=Roberti returned "
            "283; registrant_name=COVENANT returned 3; filing_type=ZZ returned "
            "HTTP 400 {'filing_type':['Select a valid choice. ZZ is not one "
            "of the available choices.']}.",
            "Live 2027-01-02: GET /api/v1/constants/filing/filingtypes/ "
            "returned 50 {value, name} pairs (RR, RA, Q1-Q4, MM, YY and *Y / "
            "*T / *A / @ variants). The OpenAPI parameter enum for filing_type "
            "lists only RR, RA, Q1, Q1Y, 1T, 1TY, 1A and filing_year lists "
            "2021-2027, but the live API accepts the full constants list and "
            "earlier years; the plugin validates against the 50 live codes.",
            "Live 2027-01-02: GET /api/v1/registrants/?registrant_name=Google"
            "&page_size=3 returned count 1 with {id:320510, url, "
            "house_registrant_id:39479, name:'GOOGLE CLIENT SERVICES LLC', "
            "description:null, address_1, city:'Washington', state:'DC', "
            "country:'US', contact_name, contact_telephone, dt_updated}; "
            "unfiltered /registrants/?page_size=2 returned count 17,622 with "
            "id-ascending rows.",
            "Live 2027-01-02: GET /api/v1/clients/?client_name=Google"
            "&page_size=3 returned count 71 rows with client_id, name, "
            "general_description, state, country, effective_date and a nested "
            "registrant {id, name, ...}; the plugin does not call /clients/ "
            "directly (match='client' searches filings by client_name).",
            "Live 2027-01-02: https://lda.gov/filings/public/filing/"
            "4f33e46d-4018-4899-8926-c03bb9977ae2/print/ returned HTTP 200 "
            "text/html — the official filing document returned as url.",
            "Docs 2027-01-02: OpenAPI 3.0.2 at https://lda.gov/api/openapi/v1/ "
            "(the bare /api/openapi/v1 redirects 301 to the trailing slash) "
            "documents {count, next, previous, results} pagination, 25 results "
            "per page by default, the requirement of at least one query "
            "filter to paginate Filings beyond page 1, `Authorization: Token "
            "<key>` authentication, and 429/Retry-After throttling.",
            "Read-only HTTPS GET requests only, with a response size cap, no "
            "telemetry, no subprocesses and no disk writes.",
        ],
    }


# ── normalization ──────────────────────────────────────────────────────────────


def _filing_row(item: Mapping[str, Any]) -> dict[str, Any]:
    client = item.get("client") if isinstance(item.get("client"), Mapping) else {}
    registrant = (
        item.get("registrant") if isinstance(item.get("registrant"), Mapping) else {}
    )
    ftype = _text(item.get("filing_type"))
    return {
        "id": _text(item.get("filing_uuid")),
        "client_name": _text(client.get("name")),
        "client_id": _int(client.get("client_id")) or _int(client.get("id")),
        "registrant_name": _text(registrant.get("name")),
        "registrant_id": _int(registrant.get("id")),
        "filing_year": _int(item.get("filing_year")),
        "filing_period": _text(item.get("filing_period")),
        "filing_period_label": _text(item.get("filing_period_display")),
        "filing_type": ftype,
        "filing_type_label": _text(item.get("filing_type_display"))
        or (FILING_TYPES.get(ftype) if ftype else None),
        "income": _number(item.get("income")),
        "expenses": _number(item.get("expenses")),
        "dt_posted": _text(item.get("dt_posted")),
        "url": _safe_url(item.get("filing_document_url")),
    }


def _lobbyists_and_issues(
    activities: Any,
) -> tuple[list[str], list[dict[str, Any]]]:
    lobbyists: list[str] = []
    issues: list[dict[str, Any]] = []
    seen: set[tuple[str | None, str | None]] = set()
    if not isinstance(activities, (list, tuple)):
        return lobbyists, issues
    for activity in activities:
        if not isinstance(activity, Mapping):
            continue
        code = _text(activity.get("general_issue_code"))
        name = _text(activity.get("general_issue_code_display"))
        description = _text(activity.get("description"))
        key = (code, description)
        if (code or name or description) and key not in seen:
            seen.add(key)
            issues.append({"code": code, "name": name, "description": description})
        for entry in activity.get("lobbyists") or []:
            if not isinstance(entry, Mapping):
                continue
            person = _person_name(entry.get("lobbyist"))
            if person and person not in lobbyists:
                lobbyists.append(person)
    return lobbyists, issues


def _foreign_entities(value: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not isinstance(value, (list, tuple)):
        return rows
    for item in value:
        if not isinstance(item, Mapping):
            continue
        rows.append(
            {
                "name": _text(item.get("name")),
                "country": _text(item.get("country")),
                "contribution": _number(item.get("contribution")),
                "ownership_percentage": _number(item.get("ownership_percentage")),
            }
        )
    return rows


def _affiliated_organizations(value: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not isinstance(value, (list, tuple)):
        return rows
    for item in value:
        if not isinstance(item, Mapping):
            continue
        rows.append(
            {"name": _text(item.get("name")), "url": _safe_url(item.get("url"))}
        )
    return rows


def _conviction_disclosures(value: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not isinstance(value, (list, tuple)):
        return rows
    for item in value:
        if not isinstance(item, Mapping):
            continue
        rows.append(
            {
                "lobbyist": _person_name(item.get("lobbyist"))
                or _text(item.get("name")),
                "date": _text(item.get("date")),
                "description": _clip(_strip_html(item.get("description")), 300)
                or None,
            }
        )
    return rows


def _filing_detail(item: Mapping[str, Any], *, requested_uuid: str) -> dict[str, Any]:
    client = item.get("client") if isinstance(item.get("client"), Mapping) else {}
    registrant = (
        item.get("registrant") if isinstance(item.get("registrant"), Mapping) else {}
    )
    ftype = _text(item.get("filing_type"))
    lobbyists, issues = _lobbyists_and_issues(item.get("lobbying_activities"))
    income = _number(item.get("income"))
    expenses = _number(item.get("expenses"))
    filing_uuid = _text(item.get("filing_uuid")) or requested_uuid
    url = _safe_url(item.get("filing_document_url")) or PUBLIC_FILING_TEMPLATE.format(
        filing_uuid=filing_uuid
    )
    notes: list[str] = []
    if income is None and expenses is None:
        notes.append(
            "No income or expenses reported on this filing (typical for LD1 "
            "registrations and no-activity reports); null means not reported, "
            "not zero."
        )
    else:
        notes.append(
            "Income and expenses are self-reported on the filing; verify the "
            "official document at url. Null means not reported, not zero."
        )
    if ftype and "A" in ftype:
        notes.append(
            "This is an amendment filing; check whether it supersedes an "
            "earlier filing for the same registrant, client and period."
        )
    if ftype and ftype.endswith("Y"):
        notes.append(
            "No-activity filing: the registrant reported no lobbying activity "
            "for the period."
        )
    return {
        "ok": True,
        "id": filing_uuid,
        "client": _text(client.get("name")),
        "client_id": _int(client.get("client_id")) or _int(client.get("id")),
        "client_description": _text(client.get("general_description")),
        "client_state": _text(client.get("state")),
        "client_country": _text(client.get("country")),
        "registrant": _text(registrant.get("name")),
        "registrant_id": _int(registrant.get("id")),
        "house_registrant_id": _int(registrant.get("house_registrant_id")),
        "registrant_description": _text(registrant.get("description")),
        "year": _int(item.get("filing_year")),
        "period": _text(item.get("filing_period")),
        "period_label": _text(item.get("filing_period_display")),
        "type": ftype,
        "type_label": _text(item.get("filing_type_display"))
        or (FILING_TYPES.get(ftype) if ftype else None),
        "income": income,
        "expenses": expenses,
        "expenses_method": _text(item.get("expenses_method")),
        "expenses_method_label": _text(item.get("expenses_method_display")),
        "lobbyists": lobbyists,
        "lobbyist_count": len(lobbyists),
        "issues": issues,
        "issue_count": len(issues),
        "posted_by": _text(item.get("posted_by_name")),
        "dt_posted": _text(item.get("dt_posted")),
        "termination_date": _text(item.get("termination_date")),
        "foreign_entities": _foreign_entities(item.get("foreign_entities")),
        "affiliated_organizations": _affiliated_organizations(
            item.get("affiliated_organizations")
        ),
        "conviction_disclosures": _conviction_disclosures(
            item.get("conviction_disclosures")
        ),
        "url": url,
        "api_url": _safe_url(item.get("url")),
        "notes": notes,
        "attribution": ATTRIBUTION,
        "fetched_at": _utc_now_iso(),
    }


def _registrant_row(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": _int(item.get("id")),
        "name": _text(item.get("name")),
        "house_registrant_id": _int(item.get("house_registrant_id")),
        "description": _text(item.get("description")),
        "city": _text(item.get("city")),
        "state": _text(item.get("state")),
        "country": _text(item.get("country")),
        "contact_name": _text(item.get("contact_name")),
        "dt_updated": _text(item.get("dt_updated")),
        "url": _safe_url(item.get("url")),
    }


def _posted_key(row: Mapping[str, Any]) -> float:
    raw = row.get("dt_posted")
    if not raw:
        return float("-inf")
    try:
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return float("-inf")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


# ── search ─────────────────────────────────────────────────────────────────────


def _fetch_page(
    base: Mapping[str, Any],
    *,
    timeout: float,
    key: str,
) -> dict[str, Any]:
    url = FILINGS_URL + "?" + urllib.parse.urlencode(dict(base))
    data = _get_json(url, timeout=timeout, key=key)
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise LobbyDeskError(
            "Senate LDA API returned an unexpected filings response shape.",
            reason="invalid_response",
        )
    return data


def search(
    services: Services,
    *,
    query: Any = None,
    match: Any = "any",
    year: Any = None,
    filing_type: Any = None,
    limit: Any = DEFAULT_LIMIT,
    page: Any = DEFAULT_PAGE,
) -> dict[str, Any]:
    q = _clean_query(query)
    resolved_match = _clean_match(match)
    yr = _clean_year(year)
    ftype = _clean_filing_type(filing_type)
    lim = _clean_limit(limit)
    pg = _clean_page(page)
    if pg > 1 and q is None and yr is None and ftype is None:
        raise LobbyDeskError(
            "page > 1 requires at least one filter (query, year or "
            "filing_type); the Senate LDA API only paginates filtered filings.",
            reason="invalid_page",
        )
    key, _source = _key_info(services)
    timeout = float(timeout_seconds(services))

    has_filter = q is not None or yr is not None or ftype is not None
    base: dict[str, Any] = {
        "page_size": lim,
        "ordering": "-dt_posted",
    }
    # The API rejects an explicit `page` parameter (even page=1) unless at
    # least one filter is present; omit it for an unfiltered first page.
    if has_filter:
        base["page"] = pg
    if yr is not None:
        base["filing_year"] = yr
    if ftype:
        base["filing_type"] = ftype

    notes: list[str] = []
    api_counts: dict[str, int | None] | None = None
    if q is None and resolved_match != "any":
        notes.append("match is ignored when query is omitted; searched all filings.")
    if q is None:
        data = _fetch_page(base, timeout=timeout, key=key)
        rows = [_filing_row(item) for item in data["results"] if isinstance(item, Mapping)]
        results = rows[:lim]
        total_results: int | None = _int(data.get("count"))
        if total_results is None:
            total_results = 0
        has_more = bool(data.get("next"))
    elif resolved_match == "any":
        merged: dict[str, dict[str, Any]] = {}
        api_counts = {}
        has_more = False
        for label in ("client", "registrant", "lobbyist"):
            params = dict(base)
            params[MATCH_FIELDS[label]] = q
            data = _fetch_page(params, timeout=timeout, key=key)
            api_counts[label] = _int(data.get("count"))
            has_more = has_more or bool(data.get("next"))
            for item in data["results"]:
                if not isinstance(item, Mapping):
                    continue
                row = _filing_row(item)
                key_id = row["id"] if row["id"] else f"__row{len(merged)}"
                merged.setdefault(key_id, row)
        rows = sorted(merged.values(), key=_posted_key, reverse=True)
        results = rows[:lim]
        total_results = None
        notes.append(
            "match='any' ran three name queries (client_name, registrant_name, "
            f"lobbyist_name) and merged {len(rows)} unique filings; API totals: "
            f"client={api_counts['client']}, registrant={api_counts['registrant']}, "
            f"lobbyist={api_counts['lobbyist']} (per-field, can overlap)."
        )
        if len(rows) > lim:
            notes.append(f"Trimmed to limit {lim}.")
    else:
        params = dict(base)
        params[MATCH_FIELDS[resolved_match]] = q
        data = _fetch_page(params, timeout=timeout, key=key)
        rows = [_filing_row(item) for item in data["results"] if isinstance(item, Mapping)]
        results = rows[:lim]
        total_results = _int(data.get("count"))
        if total_results is None:
            total_results = 0
        has_more = bool(data.get("next"))

    if not results:
        notes.append("No filings matched the search.")
    elif q is None and len(rows) > lim:
        notes.append(
            f"Senate LDA API returned {len(rows)} filings on this page; trimmed "
            f"to limit {lim}."
        )

    return {
        "ok": True,
        "query": q,
        "match": resolved_match,
        "year": yr,
        "filing_type": ftype,
        "limit": lim,
        "page": pg,
        "count": len(results),
        "total_results": total_results,
        "has_more": has_more,
        "api_counts": api_counts,
        "results": results,
        "notes": notes,
        "attribution": ATTRIBUTION,
        "fetched_at": _utc_now_iso(),
    }


# ── detail ─────────────────────────────────────────────────────────────────────


def detail(services: Services, *, id: Any) -> dict[str, Any]:
    filing_uuid = _clean_uuid(id)
    key, _source = _key_info(services)
    timeout = float(timeout_seconds(services))
    url = FILING_URL_TEMPLATE.format(filing_uuid=filing_uuid)
    try:
        item = _get_json(url, timeout=timeout, key=key)
    except LobbyDeskError as exc:
        if exc.reason == "not_found":
            raise LobbyDeskError(
                f"No LDA filing found for id {filing_uuid}. The id must be the "
                "filing UUID returned by lobby_search; the Senate LDA API "
                "answers unknown or malformed UUIDs with HTTP 404.",
                reason="not_found",
                status=exc.status,
            ) from exc
        raise
    if not isinstance(item, dict) or not any(
        field in item for field in ("filing_uuid", "filing_type", "filing_year")
    ):
        raise LobbyDeskError(
            "Senate LDA API returned an unexpected filing response shape.",
            reason="invalid_response",
        )
    return _filing_detail(item, requested_uuid=filing_uuid)


# ── registrants ────────────────────────────────────────────────────────────────


def registrants(
    services: Services,
    *,
    query: Any = None,
    limit: Any = DEFAULT_LIMIT,
    page: Any = DEFAULT_PAGE,
) -> dict[str, Any]:
    q = _clean_query(query)
    lim = _clean_limit(limit)
    pg = _clean_page(page)
    key, _source = _key_info(services)
    timeout = float(timeout_seconds(services))

    params: dict[str, Any] = {"page": pg, "page_size": lim}
    if q:
        params["registrant_name"] = q
    url = REGISTRANTS_URL + "?" + urllib.parse.urlencode(params)
    data = _get_json(url, timeout=timeout, key=key)
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise LobbyDeskError(
            "Senate LDA API returned an unexpected registrants response shape.",
            reason="invalid_response",
        )
    raw = [item for item in data["results"] if isinstance(item, Mapping)]
    rows = [_registrant_row(item) for item in raw]
    results = rows[:lim]
    total_results = _int(data.get("count"))
    if total_results is None:
        total_results = 0
    notes: list[str] = []
    if not results:
        notes.append(
            "No registrants matched the query." if q else "No registrants were returned."
        )
    if len(raw) > lim:
        notes.append(
            f"Senate LDA API returned {len(raw)} registrants on this page; "
            f"trimmed to limit {lim}."
        )
    return {
        "ok": True,
        "query": q,
        "limit": lim,
        "page": pg,
        "count": len(results),
        "total_results": total_results,
        "has_more": bool(data.get("next")),
        "results": results,
        "notes": notes,
        "attribution": ATTRIBUTION,
        "fetched_at": _utc_now_iso(),
    }
