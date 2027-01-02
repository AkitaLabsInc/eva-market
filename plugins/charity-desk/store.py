"""Core service for the charity-desk plugin.

US nonprofit lookup through the keyless ProPublica Nonprofit Explorer API v2:

- ``GET /api/v2/search.json?q=&page=&state[id]=`` — organization search
  (zero-indexed pages, 25 rows per page; search hits carry no financial data).
- ``GET /api/v2/organizations/{ein}.json`` — organization profile plus
  ``filings_with_data`` and ``filings_without_data`` (there is no separate
  filings endpoint: ``/organizations/{ein}/filings.json`` 404s).

Production uses only the Python standard library (urllib) with HTTPS-only
requests, a descriptive User-Agent, a per-request timeout and a response size
cap. No API key, telemetry, subprocesses or disk writes.
"""

from __future__ import annotations

import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Mapping

from hermes_sdk import Services

PLUGIN_NAME = "charity-desk"
VERSION = "0.1.0"
TOOLSET = "charity-desk"
VERIFIED_ON = "2027-01-02"

DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 60
MAX_BODY_BYTES = 4 * 1024 * 1024
USER_AGENT = (
    "Eva Charity Desk/0.1 (+https://github.com/AkitaLabsInc/eva-market) "
    "(contact@example.invalid)"
)

DEFAULT_LIMIT = 10
MAX_LIMIT = 25
API_PER_PAGE = 25
MAX_QUERY_CHARS = 200
MAX_PAGE = 1000
DEFAULT_PAGE = 0

FORM_TYPE_LABELS = {0: "990", 1: "990-EZ", 2: "990-PF"}
FORM_TYPE_TEXT = {
    "990": "990",
    "990EZ": "990-EZ",
    "990PF": "990-PF",
    "990T": "990-T",
}

US_STATE_CODES = frozenset(
    {
        "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID",
        "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS",
        "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK",
        "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV",
        "WI", "WY", "DC", "PR", "VI", "GU", "AS", "MP",
    }
)

# ── endpoints ──────────────────────────────────────────────────────────────────

API_ROOT = "https://projects.propublica.org/nonprofits/api/v2"
SEARCH_URL = f"{API_ROOT}/search.json"
ORGANIZATION_URL = f"{API_ROOT}/organizations/{{ein}}.json"
FILINGS_URL_LEGACY = f"{API_ROOT}/organizations/{{ein}}/filings.json"
SITE_ORGANIZATION_URL = (
    "https://projects.propublica.org/nonprofits/organizations/{ein}"
)
API_DOCS_URL = "https://projects.propublica.org/nonprofits/api"
DATA_TERMS_URL = "https://www.propublica.org/about/propublica-data-terms-of-use"

ATTRIBUTION = (
    "Source: ProPublica Nonprofit Explorer API v2 "
    "(https://projects.propublica.org/nonprofits/api) — IRS Exempt Organizations "
    "data (Business Master File, Form 990 filings and Annual Extract). Cite "
    "ProPublica Nonprofit Explorer and the organization's EIN page."
)

_EIN_RE = re.compile(r"^\d{9}$")
_EIN_HYPHEN_RE = re.compile(r"^\d{2}-\d{7}$")


class CharityError(RuntimeError):
    """One Nonprofit Explorer request or input that could not be answered."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        status: int | None = None,
        payload: Any = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status
        self.payload = payload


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
    """Parse a reported dollar figure without inventing precision."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    if number.is_integer():
        return int(number)
    return number


def _safe_url(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text or len(text) > 700:
        return None
    if not text.lower().startswith(("http://", "https://")):
        return None
    return text


def _ein_text(value: Any, strein: Any = None) -> str | None:
    """Return a zero-padded 9-digit EIN string from an API value."""
    if strein is not None:
        digits = re.sub(r"\D", "", str(strein))
        if len(digits) == 9:
            return digits
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit() and len(text) <= 9:
        return text.zfill(9)
    return None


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
        for key in ("message", "detail", "error", "msg"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value, 300)
            if isinstance(value, (dict, list)) and value:
                try:
                    return _clip(json.dumps(value, ensure_ascii=False), 300)
                except Exception:
                    return _clip(str(value), 300)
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
    api_name: str = "ProPublica Nonprofit Explorer",
) -> Any:
    """Send one HTTPS request and return parsed JSON, or raise :class:`CharityError`."""
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise CharityError(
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
        detail = _error_message(error_raw) or str(
            getattr(exc, "reason", "") or "request failed"
        )
        reason = (
            "rate_limited"
            if status == 429
            else ("not_found" if status == 404 else "http_error")
        )
        raise CharityError(
            f"{api_name} request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
            payload=_json_or_none(error_raw),
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise CharityError(
            f"{api_name} request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise CharityError(
            f"{api_name} response exceeded the size cap.",
            reason="response_too_large",
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CharityError(
            f"{api_name} returned invalid JSON.", reason="invalid_response"
        ) from exc


# ── validation ─────────────────────────────────────────────────────────────────


def _clean_query(value: Any) -> str:
    if value is None:
        raise CharityError("query must not be empty.", reason="invalid_query")
    text = " ".join(str(value).split())
    if not text:
        raise CharityError("query must not be empty.", reason="invalid_query")
    if len(text) > MAX_QUERY_CHARS:
        raise CharityError(
            f"query must be {MAX_QUERY_CHARS} characters or fewer.",
            reason="invalid_query",
        )
    return text


def _clean_state(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().upper()
    if not text:
        return None
    if text not in US_STATE_CODES:
        raise CharityError(
            "state must be a 2-letter USPS code (e.g. NY, CA, TX).",
            reason="invalid_state",
        )
    return text


def _clean_page(value: Any) -> int:
    if value is None:
        return DEFAULT_PAGE
    if isinstance(value, bool):
        raise CharityError(
            f"page must be an integer between 0 and {MAX_PAGE}.",
            reason="invalid_page",
        )
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise CharityError(
            f"page must be an integer between 0 and {MAX_PAGE}.",
            reason="invalid_page",
        ) from exc
    if number < 0 or number > MAX_PAGE:
        raise CharityError(
            f"page must be between 0 and {MAX_PAGE} (pages are zero-indexed).",
            reason="invalid_page",
        )
    return number


def _clean_limit(value: Any) -> int:
    if value is None:
        return DEFAULT_LIMIT
    if isinstance(value, bool):
        raise CharityError(
            f"limit must be an integer between 1 and {MAX_LIMIT}.",
            reason="invalid_limit",
        )
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise CharityError(
            f"limit must be an integer between 1 and {MAX_LIMIT}.",
            reason="invalid_limit",
        ) from exc
    if number < 1 or number > MAX_LIMIT:
        raise CharityError(
            f"limit must be between 1 and {MAX_LIMIT}.",
            reason="invalid_limit",
        )
    return number


def _clean_ein(value: Any) -> str:
    text = str(value if value is not None else "").strip()
    if _EIN_HYPHEN_RE.match(text):
        text = text.replace("-", "")
    if not _EIN_RE.match(text):
        raise CharityError(
            "ein must be 9 digits, e.g. 142007220 or 14-2007220.",
            reason="invalid_ein",
        )
    return text


# ── status ─────────────────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    timeout = timeout_seconds(services)
    return {
        "ok": True,
        "plugin": PLUGIN_NAME,
        "version": VERSION,
        "toolset": TOOLSET,
        "keyless": True,
        "verified_on": VERIFIED_ON,
        "source": "ProPublica Nonprofit Explorer API v2 (IRS Exempt Organizations data)",
        "endpoints": {
            "search": SEARCH_URL + "?q=&page=&state[id]=",
            "organization": ORGANIZATION_URL.format(ein="{ein}"),
            "organization_page": SITE_ORGANIZATION_URL.format(ein="{ein}"),
            "api_docs": API_DOCS_URL,
            "data_terms": DATA_TERMS_URL,
        },
        "coverage": (
            "U.S. nonprofits and tax-exempt organizations in the IRS Exempt "
            "Organizations Business Master File and Form 990 / 990-EZ / 990-PF "
            "filings, as compiled by ProPublica Nonprofit Explorer. Search covers "
            "profile records (name, EIN, city, state, NTEE code); financial detail "
            "depends on which filings ProPublica has extracted data for."
        ),
        "limits": {
            "default_search_limit": DEFAULT_LIMIT,
            "max_search_limit": MAX_LIMIT,
            "api_results_per_page": API_PER_PAGE,
            "max_query_chars": MAX_QUERY_CHARS,
            "ein_digits": 9,
            "search_page_zero_indexed": True,
            "max_page": MAX_PAGE,
        },
        "timeout_seconds": timeout,
        "attribution": ATTRIBUTION,
        "caveats": [
            "Data comes from IRS filings via ProPublica Nonprofit Explorer (IRS "
            "Exempt Organizations Business Master File, Form 990/990-EZ/990-PF "
            "filings and the IRS Annual Extract). Coverage is U.S. tax-exempt "
            "organizations; foreign charities and non-filers may be absent, and "
            "financial data lags the organization's fiscal year.",
            "Financial figures are self-reported by the organization on its IRS "
            "return; they may be amended, restated, misclassified or missing, and "
            "are not audited or verified by this plugin. Null means the figure was "
            "not available — never infer or invent a number.",
            "Filings without extracted data exist only as PDFs (pdf_url) and carry "
            "null revenue/expenses/assets/liabilities. ProPublica's filing PDF "
            "download links are rate limited.",
            "The API returns EINs as integers (leading zeros trimmed); this plugin "
            "returns zero-padded 9-digit EIN strings and accepts EIN or "
            "XX-XXXXXXX on charity_detail.",
            "Search matches are fuzzy and ordered by ProPublica's relevance score; "
            "confirm the organization by EIN, city/state and its filings before "
            "relying on a match.",
            "Not legal, tax, accounting or charity-rating advice. Deductibility "
            "depends on the organization's subsection and the donor's "
            "circumstances (e.g. 501(c)(3) vs 501(c)(4)). Verify the EIN with the "
            "IRS Tax Exempt Organization Search and review official filings, "
            "audited financials and state charity registration before donating.",
            "ProPublica documents the API as a work in progress and subject to "
            "change; usage is subject to ProPublica's Data Terms of Use.",
            "Subsection labels are derived for readability from IRS subsection "
            "codes (501(c)(n); 92 -> 4947(a)(1)); the raw code is returned as "
            "subsection_code.",
        ],
        "notes": [
            "Live 2027-01-02: GET /api/v2/search.json?q=propublica returned HTTP "
            "200 {total_results:6, organizations:[{ein,strein,name,sub_name,city,"
            "state,ntee_code,raw_ntee_code,subseccd,has_subseccd,have_filings,"
            "have_extracts,have_pdfs,score}], num_pages:1, cur_page:0, "
            "page_offset:0, per_page:25, search_query, selected_state, ...}; "
            "adding state[id]=NY narrowed the same query to 1 result "
            "(selected_state:'NY').",
            "Live 2027-01-02: page=2 beyond num_pages=1 returned HTTP 404 with a "
            "JSON body {total_results, organizations:[], num_pages, cur_page:2, "
            "per_page:25, ...}; the plugin treats that as an empty out-of-range "
            "page with a note.",
            "Live 2027-01-02: state[id]=XX (not a state) was silently ignored by "
            "the API and returned all 6 results; the plugin validates 2-letter "
            "USPS state codes before calling.",
            "Live 2027-01-02: GET /api/v2/organizations/142007220.json returned "
            "HTTP 200 {organization:{...}, filings_with_data:[14 rows], "
            "filings_without_data:[4 rows], data_source, api_version:2}. "
            "organization carries ein, name, address, city, state, zipcode, "
            "subsection_code, ntee_code, ruling_date and BMF amount fields; "
            "filings_with_data rows carry tax_prd, tax_prd_yr, formtype, pdf_url, "
            "totrevenue, totfuncexpns, totassetsend, totliabend; "
            "filings_without_data rows carry tax_prd, tax_prd_yr, formtype, "
            "formtype_str and pdf_url only.",
            "Live 2027-01-02: GET /api/v2/organizations/000000000.json returned "
            "HTTP 200 with organization {id:0, ein:0, name:'Unknown Organization'} "
            "and placeholder filings; the plugin maps this placeholder to "
            "not_found.",
            "Live 2027-01-02: GET /api/v2/organizations/142007220/filings.json "
            "returned HTTP 404 ('Not Found'); filings are embedded in the "
            "organization response, so no separate filings request is made.",
            "Live 2027-01-02: the Nonprofit Explorer website page "
            "https://projects.propublica.org/nonprofits/organizations/142007220 "
            "answered HTTP 403 to curl from this host (bot protection) while API "
            "responses were HTTP 200; the plugin returns the canonical page URL "
            "and never fetches it.",
            "API changelog: results per search page were reduced from 100 to 25 on "
            "2023-09-12 and the v1 API was removed on 2023-07-13; pages are "
            "zero-indexed (page=0 is the first page).",
            "No API keys are used; read-only HTTPS GET requests only, with a "
            "response size cap, no telemetry, no subprocesses, no disk writes.",
        ],
    }


# ── normalization ──────────────────────────────────────────────────────────────


def _org_summary(item: Mapping[str, Any]) -> dict[str, Any]:
    ein = _ein_text(item.get("ein"), item.get("strein"))
    return {
        "ein": ein,
        "name": _text(item.get("name")),
        "city": _text(item.get("city")),
        "state": _text(item.get("state")),
        "ntee_code": _text(item.get("ntee_code")),
        "url": SITE_ORGANIZATION_URL.format(ein=ein) if ein else None,
    }


def _subsection_label(code: int | None) -> str | None:
    if code is None:
        return None
    if code == 92:
        return "4947(a)(1)"
    if 1 <= code <= 29:
        return f"501(c)({code})"
    return None


def _form_label(formtype: Any, formtype_str: Any = None) -> str | None:
    code = _int(formtype)
    if code in FORM_TYPE_LABELS:
        return FORM_TYPE_LABELS[code]
    text = _text(formtype_str)
    if text:
        key = text.upper().replace("-", "").replace(" ", "")
        if key in FORM_TYPE_TEXT:
            return FORM_TYPE_TEXT[key]
        return text
    return str(code) if code is not None else None


def _filing_row(item: Mapping[str, Any], *, with_data: bool) -> dict[str, Any]:
    return {
        "year": _int(item.get("tax_prd_yr")),
        "tax_period": _int(item.get("tax_prd")),
        "form": _form_label(item.get("formtype"), item.get("formtype_str")),
        "pdf_url": _safe_url(item.get("pdf_url")),
        "revenue": _number(item.get("totrevenue")) if with_data else None,
        "expenses": _number(item.get("totfuncexpns")) if with_data else None,
        "assets": _number(item.get("totassetsend")) if with_data else None,
        "liabilities": _number(item.get("totliabend")) if with_data else None,
    }


def _normalize_filings(data: Mapping[str, Any]) -> tuple[list[dict[str, Any]], int, int]:
    rows: dict[tuple[Any, Any], dict[str, Any]] = {}
    with_data = 0
    without_data = 0
    for item in data.get("filings_with_data") or []:
        if not isinstance(item, Mapping):
            continue
        row = _filing_row(item, with_data=True)
        key = (row["tax_period"] if row["tax_period"] is not None else row["year"], row["form"])
        if key not in rows:
            rows[key] = row
            with_data += 1
    for item in data.get("filings_without_data") or []:
        if not isinstance(item, Mapping):
            continue
        row = _filing_row(item, with_data=False)
        key = (row["tax_period"] if row["tax_period"] is not None else row["year"], row["form"])
        if key in rows:
            continue
        rows[key] = row
        without_data += 1
    ordered = sorted(
        rows.values(),
        key=lambda row: (row["year"] or 0, row["tax_period"] or 0),
        reverse=True,
    )
    return ordered, with_data, without_data


def _is_unknown_org(org: Mapping[str, Any]) -> bool:
    if _int(org.get("ein")) in (0, None):
        return True
    return _int(org.get("id")) == 0


def _normalize_org_detail(
    data: Mapping[str, Any], *, requested_ein: str
) -> dict[str, Any]:
    org = data.get("organization")
    org = org if isinstance(org, Mapping) else {}
    ein = _ein_text(org.get("ein"), org.get("strein")) or requested_ein
    subsection_code = _int(org.get("subsection_code"))
    filings, with_data, without_data = _normalize_filings(data)
    notes: list[str] = []
    if not filings:
        notes.append("No filings were returned for this organization.")
    elif with_data == 0:
        notes.append(
            "Filings are available only as PDFs without extracted financial "
            "figures; revenue, expenses, assets and liabilities are null."
        )
    else:
        notes.append(
            "Financial figures are self-reported on the listed IRS forms and are "
            "not audited or verified by this plugin; null means no extracted "
            "value was available."
        )
    return {
        "ok": True,
        "ein": ein,
        "name": _text(org.get("name")),
        "address": _text(org.get("address")),
        "city": _text(org.get("city")),
        "state": _text(org.get("state")),
        "zip": _text(org.get("zipcode")),
        "ntee_code": _text(org.get("ntee_code")),
        "subsection": _subsection_label(subsection_code),
        "subsection_code": subsection_code,
        "ruling_date": _text(org.get("ruling_date")),
        "filings": filings,
        "filing_count": len(filings),
        "filings_with_figures": with_data,
        "filings_pdf_only": without_data,
        "url": SITE_ORGANIZATION_URL.format(ein=ein),
        "notes": notes,
        "attribution": ATTRIBUTION,
        "fetched_at": _utc_now_iso(),
    }


# ── search ─────────────────────────────────────────────────────────────────────


def search(
    services: Services,
    *,
    query: Any,
    state: Any = None,
    page: Any = DEFAULT_PAGE,
    limit: Any = DEFAULT_LIMIT,
) -> dict[str, Any]:
    q = _clean_query(query)
    state_code = _clean_state(state)
    page_number = _clean_page(page)
    lim = _clean_limit(limit)
    timeout = timeout_seconds(services)

    params: dict[str, Any] = {"q": q, "page": page_number}
    if state_code:
        params["state[id]"] = state_code
    url = SEARCH_URL + "?" + urllib.parse.urlencode(params)

    out_of_range = False
    try:
        data = fetch_json(
            "GET", url, timeout=timeout, api_name="ProPublica Nonprofit Explorer"
        )
    except CharityError as exc:
        payload = exc.payload
        if (
            exc.status == 404
            and isinstance(payload, dict)
            and isinstance(payload.get("organizations"), list)
            and "total_results" in payload
        ):
            data = payload
            out_of_range = True
        else:
            raise
    if not isinstance(data, dict) or not isinstance(data.get("organizations"), list):
        raise CharityError(
            "ProPublica Nonprofit Explorer returned an unexpected response shape.",
            reason="invalid_response",
        )

    raw_orgs = [item for item in data["organizations"] if isinstance(item, Mapping)]
    results = [_org_summary(item) for item in raw_orgs[:lim]]
    total_results = _int(data.get("total_results"))
    if total_results is None:
        total_results = 0
    num_pages = _int(data.get("num_pages"))
    cur_page = _int(data.get("cur_page"))
    if cur_page is None:
        cur_page = page_number
    per_page = _int(data.get("per_page")) or API_PER_PAGE

    notes: list[str] = []
    if out_of_range:
        last = f" ({num_pages} page(s))" if num_pages is not None else ""
        notes.append(
            f"Page {page_number} is beyond the last page{last}; no organizations "
            f"were returned (total_results: {total_results})."
        )
    elif not results:
        notes.append("No organizations matched the search.")
    if len(raw_orgs) > lim:
        notes.append(
            f"ProPublica returned {len(raw_orgs)} organizations on this page; "
            f"trimmed to limit {lim}."
        )

    return {
        "ok": True,
        "query": q,
        "state": state_code,
        "page": page_number,
        "limit": lim,
        "count": len(results),
        "total_results": total_results,
        "num_pages": num_pages,
        "cur_page": cur_page,
        "api_per_page": per_page,
        "results": results,
        "notes": notes,
        "attribution": ATTRIBUTION,
        "fetched_at": _utc_now_iso(),
    }


# ── detail ─────────────────────────────────────────────────────────────────────


def detail(services: Services, ein: Any) -> dict[str, Any]:
    clean = _clean_ein(ein)
    timeout = timeout_seconds(services)
    data = fetch_json(
        "GET",
        ORGANIZATION_URL.format(ein=clean),
        timeout=timeout,
        api_name="ProPublica Nonprofit Explorer",
    )
    if not isinstance(data, dict) or not isinstance(data.get("organization"), dict):
        raise CharityError(
            "ProPublica Nonprofit Explorer returned an unexpected response shape.",
            reason="invalid_response",
        )
    org = data["organization"]
    if _is_unknown_org(org):
        raise CharityError(
            f"No organization found for EIN {clean}: ProPublica returned its "
            "'Unknown Organization' placeholder. The EIN may not be in Nonprofit "
            "Explorer.",
            reason="not_found",
        )
    return _normalize_org_detail(data, requested_ein=clean)
