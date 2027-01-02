"""Core service for the entity-desk plugin.

Global Legal Entity Identifier (LEI) lookup through the keyless GLEIF API
(https://api.gleif.org/api/v1) using only the Python standard library:
legal-name search, single-record detail and direct parent/child relationships.

An LEI record is an identity record maintained by GLEIF and the entity's
managing LOU, not a company-registry extract. Verify status, relationships
and registry facts against the live GLEIF record and official registries.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any

from hermes_sdk import Services

DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 4 * 1024 * 1024
USER_AGENT = "EvaEntityDesk/0.1 (contact@example.invalid)"
VERIFIED_ON = "2027-01-02"

API_BASE = "https://api.gleif.org/api/v1"
LEI_RECORDS_URL = f"{API_BASE}/lei-records"
LEI_RECORD_URL = f"{API_BASE}/lei-records/{{lei}}"
DIRECT_PARENT_URL = f"{API_BASE}/lei-records/{{lei}}/direct-parent"
DIRECT_CHILDREN_URL = f"{API_BASE}/lei-records/{{lei}}/direct-children"
RECORD_PAGE_URL = "https://search.gleif.org/#/record/{lei}"

ALLOWED_HOST = "api.gleif.org"
ALLOWED_PATH_PREFIX = "/api/v1/"

LEI_PATTERN = r"^[A-Z0-9]{20}$"
COUNTRY_PATTERN = r"^[A-Z]{2}$"
MAX_QUERY_CHARS = 200
DEFAULT_SEARCH_LIMIT = 10
MIN_SEARCH_LIMIT = 1
MAX_SEARCH_LIMIT = 25
DEFAULT_PAGE = 1
MAX_PAGE = 10000
DEFAULT_RELATIONSHIP_LIMIT = 25
MIN_RELATIONSHIP_LIMIT = 1
MAX_RELATIONSHIP_LIMIT = 25

_LEI_RE = re.compile(LEI_PATTERN)
_COUNTRY_RE = re.compile(COUNTRY_PATTERN)

COVERAGE_NOTE = (
    "GLEIF Legal Entity Identifier (LEI) records for entities that have obtained an "
    "LEI anywhere GLEIF-accredited issuers operate. Coverage varies: only registered "
    "entities appear, and many small companies, trusts, unincorporated bodies and "
    "government units have no LEI."
)
CAVEATS = [
    "An LEI record is an identity record, not a company-registry extract: it does not "
    "prove good standing, ownership, authority to act or solvency.",
    "Record data is self-reported by the entity and validated by its managing LOU "
    "(Local Operating Unit); status and dates can lag the official company register.",
    "Search matches legal names, not identities: partial names such as 'Apple' return "
    "unrelated entities (APPLE TREE, APPLE FABRICS, ...). Always confirm the exact "
    "record with entity_detail before relying on it.",
    "Direct parent/children relationships are accounting-consolidation reports, not a "
    "complete ownership chart. Entities may file a reporting exception instead of a "
    "parent, so a missing parent does not prove there is none.",
    "Verify entity_status (entity.status, e.g. ACTIVE/INACTIVE) and registration_status "
    "(registration.status, e.g. ISSUED/LAPSED/RETIRED) plus renewal dates on the live "
    "GLEIF record; absence from search does not prove an entity does not exist.",
]


class EntityError(RuntimeError):
    """One GLEIF request or argument that could not be answered."""

    def __init__(
        self, message: str, *, reason: str = "error", status: int | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# ── settings ──────────────────────────────────────────────────────────────────


def _setting(services: Services, key: str, default: Any = None) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _timeout(services: Services) -> int:
    raw = _setting(services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_SECONDS
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value))


# ── small helpers ─────────────────────────────────────────────────────────────


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _clip(value: Any, limit: int) -> str:
    text = _clean_text(value)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _error_message(raw: bytes) -> str:
    """Extract a concise message from a GLEIF JSON:API error body."""
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except Exception:
        return _clip(text, 300)
    if isinstance(data, Mapping):
        errors = data.get("errors")
        if isinstance(errors, list) and errors:
            first = errors[0]
            if isinstance(first, Mapping):
                for key in ("detail", "title", "message"):
                    value = first.get(key)
                    if isinstance(value, str) and value.strip():
                        return _clip(value, 300)
        for key in ("detail", "title", "message", "error"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value, 300)
    return _clip(text, 300)


# ── validation ────────────────────────────────────────────────────────────────


def _validate_lei(raw: Any) -> str:
    if not isinstance(raw, str):
        raise EntityError("lei must be a 20-character string.", reason="invalid_lei")
    text = raw.strip().upper()
    if not _LEI_RE.fullmatch(text):
        raise EntityError(
            "LEI must be exactly 20 alphanumeric characters (ISO 17442 format, "
            "e.g. HWUPKR0MPOU8FGXBT394); check digits are not validated.",
            reason="invalid_lei",
        )
    return text


def _validate_query(raw: Any) -> str:
    if not isinstance(raw, str):
        raise EntityError("query must be a string.", reason="invalid_query")
    text = " ".join(raw.split())
    if not text:
        raise EntityError("query must not be empty.", reason="invalid_query")
    if len(text) > MAX_QUERY_CHARS:
        raise EntityError(
            f"query must be at most {MAX_QUERY_CHARS} characters.",
            reason="invalid_query",
        )
    if any(ord(ch) < 32 for ch in text):
        raise EntityError("query contains control characters.", reason="invalid_query")
    return text


def _validate_optional_country(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, str) and not raw.strip():
        return None
    if not isinstance(raw, str):
        raise EntityError(
            "country must be a 2-letter ISO 3166-1 alpha-2 code (e.g. US).",
            reason="invalid_country",
        )
    text = raw.strip().upper()
    if not _COUNTRY_RE.fullmatch(text):
        raise EntityError(
            "country must be a 2-letter ISO 3166-1 alpha-2 code (e.g. US).",
            reason="invalid_country",
        )
    return text


def _validate_limit(raw: Any, *, default: int, maximum: int) -> int:
    message = f"limit must be an integer between 1 and {maximum}."
    if isinstance(raw, bool):
        raise EntityError(message, reason="invalid_limit")
    if isinstance(raw, float) and not raw.is_integer():
        raise EntityError(message, reason="invalid_limit")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise EntityError(message, reason="invalid_limit") from exc
    if value < 1 or value > maximum:
        raise EntityError(message, reason="invalid_limit")
    return value


def _validate_page(raw: Any) -> int:
    message = f"page must be an integer between 1 and {MAX_PAGE}."
    if isinstance(raw, bool):
        raise EntityError(message, reason="invalid_page")
    if isinstance(raw, float) and not raw.is_integer():
        raise EntityError(message, reason="invalid_page")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise EntityError(message, reason="invalid_page") from exc
    if value < 1 or value > MAX_PAGE:
        raise EntityError(message, reason="invalid_page")
    return value


# ── HTTP ──────────────────────────────────────────────────────────────────────


def fetch_json(url: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> Any:
    """Send one HTTPS GET to the GLEIF API and return parsed JSON.

    Refuses non-HTTPS URLs, credentials and hosts other than api.gleif.org, and
    paths outside /api/v1/. Raises :class:`EntityError` on HTTP, network,
    size-cap and JSON failures.
    """
    parsed = urllib.parse.urlsplit(str(url or ""))
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username
        or parsed.password
        or host != ALLOWED_HOST
        or not parsed.path.startswith(ALLOWED_PATH_PREFIX)
    ):
        raise EntityError(
            "Refusing a request that is not HTTPS to the GLEIF API (api.gleif.org/api/v1/).",
            reason="invalid_url",
        )
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.api+json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        try:
            error_raw = exc.read(4096)
        except Exception:
            error_raw = b""
        status = int(exc.code)
        detail = _error_message(error_raw) or str(
            getattr(exc, "reason", "") or "request failed"
        )
        if status == 404:
            reason = "not_found"
        elif status == 429:
            reason = "rate_limited"
        else:
            reason = "http_error"
        raise EntityError(
            f"GLEIF request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise EntityError(
            f"GLEIF request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise EntityError(
            "GLEIF response exceeded the size cap.", reason="response_too_large"
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EntityError(
            "GLEIF returned invalid JSON.", reason="invalid_response"
        ) from exc


# ── normalization ─────────────────────────────────────────────────────────────


def _record_url(lei: str) -> str:
    return RECORD_PAGE_URL.format(lei=lei)


def _record_lei(record: Any) -> str | None:
    if not isinstance(record, Mapping):
        return None
    attrs = record.get("attributes")
    raw = None
    if isinstance(attrs, Mapping):
        raw = attrs.get("lei")
    if not raw:
        raw = record.get("id")
    lei = _clean_text(raw).upper()
    return lei if _LEI_RE.fullmatch(lei) else None


def _record_name(record: Any) -> str | None:
    if not isinstance(record, Mapping):
        return None
    attrs = record.get("attributes")
    if not isinstance(attrs, Mapping):
        return None
    entity = attrs.get("entity")
    if not isinstance(entity, Mapping):
        return None
    legal_name = entity.get("legalName")
    if not isinstance(legal_name, Mapping):
        return None
    return _clean_text(legal_name.get("name")) or None


def _normalize_address(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    raw_lines = value.get("addressLines")
    lines: list[str] = []
    if isinstance(raw_lines, list):
        lines = [_clean_text(item) for item in raw_lines if _clean_text(item)]
    address = {
        "lines": lines,
        "city": _clean_text(value.get("city")) or None,
        "region": _clean_text(value.get("region")) or None,
        "country": _clean_text(value.get("country")) or None,
        "postal_code": _clean_text(value.get("postalCode")) or None,
    }
    if not lines and not any(
        address[key] for key in ("city", "region", "country", "postal_code")
    ):
        return None
    return address


def _normalize_legal_form(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    form_id = _clean_text(value.get("id")) or None
    other = _clean_text(value.get("other")) or None
    if not form_id and not other:
        return None
    return {"id": form_id, "other": other}


def _normalize_search_item(record: Any) -> dict[str, Any] | None:
    lei = _record_lei(record)
    if not lei:
        return None
    attrs = record.get("attributes")
    entity = attrs.get("entity") if isinstance(attrs, Mapping) else None
    entity = entity if isinstance(entity, Mapping) else {}
    registration = attrs.get("registration") if isinstance(attrs, Mapping) else None
    registration = registration if isinstance(registration, Mapping) else {}
    address = entity.get("legalAddress")
    address = address if isinstance(address, Mapping) else {}
    legal_name = entity.get("legalName")
    name = (
        _clean_text(legal_name.get("name"))
        if isinstance(legal_name, Mapping)
        else ""
    )
    entity_status = _clean_text(entity.get("status")) or None
    return {
        "lei": lei,
        "name": name or None,
        "country": _clean_text(address.get("country")) or None,
        "city": _clean_text(address.get("city")) or None,
        "status": entity_status,
        "entity_status": entity_status,
        "registration_status": _clean_text(registration.get("status")) or None,
        "jurisdiction": _clean_text(entity.get("jurisdiction")) or None,
        "url": _record_url(lei),
    }


def _normalize_detail(record: Any) -> dict[str, Any]:
    if not isinstance(record, Mapping):
        raise EntityError(
            "GLEIF returned an unexpected LEI record payload.",
            reason="invalid_response",
        )
    attrs = record.get("attributes")
    if not isinstance(attrs, Mapping):
        raise EntityError(
            "GLEIF returned an unexpected LEI record payload.",
            reason="invalid_response",
        )
    lei = _record_lei(record)
    if not lei:
        raise EntityError(
            "GLEIF returned an LEI record without a valid LEI.",
            reason="invalid_response",
        )
    entity = attrs.get("entity")
    if not isinstance(entity, Mapping):
        raise EntityError(
            "GLEIF returned an LEI record without entity details.",
            reason="invalid_response",
        )
    name = _record_name(record)
    if not name:
        raise EntityError(
            "GLEIF returned an LEI record without a legal name.",
            reason="invalid_response",
        )
    registration = attrs.get("registration")
    registration = registration if isinstance(registration, Mapping) else {}
    registered_at = entity.get("registeredAt")
    registered_at_id = (
        _clean_text(registered_at.get("id")) or None
        if isinstance(registered_at, Mapping)
        else None
    )
    other_names: list[str] = []
    raw_other = entity.get("otherNames")
    if isinstance(raw_other, list):
        for item in raw_other:
            if isinstance(item, Mapping):
                other_name = _clean_text(item.get("name"))
                if other_name and other_name != name and other_name not in other_names:
                    other_names.append(other_name)
    return {
        "ok": True,
        "service": "detail",
        "source": "gleif-lei",
        "lei": lei,
        "name": name,
        "legal_address": _normalize_address(entity.get("legalAddress")),
        "headquarters_address": _normalize_address(entity.get("headquartersAddress")),
        "jurisdiction": _clean_text(entity.get("jurisdiction")) or None,
        "legal_form": _normalize_legal_form(entity.get("legalForm")),
        "entity_status": _clean_text(entity.get("status")) or None,
        "registration_status": _clean_text(registration.get("status")) or None,
        "initial_registration": _clean_text(registration.get("initialRegistrationDate"))
        or None,
        "last_update": _clean_text(registration.get("lastUpdateDate")) or None,
        "next_renewal": _clean_text(registration.get("nextRenewalDate")) or None,
        "managing_lou": _clean_text(registration.get("managingLou")) or None,
        "category": _clean_text(entity.get("category")) or None,
        "registered_as": _clean_text(entity.get("registeredAs")) or None,
        "registered_at": registered_at_id,
        "conformity_flag": _clean_text(attrs.get("conformityFlag")) or None,
        "other_names": other_names,
        "url": _record_url(lei),
        "request_url": LEI_RECORD_URL.format(lei=lei),
    }


def _related_entity(record: Any) -> dict[str, Any] | None:
    lei = _record_lei(record)
    if not lei:
        return None
    related: dict[str, Any] = {"lei": lei}
    name = _record_name(record)
    if name:
        related["name"] = name
    return related


def _fetch_record(lei: str, timeout: float) -> Mapping[str, Any]:
    payload = fetch_json(LEI_RECORD_URL.format(lei=lei), timeout)
    if not isinstance(payload, Mapping):
        raise EntityError(
            "GLEIF returned an unexpected LEI record payload.",
            reason="invalid_response",
        )
    record = payload.get("data")
    if not isinstance(record, Mapping):
        raise EntityError(
            "GLEIF returned an unexpected LEI record payload.",
            reason="invalid_response",
        )
    return record


# ── operations ────────────────────────────────────────────────────────────────


def search(
    services: Services,
    query: Any,
    country: Any = None,
    page: Any = DEFAULT_PAGE,
    limit: Any = DEFAULT_SEARCH_LIMIT,
) -> dict[str, Any]:
    """Search GLEIF LEI records by legal name with an optional country filter."""
    text = _validate_query(query)
    country_code = _validate_optional_country(country)
    page_number = _validate_page(page)
    capped = _validate_limit(
        limit, default=DEFAULT_SEARCH_LIMIT, maximum=MAX_SEARCH_LIMIT
    )
    timeout = _timeout(services)
    params: dict[str, str] = {
        "filter[entity.legalName]": text,
        "page[size]": str(capped),
        "page[number]": str(page_number),
    }
    if country_code:
        params["filter[entity.legalAddress.country]"] = country_code
    url = f"{LEI_RECORDS_URL}?{urllib.parse.urlencode(params)}"
    payload = fetch_json(url, timeout)
    if not isinstance(payload, Mapping) or not isinstance(payload.get("data"), list):
        raise EntityError(
            "GLEIF search returned an unexpected payload.", reason="invalid_response"
        )
    results: list[dict[str, Any]] = []
    for item in payload["data"]:
        normalized = _normalize_search_item(item)
        if normalized is not None and len(results) < capped:
            results.append(normalized)
    total = pages = None
    meta = payload.get("meta")
    if isinstance(meta, Mapping):
        pagination = meta.get("pagination")
        if isinstance(pagination, Mapping):
            total = _as_int(pagination.get("total"))
            pages = _as_int(pagination.get("lastPage"))
    result: dict[str, Any] = {
        "ok": True,
        "service": "search",
        "query": text,
        "country": country_code,
        "page": page_number,
        "limit": capped,
        "count": len(results),
        "total": total,
        "pages": pages,
        "results": results,
        "source": "gleif-lei",
        "request_url": url,
    }
    if not results:
        result["note"] = (
            "No GLEIF LEI records matched this legal-name query"
            + (f" in country {country_code}." if country_code else ".")
        )
    return result


def detail(services: Services, lei: Any) -> dict[str, Any]:
    """Fetch one GLEIF LEI record and return its normalized detail."""
    lei_code = _validate_lei(lei)
    timeout = _timeout(services)
    payload = fetch_json(LEI_RECORD_URL.format(lei=lei_code), timeout)
    if not isinstance(payload, Mapping):
        raise EntityError(
            "GLEIF returned an unexpected LEI record payload.",
            reason="invalid_response",
        )
    return _normalize_detail(payload.get("data"))


def relationships(
    services: Services,
    lei: Any,
    limit: Any = DEFAULT_RELATIONSHIP_LIMIT,
) -> dict[str, Any]:
    """Fetch the reported direct parent and direct children of an LEI."""
    lei_code = _validate_lei(lei)
    capped = _validate_limit(
        limit, default=DEFAULT_RELATIONSHIP_LIMIT, maximum=MAX_RELATIONSHIP_LIMIT
    )
    timeout = _timeout(services)
    record = _fetch_record(lei_code, timeout)
    name = _record_name(record)

    parent: dict[str, Any] | None = None
    parent_url = DIRECT_PARENT_URL.format(lei=lei_code)
    try:
        parent_payload = fetch_json(parent_url, timeout)
    except EntityError as exc:
        if exc.status == 404 and "related resource not found" in str(exc).lower():
            parent_payload = None
        elif exc.status == 404:
            raise EntityError(
                "GLEIF direct-parent endpoint is unavailable for this LEI "
                f"(HTTP 404: {exc}).",
                reason="endpoint_unavailable",
                status=404,
            ) from exc
        else:
            raise
    if parent_payload is not None:
        if not isinstance(parent_payload, Mapping):
            raise EntityError(
                "GLEIF direct-parent returned an unexpected payload.",
                reason="invalid_response",
            )
        parent = _related_entity(parent_payload.get("data"))
        if parent is None:
            raise EntityError(
                "GLEIF direct-parent returned an unexpected payload.",
                reason="invalid_response",
            )

    children_params = urllib.parse.urlencode(
        {"page[size]": str(capped), "page[number]": "1"}
    )
    children_url = f"{DIRECT_CHILDREN_URL.format(lei=lei_code)}?{children_params}"
    children_payload = fetch_json(children_url, timeout)
    if not isinstance(children_payload, Mapping) or not isinstance(
        children_payload.get("data"), list
    ):
        raise EntityError(
            "GLEIF direct-children returned an unexpected payload.",
            reason="invalid_response",
        )
    children: list[dict[str, Any]] = []
    for item in children_payload["data"]:
        related = _related_entity(item)
        if related is not None and len(children) < capped:
            children.append(related)
    children_total = None
    meta = children_payload.get("meta")
    if isinstance(meta, Mapping):
        pagination = meta.get("pagination")
        if isinstance(pagination, Mapping):
            children_total = _as_int(pagination.get("total"))
    result: dict[str, Any] = {
        "ok": True,
        "service": "relationships",
        "source": "gleif-lei",
        "lei": lei_code,
        "name": name,
        "parent": parent,
        "children": children,
        "children_total": children_total,
        "truncated": bool(
            children_total is not None and children_total > len(children)
        ),
        "limit": capped,
        "url": _record_url(lei_code),
        "request_url": children_url,
    }
    if parent is None:
        result["note"] = (
            "GLEIF reports no direct parent for this LEI (no relationship record or a "
            "reporting exception); this does not prove the entity has no parent."
        )
    return result


def status(services: Services) -> dict[str, Any]:
    """Report GLEIF endpoints, limits, caveats and verification notes (no network)."""
    return {
        "ok": True,
        "plugin": "entity-desk",
        "keyless": True,
        "source": "GLEIF LEI API v1",
        "api_base": API_BASE,
        "coverage": COVERAGE_NOTE,
        "lei_format": (
            "20 uppercase alphanumeric characters (ISO 17442); the plugin validates "
            "format only, not the ISO 7064 mod-97-10 check digits."
        ),
        "limits": {
            "search_limit_max": MAX_SEARCH_LIMIT,
            "relationship_limit_max": MAX_RELATIONSHIP_LIMIT,
            "api_page_size_max": 200,
            "page_max": MAX_PAGE,
            "query_max_chars": MAX_QUERY_CHARS,
        },
        "timeout_seconds": _timeout(services),
        "sources": {
            "search": LEI_RECORDS_URL
            + "?filter[entity.legalName]={query}&page[size]={limit}&page[number]={page}",
            "detail": LEI_RECORD_URL,
            "direct_parent": DIRECT_PARENT_URL,
            "direct_children": DIRECT_CHILDREN_URL + "?page[size]={limit}&page[number]=1",
            "record_page": RECORD_PAGE_URL,
        },
        "caveats": list(CAVEATS),
        "verified": VERIFIED_ON,
        "verified_notes": [
            "GET /lei-records?filter[entity.legalName]=Apple+Inc.&page[size]=5 returned "
            "200 with Apple Inc. (HWUPKR0MPOU8FGXBT394) first; filter[fulltext] ranked "
            "broader matches first (APPLE OPERATIONS INTERNATIONAL LIMITED for 'Apple Inc.'), "
            "so search uses filter[entity.legalName].",
            "Bracketed filter/page parameters answered 200 both literal "
            "(filter[entity.legalName]=...) and percent-encoded (%5B...%5D); requests are "
            "sent using urllib.parse.urlencode output.",
            "GET /lei-records/HWUPKR0MPOU8FGXBT394 returned entity.legalName, "
            "entity.legalAddress, entity.headquartersAddress, entity.jurisdiction, "
            "entity.legalForm, entity.status, registration.* and attributes.conformityFlag; "
            "no conformingLegislationJurisdiction field appeared on 2027-01-02.",
            "GET /lei-records/HWUPKR0MPOU8FGXBT394/direct-parent returned HTTP 404 with "
            "errors[0].detail 'Related resource not found' when no parent is reported; "
            "/direct-children answered 200 with data=[] when there are no children.",
            "GET /lei-records/5493001KJTIIGC8Y1R12/direct-parent returned 200 with the "
            "parent lei-record and /direct-children?page[size]=5 returned 200 with a "
            "paginated data list and meta.pagination.total.",
            "GET /lei-records?page[size]=201 returned HTTP 400 'The page.size must be "
            "between 1 and 200.'; /lei-records/00000000000000000000 returned HTTP 404 "
            "errors[0].detail 'Resource lei-records with id 00000000000000000000 does not exist.'",
        ],
        "notes": [
            "Read-only HTTPS GET requests to api.gleif.org only, with a descriptive "
            "User-Agent, per-request timeout and 4 MiB response cap; no API keys, "
            "telemetry, subprocesses or disk writes.",
            "Search sends filter[entity.legalName] plus optional "
            "filter[entity.legalAddress.country] (ISO 3166-1 alpha-2); unknown country "
            "codes return zero results rather than an error.",
            "entity_relationships confirms the LEI record first, then reads "
            "/direct-parent (404 'Related resource not found' means no reported parent) "
            "and /direct-children; a 404 without that detail is reported as "
            "endpoint_unavailable.",
            "The human-facing url field points to https://search.gleif.org/#/record/{LEI} "
            "(answered 200 on 2027-01-02); request_url is the API URL actually called.",
        ],
    }
