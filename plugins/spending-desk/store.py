"""Core service for the spending-desk plugin.

US federal spending transparency through the keyless USAspending API v2:

- ``POST /api/v2/search/spending_by_award/`` — award search (contracts or grants;
  USAspending only accepts award type codes from one group per request, so
  ``award_type="both"`` issues one request per group and merges the rows).
- ``POST /api/v2/search/spending_by_category/awarding_agency/`` — agency totals
  (the category is part of the path; a body-only ``category`` field 404s).
- ``GET  /api/v2/awards/{generated_unique_award_id}/`` — one award's detail.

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
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping

from hermes_sdk import Services

PLUGIN_NAME = "spending-desk"
VERSION = "0.1.0"
TOOLSET = "spending-desk"
VERIFIED_ON = "2027-01-02"

DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 60
MAX_BODY_BYTES = 4 * 1024 * 1024
USER_AGENT = (
    "Eva Spending Desk/0.1 (+https://github.com/AkitaLabsInc/eva-market) "
    "(contact@example.invalid)"
)

DEFAULT_LIMIT = 10
MAX_LIMIT = 25
DEFAULT_AGENCY_LIMIT = 10
MAX_AGENCY_LIMIT = 15
MAX_QUERY_CHARS = 200
MAX_DESCRIPTION_CHARS = 240
DEFAULT_WINDOW_DAYS = 90

CONTRACT_CODES = ("A", "B", "C", "D")
GRANT_CODES = ("02", "03", "04", "05")
AWARD_TYPE_CHOICES = ("contracts", "grants", "both")
AWARD_TYPE_CODES = {"contracts": CONTRACT_CODES, "grants": GRANT_CODES}
AWARD_TYPE_LABELS = {
    "contracts": "Contracts (A, B, C, D)",
    "grants": "Grants (02, 03, 04, 05)",
    "both": "Contracts + grants (two requests)",
}

EARLIEST_SEARCH_DATE = date(2007, 10, 1)
EARLIEST_SEARCH_DATE_TEXT = "2007-10-01"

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

API_ROOT = "https://api.usaspending.gov/api/v2"
SPENDING_BY_AWARD_URL = f"{API_ROOT}/search/spending_by_award/"
SPENDING_BY_CATEGORY_URL = (
    f"{API_ROOT}/search/spending_by_category/{{category}}/"
)
AWARD_DETAIL_URL = f"{API_ROOT}/awards/{{award_id}}/"
AGENCY_REFERENCE_URL = f"{API_ROOT}/references/agency/{{agency_id}}/"
AGENCY_REFERENCE_LIST_URL = f"{API_ROOT}/reference/agency/?page=1"
AWARD_PAGE_URL = "https://www.usaspending.gov/award/{award_id}"
DOCS_URL = "https://api.usaspending.gov/docs/intro-tutorial"

SEARCH_FIELDS = (
    "Award ID",
    "Recipient Name",
    "Award Amount",
    "Awarding Agency",
    "Awarding Sub Agency",
    "Start Date",
    "End Date",
    "Description",
    "recipient_id",
    "award_id",
)

ATTRIBUTION = (
    "Federal spending data from USAspending.gov (U.S. Department of the Treasury, "
    "Bureau of the Fiscal Service) — https://www.usaspending.gov. Award amounts "
    "are reported obligations for prime awards; cite the award URL and the "
    "retrieval date."
)

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,159}$")
_GENERATED_ID_RE = re.compile(r"^[A-Z][A-Z0-9]*_")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class SpendingError(RuntimeError):
    """One USAspending request or input that could not be answered."""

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


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_today() -> date:
    return _utc_now().date()


def _utc_now_iso() -> str:
    return _utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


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


def _amount(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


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
        return json.loads(raw[:65536].decode("utf-8", "replace"))
    except Exception:
        return None


def fetch_json(
    method: str,
    url: str,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    headers: Mapping[str, str] | None = None,
    body: Any = None,
    api_name: str = "USAspending API",
) -> Any:
    """Send one HTTPS request and return parsed JSON, or raise :class:`SpendingError`."""
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise SpendingError(
            f"Refusing a request that is not HTTPS ({api_name}).",
            reason="invalid_url",
        )
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
    data: bytes | None = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(
        url, data=data, headers=request_headers, method=method.upper()
    )
    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        try:
            error_raw = exc.read(65536)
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
        raise SpendingError(
            f"{api_name} request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
            payload=_json_or_none(error_raw),
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise SpendingError(
            f"{api_name} request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise SpendingError(
            f"{api_name} response exceeded the size cap.",
            reason="response_too_large",
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SpendingError(
            f"{api_name} returned invalid JSON.", reason="invalid_response"
        ) from exc


# ── validation ─────────────────────────────────────────────────────────────────


def _clean_optional_text(value: Any, name: str, *, reason: str) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    if not text:
        return None
    if len(text) > MAX_QUERY_CHARS:
        raise SpendingError(
            f"{name} must be {MAX_QUERY_CHARS} characters or fewer.",
            reason=reason,
        )
    return text


def _clean_award_type(value: Any) -> str:
    choice = str(value or "").strip().lower()
    if choice not in AWARD_TYPE_CHOICES:
        raise SpendingError(
            "award_type must be contracts, grants or both.",
            reason="invalid_award_type",
        )
    return choice


def _award_type_groups(award_type: str) -> list[tuple[str, ...]]:
    """Return the award-type code groups to request (one group per request)."""
    if award_type == "both":
        return [CONTRACT_CODES, GRANT_CODES]
    return [AWARD_TYPE_CODES[award_type]]


def _clean_limit(value: Any, *, max_limit: int, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise SpendingError(
            f"limit must be an integer between 1 and {max_limit}.",
            reason="invalid_limit",
        )
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise SpendingError(
            f"limit must be an integer between 1 and {max_limit}.",
            reason="invalid_limit",
        ) from exc
    if number < 1 or number > max_limit:
        raise SpendingError(
            f"limit must be between 1 and {max_limit}.",
            reason="invalid_limit",
        )
    return number


def _clean_state(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().upper()
    if not text:
        return None
    if text not in US_STATE_CODES:
        raise SpendingError(
            "state must be a 2-letter USPS code (e.g. NY, CA, TX).",
            reason="invalid_state",
        )
    return text


def _clean_date(value: Any, name: str) -> date:
    text = str(value).strip()
    if not _DATE_RE.match(text):
        raise SpendingError(
            f"{name} must be a date in YYYY-MM-DD format.",
            reason="invalid_date",
        )
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError as exc:
        raise SpendingError(
            f"{name} must be a valid calendar date in YYYY-MM-DD format.",
            reason="invalid_date",
        ) from exc


def _clean_date_range(
    start_date: Any, end_date: Any
) -> tuple[str, str]:
    end = (
        _clean_date(end_date, "end_date")
        if _text(end_date) is not None
        else _utc_today()
    )
    start = (
        _clean_date(start_date, "start_date")
        if _text(start_date) is not None
        else end - timedelta(days=DEFAULT_WINDOW_DAYS - 1)
    )
    if end < EARLIEST_SEARCH_DATE:
        raise SpendingError(
            f"end_date must be on or after {EARLIEST_SEARCH_DATE_TEXT} "
            "(the earliest date USAspending award search accepts).",
            reason="invalid_date_range",
        )
    if start < EARLIEST_SEARCH_DATE:
        raise SpendingError(
            f"start_date must be on or after {EARLIEST_SEARCH_DATE_TEXT} "
            "(the earliest date USAspending award search accepts).",
            reason="invalid_date_range",
        )
    if start > end:
        raise SpendingError(
            "start_date must not be after end_date.",
            reason="invalid_date_range",
        )
    return start.isoformat(), end.isoformat()


def _clean_award_id(value: Any) -> str:
    text = str(value if value is not None else "").strip()
    if not text or not _ID_RE.match(text):
        raise SpendingError(
            "award_id must be a USAspending Award ID or generated detail id "
            "(letters, digits, '_', '-', '.', 3-160 characters).",
            reason="invalid_award_id",
        )
    return text


def _looks_generated(award_id: str) -> bool:
    return bool(_GENERATED_ID_RE.match(award_id))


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
        "source": "USAspending.gov API v2 (U.S. Department of the Treasury)",
        "endpoints": {
            "award_search": SPENDING_BY_AWARD_URL,
            "agency_totals": SPENDING_BY_CATEGORY_URL.format(
                category="awarding_agency"
            ),
            "award_detail": AWARD_DETAIL_URL.format(
                award_id="{generated_unique_award_id}"
            ),
            "agency_reference": AGENCY_REFERENCE_URL.format(agency_id="{id}"),
            "award_page": AWARD_PAGE_URL.format(award_id="{generated_unique_award_id}"),
            "documentation": DOCS_URL,
        },
        "award_type_codes": {
            "contracts": list(CONTRACT_CODES),
            "grants": list(GRANT_CODES),
        },
        "coverage": (
            "Federal prime award obligations since 2007-10-01: contracts "
            "(award type codes A, B, C, D — BPA call, purchase order, delivery "
            "order, definitive contract) and grants/assistance (02, 03, 04, 05). "
            "Award search covers awards, not subawards."
        ),
        "limits": {
            "default_limit": DEFAULT_LIMIT,
            "max_limit": MAX_LIMIT,
            "default_agency_limit": DEFAULT_AGENCY_LIMIT,
            "max_agency_limit": MAX_AGENCY_LIMIT,
            "api_max_limit": 100,
            "max_query_chars": MAX_QUERY_CHARS,
            "default_window_days": DEFAULT_WINDOW_DAYS,
            "earliest_start_date": EARLIEST_SEARCH_DATE_TEXT,
        },
        "timeout_seconds": timeout,
        "attribution": ATTRIBUTION,
        "caveats": [
            "Amounts are federal obligations (money awarded/committed), not "
            "outlays (money actually paid out). They are not annual budgets and "
            "can change as awards are modified.",
            "Only prime awards are covered. Subawards (prime recipients passing "
            "money to subrecipients) are excluded; spending_level stays 'awards'.",
            "Award search accepts award_type_codes from only one group per "
            "request; award_type=both is implemented as two requests (contracts "
            "then grants) merged by amount descending.",
            "Data is agency-reported through FPDS (contracts) and federal "
            "assistance systems (FAADS/grants) and is refreshed on a lag; very "
            "recent awards may be missing and older figures can be revised.",
            "Agency filters must match the toptier awarding agency name (as "
            "shown by USAspending, e.g. 'Department of Defense'); partial names "
            "may return zero results.",
            "spending_by_award does not return a total match count: count is "
            "the number of rows returned and has_next reflects page_metadata.",
            "spending_by_category/awarding_agency returns amounts only (no "
            "award count) and reports spending_level 'transactions'.",
            "The data records obligations as reported; the plugin makes no "
            "political claims and does not infer waste, fraud or intent.",
        ],
        "notes": [
            "Live 2027-01-02: POST /api/v2/search/spending_by_award/ returned "
            "HTTP 200 {spending_level, limit, results, page_metadata, messages}; "
            "fields Award ID, Recipient Name, Award Amount, Awarding Agency, "
            "Awarding Sub Agency, Start Date, End Date, Description, recipient_id "
            "and award_id were accepted (award_id came back null; results also "
            "carry generated_internal_id, used for detail lookups).",
            "Live 2027-01-02: keywords, recipient_search_text, agencies "
            "[{type:'awarding',tier:'toptier',name:'Department of Defense'}] and "
            "place_of_performance_locations [{country:'USA',state:'NY'}] all "
            "returned filtered HTTP 200 results.",
            "Live 2027-01-02: mixing contract and grant codes in one request "
            "returned HTTP 422 ('award_type_codes must only contain types from "
            "one group'); the plugin splits award_type=both into two requests.",
            "Live 2027-01-02: POST /api/v2/search/spending_by_category/"
            "awarding_agency/ (category in the path) returned HTTP 200 "
            "{category, spending_level:'transactions', results:[{id,code,name,"
            "agency_slug,amount,total_outlays}], page_metadata, messages}; the "
            "body-only /api/v2/search/spending_by_category/ path returned 404.",
            "Live 2027-01-02: GET /api/v2/reference/agency/?page=1 returned HTTP "
            "404 (no reference list is served); GET /api/v2/references/agency/"
            "456/ returned HTTP 200. Agency totals therefore use "
            "spending_by_category/awarding_agency/.",
            "Live 2027-01-02: GET /api/v2/awards/{generated_unique_award_id}/ "
            "returned HTTP 200 for contract and grant awards; a missing "
            "generated id returned JSON 404 {'detail': 'No Award found with: "
            "...'}; a plain Award ID path returned HTML 404. spending_detail "
            "resolves a plain Award ID through an award_ids search first.",
            "Earliest search start date reported by the API is 2007-10-01.",
            "No API keys are used; read-only HTTPS requests only (POST JSON "
            "bodies for search/category, GET for detail), with a response size "
            "cap, no telemetry, no subprocesses, no disk writes.",
        ],
    }


# ── normalization ──────────────────────────────────────────────────────────────


def _award_url(detail_id: str | None) -> str | None:
    if not detail_id:
        return None
    return AWARD_PAGE_URL.format(
        award_id=urllib.parse.quote(detail_id, safe="-_.")
    )


def _normalize_award(item: Mapping[str, Any]) -> dict[str, Any]:
    detail_id = (
        _text(item.get("generated_internal_id"))
        or _text(item.get("generated_unique_award_id"))
        or _text(item.get("award_id"))
    )
    description = _text(item.get("Description"))
    return {
        "award_id": _text(item.get("Award ID")),
        "detail_id": detail_id,
        "recipient": _text(item.get("Recipient Name")),
        "amount": _amount(item.get("Award Amount")),
        "agency": _text(item.get("Awarding Agency")),
        "sub_agency": _text(item.get("Awarding Sub Agency")),
        "description_short": (
            _clip(description, MAX_DESCRIPTION_CHARS) if description else None
        ),
        "start_date": _text(item.get("Start Date")),
        "end_date": _text(item.get("End Date")),
        "url": _award_url(detail_id),
    }


def _normalize_agency_row(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "agency": _text(item.get("name")),
        "code": _text(item.get("code")),
        "amount": _amount(item.get("amount")),
    }


def _hierarchy_base(value: Any) -> dict[str, str | None] | None:
    if not isinstance(value, Mapping):
        return None
    base = value.get("base_code")
    if not isinstance(base, Mapping):
        return None
    code = _text(base.get("code"))
    description = _text(base.get("description"))
    if not code and not description:
        return None
    return {"code": code, "description": description}


def _normalize_detail(
    data: Mapping[str, Any], *, requested: str, resolved_via: str
) -> dict[str, Any]:
    detail_id = (
        _text(data.get("generated_unique_award_id"))
        or _text(data.get("generated_internal_id"))
    )
    human_id = (
        _text(data.get("piid"))
        or _text(data.get("fain"))
        or detail_id
        or requested
    )
    recipient_obj = data.get("recipient") if isinstance(data.get("recipient"), Mapping) else {}
    agency_obj = (
        data.get("awarding_agency")
        if isinstance(data.get("awarding_agency"), Mapping)
        else {}
    )
    toptier = (
        agency_obj.get("toptier_agency")
        if isinstance(agency_obj.get("toptier_agency"), Mapping)
        else {}
    )
    subtier = (
        agency_obj.get("subtier_agency")
        if isinstance(agency_obj.get("subtier_agency"), Mapping)
        else {}
    )
    period = (
        data.get("period_of_performance")
        if isinstance(data.get("period_of_performance"), Mapping)
        else {}
    )
    place_obj = (
        data.get("place_of_performance")
        if isinstance(data.get("place_of_performance"), Mapping)
        else {}
    )
    contract_data = (
        data.get("latest_transaction_contract_data")
        if isinstance(data.get("latest_transaction_contract_data"), Mapping)
        else {}
    )
    naics = _hierarchy_base(data.get("naics_hierarchy"))
    if naics is None and _text(contract_data.get("naics")):
        naics = {
            "code": _text(contract_data.get("naics")),
            "description": _text(contract_data.get("naics_description")),
        }
    psc = _hierarchy_base(data.get("psc_hierarchy"))
    if psc is None and _text(contract_data.get("product_or_service_code")):
        psc = {
            "code": _text(contract_data.get("product_or_service_code")),
            "description": _text(
                contract_data.get("product_or_service_description")
            ),
        }
    cfda = None
    cfda_info = data.get("cfda_info")
    if isinstance(cfda_info, list) and cfda_info:
        first = cfda_info[0]
        if isinstance(first, Mapping):
            number = _text(first.get("cfda_number"))
            title = _text(first.get("cfda_title"))
            if number or title:
                cfda = {"number": number, "title": title}
    place = {
        "city": _text(place_obj.get("city_name")),
        "state": _text(place_obj.get("state_name")) or _text(place_obj.get("state_code")),
        "state_code": _text(place_obj.get("state_code")),
        "country": _text(place_obj.get("country_name")),
    }
    dates = {
        "start_date": _text(period.get("start_date")),
        "end_date": _text(period.get("end_date")),
        "last_modified_date": _text(period.get("last_modified_date")),
    }
    return {
        "award_id": human_id,
        "detail_id": detail_id or requested,
        "category": _text(data.get("category")),
        "recipient": _text(recipient_obj.get("recipient_name")),
        "recipient_uei": _text(recipient_obj.get("recipient_uei")),
        "amount": _amount(data.get("total_obligation")),
        "agency": _text(toptier.get("name")),
        "sub_agency": _text(subtier.get("name")),
        "description": _text(data.get("description")),
        "dates": dates,
        "place": place,
        "naics": naics,
        "psc": psc,
        "cfda": cfda,
        "resolved_via": resolved_via,
        "url": _award_url(detail_id or requested),
        "attribution": ATTRIBUTION,
        "fetched_at": _utc_now_iso(),
    }


# ── search ─────────────────────────────────────────────────────────────────────


def _validate_search_response(
    data: Any, api_name: str
) -> Mapping[str, Any]:
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise SpendingError(
            f"{api_name} returned an unexpected response shape.",
            reason="invalid_response",
        )
    return data


def search(
    services: Services,
    *,
    query: Any = None,
    recipient: Any = None,
    agency: Any = None,
    award_type: Any = "contracts",
    state: Any = None,
    start_date: Any = None,
    end_date: Any = None,
    limit: Any = DEFAULT_LIMIT,
) -> dict[str, Any]:
    q = _clean_optional_text(query, "query", reason="invalid_query")
    recipient_text = _clean_optional_text(
        recipient, "recipient", reason="invalid_recipient"
    )
    agency_text = _clean_optional_text(agency, "agency", reason="invalid_agency")
    choice = _clean_award_type(award_type)
    state_code = _clean_state(state)
    start, end = _clean_date_range(start_date, end_date)
    lim = _clean_limit(limit, max_limit=MAX_LIMIT, default=DEFAULT_LIMIT)
    timeout = timeout_seconds(services)

    base_filters: dict[str, Any] = {
        "time_period": [{"start_date": start, "end_date": end}],
    }
    if q:
        base_filters["keywords"] = [q]
    if recipient_text:
        base_filters["recipient_search_text"] = [recipient_text]
    if agency_text:
        base_filters["agencies"] = [
            {"type": "awarding", "tier": "toptier", "name": agency_text}
        ]
    if state_code:
        base_filters["place_of_performance_locations"] = [
            {"country": "USA", "state": state_code}
        ]

    groups = _award_type_groups(choice)
    rows: list[dict[str, Any]] = []
    api_messages: list[str] = []
    has_next = False
    for codes in groups:
        filters = dict(base_filters)
        filters["award_type_codes"] = list(codes)
        payload = {
            "fields": list(SEARCH_FIELDS),
            "filters": filters,
            "page": 1,
            "limit": lim,
            "sort": "Award Amount",
            "order": "desc",
        }
        data = _validate_search_response(
            fetch_json(
                "POST",
                SPENDING_BY_AWARD_URL,
                timeout=timeout,
                body=payload,
                api_name="USAspending award search",
            ),
            "USAspending award search",
        )
        for item in data.get("results") or []:
            if isinstance(item, Mapping):
                rows.append(_normalize_award(item))
        metadata = data.get("page_metadata")
        if isinstance(metadata, Mapping) and metadata.get("hasNext") is True:
            has_next = True
        for message in data.get("messages") or []:
            if isinstance(message, str) and message.strip():
                text = message.strip()
                if text not in api_messages:
                    api_messages.append(text)

    notes: list[str] = []
    if len(groups) > 1:
        rows.sort(
            key=lambda row: (
                row["amount"] if isinstance(row["amount"], (int, float)) else float("-inf")
            ),
            reverse=True,
        )
        if len(rows) > lim:
            rows = rows[:lim]
            has_next = True
        notes.append(
            "award_type=both: USAspending requires contract and grant award type "
            "codes in separate requests; results were merged by amount "
            "descending and trimmed to limit."
        )
    if not (q or recipient_text or agency_text):
        notes.append(
            "No query, recipient or agency filter was given: results are the "
            "highest-amount awards in the period."
        )
    if not rows:
        notes.append("No awards matched the filters (USAspending returned zero results).")

    return {
        "ok": True,
        "query": q,
        "recipient": recipient_text,
        "agency": agency_text,
        "award_type": choice,
        "state": state_code,
        "start_date": start,
        "end_date": end,
        "limit": lim,
        "count": len(rows),
        "has_next": has_next,
        "results": rows,
        "notes": notes,
        "api_messages": api_messages,
        "attribution": ATTRIBUTION,
        "fetched_at": _utc_now_iso(),
    }


# ── by agency ──────────────────────────────────────────────────────────────────


def by_agency(
    services: Services,
    *,
    award_type: Any = "contracts",
    start_date: Any = None,
    end_date: Any = None,
    limit: Any = DEFAULT_AGENCY_LIMIT,
) -> dict[str, Any]:
    choice = _clean_award_type(award_type)
    start, end = _clean_date_range(start_date, end_date)
    lim = _clean_limit(
        limit, max_limit=MAX_AGENCY_LIMIT, default=DEFAULT_AGENCY_LIMIT
    )
    timeout = timeout_seconds(services)

    groups = _award_type_groups(choice)
    # With both groups the merged top-N can include an agency ranked below N in
    # each group, so ask for the API maximum per group before summing.
    request_limit = 100 if len(groups) > 1 else lim
    combined: dict[str, dict[str, Any]] = {}
    api_messages: list[str] = []
    has_next = False
    spending_level: str | None = None
    for codes in groups:
        payload = {
            "filters": {
                "award_type_codes": list(codes),
                "time_period": [{"start_date": start, "end_date": end}],
            },
            "page": 1,
            "limit": request_limit,
        }
        data = _validate_search_response(
            fetch_json(
                "POST",
                SPENDING_BY_CATEGORY_URL.format(category="awarding_agency"),
                timeout=timeout,
                body=payload,
                api_name="USAspending agency totals",
            ),
            "USAspending agency totals",
        )
        if spending_level is None and _text(data.get("spending_level")):
            spending_level = _text(data.get("spending_level"))
        metadata = data.get("page_metadata")
        if isinstance(metadata, Mapping) and metadata.get("hasNext") is True:
            has_next = True
        for message in data.get("messages") or []:
            if isinstance(message, str) and message.strip():
                text = message.strip()
                if text not in api_messages:
                    api_messages.append(text)
        for item in data.get("results") or []:
            if not isinstance(item, Mapping):
                continue
            row = _normalize_agency_row(item)
            key = row["code"] or (row["agency"] or "").lower()
            current = combined.get(key)
            if current is None:
                combined[key] = row
                continue
            left, right = current["amount"], row["amount"]
            if left is None and right is None:
                current["amount"] = None
            else:
                current["amount"] = (left or 0.0) + (right or 0.0)

    rows = sorted(
        combined.values(),
        key=lambda row: (
            row["amount"] if isinstance(row["amount"], (int, float)) else float("-inf")
        ),
        reverse=True,
    )
    truncated = False
    if len(rows) > lim:
        rows = rows[:lim]
        truncated = True
        has_next = True

    notes: list[str] = []
    if len(groups) > 1:
        notes.append(
            "award_type=both: contract and grant agency totals were requested "
            "separately and summed per agency."
        )
    if truncated:
        notes.append(f"Agency totals were trimmed to the top {lim} agencies.")
    if not rows:
        notes.append("No agency spending matched the filters (USAspending returned zero results).")

    return {
        "ok": True,
        "award_type": choice,
        "start_date": start,
        "end_date": end,
        "limit": lim,
        "count": len(rows),
        "has_next": has_next,
        "spending_level": spending_level,
        "results": rows,
        "notes": notes,
        "api_messages": api_messages,
        "attribution": ATTRIBUTION,
        "fetched_at": _utc_now_iso(),
    }


# ── detail ─────────────────────────────────────────────────────────────────────


def _resolve_detail_id(
    services: Services, award_id: str, timeout: float
) -> str:
    """Resolve a plain Award ID (PIID/FAIN) to its generated detail id.

    The ``award_ids`` filter is case-sensitive, so after an exact attempt the
    lookup is retried uppercased (federal award ids are normally uppercase).
    """
    end = _utc_today().isoformat()
    candidates = [award_id]
    if award_id.upper() != award_id:
        candidates.append(award_id.upper())
    for candidate in candidates:
        for codes in (CONTRACT_CODES, GRANT_CODES):
            payload = {
                "fields": ["Award ID", "generated_internal_id"],
                "filters": {
                    "award_type_codes": list(codes),
                    "time_period": [
                        {"start_date": EARLIEST_SEARCH_DATE_TEXT, "end_date": end}
                    ],
                    "award_ids": [candidate],
                },
                "page": 1,
                "limit": 2,
            }
            data = _validate_search_response(
                fetch_json(
                    "POST",
                    SPENDING_BY_AWARD_URL,
                    timeout=timeout,
                    body=payload,
                    api_name="USAspending award lookup",
                ),
                "USAspending award lookup",
            )
            results = [
                item for item in (data.get("results") or []) if isinstance(item, Mapping)
            ]
            for item in results:
                if (_text(item.get("Award ID")) or "").upper() == candidate.upper():
                    detail_id = _text(item.get("generated_internal_id"))
                    if detail_id:
                        return detail_id
    raise SpendingError(
        f"No award found matching Award ID '{award_id}'. Check the Award ID, or "
        "pass the generated detail_id (e.g. CONT_AWD_… or ASST_NON_…) returned "
        "by spending_search.",
        reason="not_found",
    )


def detail(services: Services, award_id: Any) -> dict[str, Any]:
    requested = _clean_award_id(award_id)
    timeout = timeout_seconds(services)
    resolved_via = "direct"
    detail_id = requested
    if not _looks_generated(requested):
        detail_id = _resolve_detail_id(services, requested, timeout)
        resolved_via = "award_ids_search"
    data = fetch_json(
        "GET",
        AWARD_DETAIL_URL.format(
            award_id=urllib.parse.quote(detail_id, safe="-_.")
        ),
        timeout=timeout,
        api_name="USAspending award detail",
    )
    if not isinstance(data, dict) or not (
        _text(data.get("generated_unique_award_id")) or data.get("id")
    ):
        raise SpendingError(
            "USAspending award detail returned an unexpected response shape.",
            reason="invalid_response",
        )
    return _normalize_detail(data, requested=requested, resolved_via=resolved_via)
