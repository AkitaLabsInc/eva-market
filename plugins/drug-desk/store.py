"""Medication lookups for the drug-desk plugin.

Sources (verified live on 2027-01-02):

- Health Canada Drug Product Database (DPD) API, ``https://health-products.canada.ca/api/drug/``.
  Filtered ``drugproduct/`` lookups by ``brandname`` or 8-digit ``din`` (never the full
  ~47,000-product dump, which would be multi-megabyte). Shapes confirmed from the live
  service: brand_name, drug_identification_number, company_name, class_name, drug_code,
  descriptor, number_of_ais, ai_group_no, last_update_date. Direct TCP from the Eva host
  to health-products.canada.ca timed out on 2027-01-02 (host route/egress), so
  ``drug_search(source="all")`` collects per-source errors and still returns DailyMed hits.
- NLM DailyMed SPL API, ``https://dailymed.nlm.nih.gov/dailymed/services/v2/``.
  ``spls.json?drug_name=&pagesize=&page=`` returns ``{data: [...], metadata: {...}}``;
  label detail is XML only (``spls/{setid}.xml``; the ``.json`` detail URL answered
  HTTP 415). Labels are parsed with ElementTree and section text is capped.
- NLM RxNorm (RxNav) REST API, ``https://rxnav.nlm.nih.gov/REST/`` — ``rxcui.json?name=``
  and ``rxcui/{cui}/properties.json`` resolve names and RxCUIs. NLM retired the RxNav
  drug-drug interaction API on 2024-01-02; ``/REST/interaction/list.json`` now returns
  HTTP 404 with a plain-text "Not found" body. ``drug_interactions`` therefore returns
  FDA label "Drug Interactions" text from openFDA and states that it is not a pairwise
  severity check.
- openFDA drug label API, ``https://api.fda.gov/drug/label.json`` — keyless (240
  requests/min and 1,000/day per IP; an API key is optional and not used here).
- Health Product Shortages Canada, ``https://healthproductshortages.ca/api/v1`` (the
  former drugshortagescanada.ca site was replaced in January 2026; the old
  ``/api/v1/drugshortages`` path redirects and now answers HTTP 404). ``GET /search``
  requires an ``auth-token`` header obtained from ``POST /login`` with a free, verified
  account (rate limit 1000 requests/hour). Credentials are read from plugin settings or
  the ``DRUG_DESK_SHORTAGES_PASSWORD`` profile secret and are never echoed or logged.

Production transport is stdlib ``urllib`` only: HTTPS, a per-request timeout, a
descriptive User-Agent and response size caps. Tests inject a ``fetcher(method, url,
headers, data)`` returning :class:`HttpResult`, or monkeypatch
``urllib.request.urlopen``, so no test touches the network.

Informational only — not medical advice, no dosing advice. Always verify with a
pharmacist or physician.
"""
from __future__ import annotations

import gzip
import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any, Callable, Mapping

VERSION = "0.1.0"
USER_AGENT = "Eva Drug Desk/0.1 (contact@example.invalid)"

DPD_BASE = "https://health-products.canada.ca/api/drug/"
DPD_DOCS_URL = "https://health-products.canada.ca/api/documentation/dpd-documentation-en.html"
DAILYMED_BASE = "https://dailymed.nlm.nih.gov/dailymed/services/v2/"
DAILYMED_PAGE_BASE = "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid="
DAILYMED_DOCS_URL = "https://dailymed.nlm.nih.gov/dailymed/app-support-web-services.cfm"
RXNORM_BASE = "https://rxnav.nlm.nih.gov/REST/"
OPENFDA_LABEL_URL = "https://api.fda.gov/drug/label.json"
HPSC_BASE = "https://healthproductshortages.ca/api/v1"
HPSC_HOME = "https://healthproductshortages.ca/"
HPSC_DOCS_URL = "https://healthproductshortages.ca/blog/52"

MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_XML_BYTES = 6 * 1024 * 1024
MAX_QUERY_CHARS = 128
MAX_SEARCH_LIMIT = 25
DEFAULT_SEARCH_LIMIT = 10
MAX_SHORTAGE_LIMIT = 50
DEFAULT_SHORTAGE_LIMIT = 20
MAX_LABEL_MATCHES = 10
DEFAULT_LABEL_MATCHES = 5
MAX_LABEL_SECTION_CHARS = 1500
MAX_LABEL_TOTAL_CHARS = 6000
MAX_USES_CHARS = 240
MAX_INTERACTION_CHARS = 1200
MAX_LIST_ITEMS = 8
MIN_LIST_ITEMS = 2

DIN_RE = re.compile(r"^[0-9]{8}$")
SETID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
CUI_RE = re.compile(r"^[0-9]{1,12}$")

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 15,
    "default_search_limit": DEFAULT_SEARCH_LIMIT,
    "shortages_api_email": "",
    "shortages_api_password": "",
}

DISCLAIMER = (
    "Informational only — not medical advice. No dosing advice is provided. "
    "Always verify with a pharmacist or physician and the official product label or "
    "monograph before making any medication decision."
)

# Curated SPL sections (LOINC code -> stable key). Dosage and administration is
# deliberately excluded: the plugin returns label facts, not dosing advice.
SECTION_CODES: tuple[tuple[str, str], ...] = (
    ("boxed_warning", "34066-1"),
    ("indications_and_usage", "34067-9"),
    ("contraindications", "34070-3"),
    ("warnings_and_cautions", "43685-7"),
    ("adverse_reactions", "34084-4"),
    ("drug_interactions", "34073-7"),
    ("dosage_forms_and_strengths", "43678-2"),
    ("description", "34089-3"),
    ("clinical_studies", "34092-7"),
    ("how_supplied", "34069-5"),
)
CODE_TO_SECTION: dict[str, str] = {code: key for key, code in SECTION_CODES}

DPD_ENDPOINTS: tuple[str, ...] = (
    "drugproduct/",
    "activeingredient/",
    "form/",
    "company/",
    "status/",
    "packaging/",
    "route/",
    "schedule/",
    "therapeuticclass/",
    "veterinaryspecies/",
)

Fetcher = Callable[[str, str, dict[str, str], bytes | None], "HttpResult"]


class DrugError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self, message: str, *, reason: str = "error", status: int | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


@dataclass(frozen=True)
class HttpResult:
    """Decoded transport result returned by an injected fetcher."""

    status: int
    headers: Mapping[str, str]
    body: bytes


# -- small normalizers ---------------------------------------------------------


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _first_text(row: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        text = _clean(row.get(key))
        if text:
            return text
    return None


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else None


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _cap(text: str | None, limit: int) -> str | None:
    if text is None:
        return None
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _strip_html(value: Any) -> str | None:
    if value is None:
        return None
    text = re.sub(r"<[^>]+>", " ", str(value))
    text = html.unescape(text)
    text = re.sub(r"\s+([.,;:!?)])", r"\1", text)
    return " ".join(text.split()) or None


def _normalize_list(value: Any) -> list[str]:
    """Accept a list/tuple or a comma-separated string; drop blanks, keep order."""
    if value is None:
        return []
    if isinstance(value, str):
        items: list[Any] = re.split(r"[,\n]", value)
    elif isinstance(value, (list, tuple)):
        items = []
        for element in value:
            if isinstance(element, str):
                items.extend(re.split(r"[,\n]", element))
            else:
                items.append(element)
    else:
        items = [value]
    out: list[str] = []
    for item in items:
        text = _clean(item)
        if text and text not in out:
            out.append(text)
    return out


def _http_error(source: str, status: int) -> DrugError:
    if status == 404:
        reason = "not_found"
    elif status in (401, 403):
        reason = "auth_failed"
    elif status == 429:
        reason = "rate_limited"
    elif status == 400:
        reason = "bad_request"
    else:
        reason = "http"
    return DrugError(f"{source}: HTTP {status}", reason=reason, status=status)


def _decode_json(source: str, body: bytes) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise DrugError(
                f"{source}: unreadable gzip response.", reason="bad_upstream_response"
            ) from exc
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise DrugError(
            f"{source}: response was not valid JSON.", reason="bad_upstream_response"
        ) from exc


def _split_dailymed_title(title: str | None) -> tuple[str | None, str | None]:
    """Split ``NAME ... [MANUFACTURER]`` into (name, company)."""
    if not title:
        return None, None
    match = re.match(r"^(.*?)\s*\[([^\[\]]+)\]\s*$", title)
    if match:
        return _clean(match.group(1)), _clean(match.group(2))
    return title, None


def normalize_dpd_product(
    row: Mapping[str, Any], *, source_url: str | None = None
) -> dict[str, Any]:
    """Normalize one Health Canada DPD ``drugproduct`` row."""
    brand = _clean(row.get("brand_name"))
    return {
        "name": brand,
        "brand_names": [brand] if brand else [],
        "din": _clean(row.get("drug_identification_number")),
        "ingredient": None,
        "company": _clean(row.get("company_name")),
        "status": None,
        "drug_code": _int_or_none(row.get("drug_code")),
        "class_name": _clean(row.get("class_name")),
        "descriptor": _clean(row.get("descriptor")),
        "last_update_date": _clean(row.get("last_update_date")),
        "source": "canada-dpd",
        "source_url": source_url,
    }


def normalize_dailymed_hit(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize one DailyMed ``spls.json`` hit."""
    setid = _clean(row.get("setid"))
    title = _clean(row.get("title"))
    name, company = _split_dailymed_title(title)
    return {
        "name": name,
        "brand_names": [name] if name else [],
        "din": None,
        "ingredient": None,
        "company": company,
        "status": None,
        "setid": setid.lower() if setid else None,
        "title": title,
        "published_date": _clean(row.get("published_date")),
        "spl_version": _int_or_none(row.get("spl_version")),
        "source": "us-dailymed",
        "source_url": f"{DAILYMED_PAGE_BASE}{setid}" if setid else None,
    }


def normalize_shortage(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize one Health Product Shortages Canada report.

    The list and detail endpoints use different field subsets; every lookup is
    defensive so a missing key becomes null rather than a fabricated value.
    """
    raw_id = row.get("id")
    if isinstance(raw_id, int) and not isinstance(raw_id, bool):
        report_id: int | str | None = raw_id
    else:
        report_id = _clean(raw_id)
    return {
        "id": report_id,
        "drug": _first_text(row, "brand_name", "drug_name", "drug", "product_name"),
        "company": _first_text(row, "company_name", "company"),
        "strength": _first_text(row, "strength", "strength_value"),
        "dosage_form": _first_text(row, "dosage_form", "form", "dosage"),
        "status": _first_text(row, "status", "report_status"),
        "type": _first_text(row, "type", "report_type"),
        "din": _first_text(row, "din"),
        "start_date": _first_text(
            row, "start_date", "shortage_start_date", "date_started"
        ),
        "estimated_end": _first_text(
            row,
            "estimated_end_date",
            "estimated_end",
            "end_date",
            "estimated_resolved_date",
        ),
        "tier": _first_text(row, "tier", "shortage_tier"),
        "updated_date": _first_text(
            row, "updated_date", "update_date", "last_updated"
        ),
        "source": "health-product-shortages-canada",
        "source_url": HPSC_HOME,
    }


def _node_text(element: ET.Element) -> str:
    return " ".join("".join(element.itertext()).split())


def _section_text(section: ET.Element, ns: str) -> str:
    """Plain text from a section's own <text> plus nested sub-section <text> nodes.

    Section <title> nodes are skipped so headings are not duplicated in the body;
    nested sub-sections (e.g. Warnings and Precautions, own text empty) are included.
    """
    parts: list[str] = []
    own = section.find(f"{ns}text")
    if own is not None:
        text = _node_text(own)
        if text:
            parts.append(text)
    for child in section.iter(f"{ns}section"):
        if child is section:
            continue
        node = child.find(f"{ns}text")
        if node is not None:
            text = _node_text(node)
            if text:
                parts.append(text)
    return " ".join(" ".join(parts).split())


def _spl_effective_date(root: ET.Element, ns: str) -> str | None:
    node = root.find(f"{ns}effectiveTime")
    value = _clean(node.get("value")) if node is not None else None
    if value and len(value) >= 8 and value[:8].isdigit():
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}"
    return value


def parse_spl_label(body: bytes, setid: str) -> dict[str, Any]:
    """Parse DailyMed SPL XML into capped, plain-text sections."""
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise DrugError(
            "us-dailymed: label XML could not be parsed.",
            reason="bad_upstream_response",
        ) from exc
    ns = "{urn:hl7-org:v3}" if root.tag.startswith("{") else ""

    title_node = root.find(f"{ns}title")
    title_text = _cap(_node_text(title_node) if title_node is not None else None, 300)

    manufacturer = None
    org = root.find(
        f"{ns}author/{ns}assignedEntity/{ns}representedOrganization/{ns}name"
    )
    if org is not None:
        manufacturer = _clean(_node_text(org))

    found: dict[str, str] = {}
    truncated = False
    for section in root.iter(f"{ns}section"):
        code_node = section.find(f"{ns}code")
        code = (code_node.get("code") if code_node is not None else "") or ""
        key = CODE_TO_SECTION.get(code.strip())
        if key is None or key in found:
            continue
        text = _section_text(section, ns)
        if not text:
            continue
        if len(text) > MAX_LABEL_SECTION_CHARS:
            truncated = True
        capped = _cap(text, MAX_LABEL_SECTION_CHARS)
        if capped:
            found[key] = capped

    sections: dict[str, str] = {}
    total = 0
    for key, _code in SECTION_CODES:
        if key not in found:
            continue
        value = found[key]
        remaining = MAX_LABEL_TOTAL_CHARS - total
        if remaining <= 1:
            truncated = True
            break
        if len(value) > remaining:
            value = value[: remaining - 1].rstrip() + "…"
            truncated = True
        sections[key] = value
        total += len(value)

    uses = _cap(
        _strip_html(sections.get("indications_and_usage")) if sections else None,
        MAX_USES_CHARS,
    )
    return {
        "setid": setid,
        "title_from_xml": title_text,
        "manufacturer": manufacturer,
        "effective_date": _spl_effective_date(root, ns),
        "uses_short": uses,
        "sections": sections,
        "section_keys": list(sections.keys()),
        "truncated": truncated,
    }


def _interleave(
    buckets: list[tuple[str, list[dict[str, Any]]]], limit: int
) -> list[dict[str, Any]]:
    """Round-robin merge so a multi-source search stays balanced."""
    out: list[dict[str, Any]] = []
    index = {name: 0 for name, _rows in buckets}
    while len(out) < limit:
        added = False
        for name, rows in buckets:
            position = index[name]
            if position < len(rows):
                out.append(rows[position])
                index[name] = position + 1
                added = True
                if len(out) >= limit:
                    break
        if not added:
            break
    return out


class DrugStore:
    def __init__(self, services: Any, *, fetcher: Fetcher | None = None) -> None:
        self._services = services
        self._fetcher = fetcher
        self._settings = self._read_settings()

    # -- settings -------------------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULTS.items():
            try:
                value = settings.get(key, default)
            except Exception:
                continue
            if value is not None:
                out[key] = value
        return out

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw = _num(self._settings.get(key))
        if raw is None or not float(raw).is_integer():
            return default
        return max(low, min(high, int(raw)))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 15, 1, 120))

    def _default_search_limit(self) -> int:
        return self._int_setting(
            "default_search_limit", DEFAULT_SEARCH_LIMIT, 1, MAX_SEARCH_LIMIT
        )

    def _limit(self, limit: Any, default: int, cap: int) -> int:
        if limit is None:
            return max(1, min(cap, default))
        number = _int_or_none(limit)
        if number is None:
            return max(1, min(cap, default))
        return max(1, min(cap, number))

    def _shortages_credentials(self) -> tuple[str, str, str | None]:
        """Return ``(email, password, password_source)`` without ever logging values."""
        email = str(self._settings.get("shortages_api_email") or "").strip()
        password = str(self._settings.get("shortages_api_password") or "").strip()
        source = "settings" if password else None
        if not password:
            secrets = getattr(self._services, "secrets", None)
            if secrets is not None:
                try:
                    env_value = secrets.get("DRUG_DESK_SHORTAGES_PASSWORD")
                except Exception:  # noqa: BLE001 - unavailable scopes mean no secret
                    env_value = None
                if isinstance(env_value, str) and env_value.strip():
                    password = env_value.strip()
                    source = "environment"
        return email, password, source

    # -- HTTP -----------------------------------------------------------------

    def _fetch(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        data: bytes | None = None,
        max_bytes: int = MAX_JSON_BYTES,
        source: str = "request",
    ) -> HttpResult:
        merged: dict[str, str] = {"User-Agent": USER_AGENT}
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items() if v is not None})
        if self._fetcher is not None:
            try:
                result = self._fetcher(method, url, dict(merged), data)
            except DrugError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise DrugError(
                    f"{source}: request failed ({type(exc).__name__})",
                    reason="network",
                ) from exc
            status = int(getattr(result, "status", 200) or 0)
            body = bytes(getattr(result, "body", b"") or b"")
            resp_headers = {
                str(k).lower(): str(v)
                for k, v in dict(getattr(result, "headers", {}) or {}).items()
            }
            if status >= 400:
                raise _http_error(source, status)
            if len(body) > max_bytes:
                raise DrugError(f"{source}: response too large", reason="too_large")
            return HttpResult(status=status, headers=resp_headers, body=body)

        request = urllib.request.Request(url, data=data, headers=merged, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise DrugError(
                        f"{source}: response too large", reason="too_large"
                    )
                status = int(getattr(response, "status", 200) or 200)
                resp_headers = {
                    str(k).lower(): str(v)
                    for k, v in dict(getattr(response, "headers", {}) or {}).items()
                }
                return HttpResult(status=status, headers=resp_headers, body=body)
        except DrugError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            try:
                exc.close()
            except Exception:  # noqa: BLE001 - best effort close
                pass
            raise _http_error(source, code) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise DrugError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc

    def _get_json(
        self,
        source: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        max_bytes: int = MAX_JSON_BYTES,
    ) -> Any:
        merged = {"Accept": "application/json"}
        if headers:
            merged.update(headers)
        result = self._fetch(
            "GET", url, headers=merged, max_bytes=max_bytes, source=source
        )
        return _decode_json(source, result.body)

    def _get_xml(self, source: str, url: str) -> bytes:
        # DailyMed answers 406 to ``Accept: application/xml``; ``*/*`` works.
        result = self._fetch(
            "GET",
            url,
            headers={"Accept": "*/*"},
            max_bytes=MAX_XML_BYTES,
            source=source,
        )
        return result.body

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        email, password, password_source = self._shortages_credentials()
        configured = bool(email and password)
        return {
            "ok": True,
            "plugin": "drug-desk",
            "version": VERSION,
            "keyless_sources": ["canada-dpd", "us-dailymed", "rxnorm", "openfda"],
            "auth_required_sources": ["canada-shortages"],
            "countries": ["Canada", "United States"],
            "coverage": (
                "Canada: Health Canada Drug Product Database (registry rows) and Health "
                "Product Shortages Canada (shortage/discontinuation reports). "
                "United States: NLM DailyMed (FDA-approved labels) and openFDA label "
                "Drug Interactions text. RxNorm supplies RxCUI resolution."
            ),
            "sources": {
                "canada_dpd": {
                    "name": "Health Canada Drug Product Database (DPD) API",
                    "base_url": DPD_BASE,
                    "endpoints": list(DPD_ENDPOINTS),
                    "search": "drugproduct/?brandname=<name> or ?din=<8 digits>",
                    "auth": "none",
                    "docs": DPD_DOCS_URL,
                    "coverage": "Canada — ~47,000 approved, marketed, dormant or cancelled drug products",
                    "notes": (
                        "Queries are always filtered by brandname or DIN; the full product "
                        "list is never downloaded. ingredient/status are null in search "
                        "rows because drugproduct/ does not include them."
                    ),
                },
                "us_dailymed": {
                    "name": "NLM DailyMed SPL API",
                    "base_url": DAILYMED_BASE,
                    "endpoints": {
                        "search": "spls.json?drug_name=&pagesize=&page=",
                        "detail": "spls/{setid}.xml",
                        "page": DAILYMED_PAGE_BASE + "{setid}",
                    },
                    "auth": "none",
                    "docs": DAILYMED_DOCS_URL,
                    "coverage": "United States — FDA-approved drug labels (SPL)",
                    "notes": (
                        "The detail .json form answers HTTP 415; labels are read as XML "
                        "and parsed with ElementTree. U.S. labeling may differ from "
                        "Canadian product monographs."
                    ),
                },
                "canada_shortages": {
                    "name": "Health Product Shortages Canada API (formerly Drug Shortages Canada)",
                    "base_url": HPSC_BASE,
                    "endpoints": {"login": "POST /login", "search": "GET /search"},
                    "auth": "required: free account email + password -> auth-token header",
                    "rate_limit": "1000 requests/hour per account",
                    "docs": HPSC_DOCS_URL,
                    "coverage": "Canada — shortage and discontinuation reports submitted by manufacturers",
                    "configured": configured,
                    "credential_source": password_source if configured else None,
                    "notes": (
                        "drugshortagescanada.ca/api/v1/drugshortages redirects to "
                        "healthproductshortages.ca and answers HTTP 404; the new API "
                        "requires an auth-token."
                    ),
                },
                "rxnorm": {
                    "name": "NLM RxNorm (RxNav) REST API",
                    "base_url": RXNORM_BASE,
                    "endpoints": {
                        "rxcui": "rxcui.json?name={name}",
                        "properties": "rxcui/{cui}/properties.json",
                        "drugs": "drugs.json?name={name}",
                    },
                    "auth": "none",
                    "coverage": "Global drug naming (RxNorm concepts)",
                    "notes": (
                        "Name -> RxCUI resolution is live. NLM retired the RxNav "
                        "drug-drug interaction API on 2024-01-02: "
                        "/REST/interaction/list.json returns HTTP 404 'Not found'."
                    ),
                },
                "openfda": {
                    "name": "openFDA drug label API",
                    "endpoint": OPENFDA_LABEL_URL,
                    "auth": "none (an API key is optional; not used by this plugin)",
                    "rate_limit": "240 requests/min and 1,000/day per IP without a key",
                    "coverage": "United States — FDA-approved drug label text",
                    "notes": (
                        "Used only for Drug Interactions section text because the RxNav "
                        "pairwise interaction API is retired."
                    ),
                },
            },
            "limits": {
                "query_chars_max": MAX_QUERY_CHARS,
                "search_results_max": MAX_SEARCH_LIMIT,
                "shortage_results_max": MAX_SHORTAGE_LIMIT,
                "label_matches_max": MAX_LABEL_MATCHES,
                "label_section_chars_max": MAX_LABEL_SECTION_CHARS,
                "label_total_chars_max": MAX_LABEL_TOTAL_CHARS,
                "interaction_chars_max": MAX_INTERACTION_CHARS,
                "json_bytes_max": MAX_JSON_BYTES,
                "xml_bytes_max": MAX_XML_BYTES,
                "interaction_drugs_min": MIN_LIST_ITEMS,
                "interaction_drugs_max": MAX_LIST_ITEMS,
            },
            "settings": {
                "request_timeout_seconds": self._timeout(),
                "default_search_limit": self._default_search_limit(),
                "shortages_credentials_configured": configured,
                "shortages_credential_source": password_source if configured else None,
            },
            "timeout_seconds": self._timeout(),
            "disclaimers": [
                "Informational only — not medical advice; no dosing advice is provided.",
                "Verify every medication detail with a pharmacist or physician and the official product label or monograph.",
                "drug_interactions returns FDA label Drug Interactions text, not an exhaustive pairwise interaction or severity check.",
                "Shortage reports are manufacturer-submitted and can lag actual supply; confirm with your pharmacy.",
                "U.S. DailyMed labeling may differ from Canadian product monographs; DPD rows cover Canadian products only.",
            ],
            "caveats": [
                "Health Canada DPD drugproduct rows do not include status or ingredients; those fields are null in drug_search results.",
                "DailyMed labels can be long; returned sections are capped and marked with an ellipsis when truncated.",
                "RxNorm name lookup can return several RxCUIs; the first is used and the rest are listed as candidates.",
                "Health Product Shortages Canada limits accounts to 1000 requests/hour and may return HTTP 429.",
                "DPD may be unreachable from some networks (direct TCP to health-products.canada.ca timed out from the Eva host when probed 2027-01-02); drug_search(source=all) returns DailyMed hits plus a per-source error.",
            ],
            "notes": [
                "Endpoints were verified live on 2027-01-02: DailyMed, RxNorm, RxNav properties and openFDA answered directly; DPD paths and shapes were confirmed from the live service via a remote fetch because host TCP to health-products.canada.ca timed out.",
                "The RxNav /REST/interaction/list.json endpoint returned HTTP 404 ('Not found'); NLM retired the drug-drug interaction features on 2024-01-02.",
                "No telemetry, subprocesses, extra dependencies or local files; requests go only to the hosts listed above over HTTPS.",
            ],
        }

    # -- search ---------------------------------------------------------------

    def _dpd_search(
        self, text: str, *, is_din: bool, limit: int
    ) -> list[dict[str, Any]]:
        params = {"lang": "en", "type": "json"}
        if is_din:
            params["din"] = text
        else:
            params["brandname"] = text
        url = f"{DPD_BASE}drugproduct/?{urllib.parse.urlencode(params)}"
        payload = self._get_json("Health Canada DPD", url)
        if isinstance(payload, dict):
            rows: list[Any] = [payload]
        elif isinstance(payload, list):
            rows = payload
        else:
            raise DrugError(
                "canada-dpd: unexpected response format",
                reason="bad_upstream_response",
            )
        results: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            item = normalize_dpd_product(row, source_url=url)
            if item["name"] or item["din"]:
                results.append(item)
        return results[:limit]

    def _dailymed_search(
        self, text: str, *, limit: int
    ) -> tuple[list[dict[str, Any]], int | None]:
        params = {"drug_name": text, "pagesize": limit, "page": 1}
        url = f"{DAILYMED_BASE}spls.json?{urllib.parse.urlencode(params)}"
        payload = self._get_json("DailyMed", url)
        if not isinstance(payload, dict):
            raise DrugError(
                "us-dailymed: unexpected response format",
                reason="bad_upstream_response",
            )
        data = payload.get("data")
        if not isinstance(data, list):
            raise DrugError(
                "us-dailymed: response did not include a data list",
                reason="bad_upstream_response",
            )
        metadata = payload.get("metadata")
        meta = metadata if isinstance(metadata, dict) else {}
        hits = [normalize_dailymed_hit(row) for row in data if isinstance(row, dict)]
        hits = [hit for hit in hits if hit["setid"]]
        return hits[:limit], _int_or_none(meta.get("total_elements"))

    def search(
        self, query: Any, *, source: Any = "all", limit: Any = None
    ) -> dict[str, Any]:
        text = _clean(query)
        if not text:
            raise DrugError("Search query must not be empty.", reason="invalid_query")
        if len(text) > MAX_QUERY_CHARS:
            raise DrugError(
                f"Search query is too long (max {MAX_QUERY_CHARS} characters).",
                reason="invalid_query",
            )
        src = str(source or "all").strip().lower()
        if src not in ("all", "canada", "us"):
            raise DrugError(
                "source must be one of: all, canada, us.", reason="invalid_source"
            )
        wanted = self._limit(limit, self._default_search_limit(), MAX_SEARCH_LIMIT)
        is_din = bool(DIN_RE.match(text))

        buckets: list[tuple[str, list[dict[str, Any]]]] = []
        errors: list[dict[str, str]] = []
        notes: list[str] = []
        source_counts: dict[str, int] = {}
        totals: dict[str, int | None] = {}

        if src in ("all", "canada"):
            try:
                rows = self._dpd_search(text, is_din=is_din, limit=wanted)
            except DrugError as exc:
                if src == "canada":
                    raise
                errors.append(
                    {"source": "canada-dpd", "reason": exc.reason, "message": str(exc)}
                )
            else:
                buckets.append(("canada-dpd", rows))
                source_counts["canada-dpd"] = len(rows)

        if src in ("all", "us"):
            if is_din and src == "all":
                notes.append(
                    "An 8-digit DIN identifies a Canadian product; the U.S. DailyMed "
                    "source was skipped for this query."
                )
            else:
                try:
                    rows, total = self._dailymed_search(text, limit=wanted)
                except DrugError as exc:
                    if src == "us":
                        raise
                    errors.append(
                        {
                            "source": "us-dailymed",
                            "reason": exc.reason,
                            "message": str(exc),
                        }
                    )
                else:
                    buckets.append(("us-dailymed", rows))
                    source_counts["us-dailymed"] = len(rows)
                    totals["us-dailymed"] = total

        results = _interleave(buckets, wanted)
        if not results:
            if errors:
                detail = "; ".join(
                    f"{item['source']}: {item['message']}" for item in errors
                )
                raise DrugError(
                    f"Drug search failed — {detail}", reason=errors[0]["reason"]
                )
            raise DrugError(
                f"No drug products matched {text!r}.", reason="not_found"
            )

        return {
            "ok": True,
            "query": text,
            "source": src,
            "count": len(results),
            "results": results,
            "source_counts": source_counts,
            "totals": totals,
            "errors": errors,
            "note": " ".join(notes) or None,
            "disclaimer": DISCLAIMER,
        }

    # -- shortages ------------------------------------------------------------

    def _shortages_login(self, email: str, password: str) -> str:
        data = urllib.parse.urlencode(
            {"email": email, "password": password}
        ).encode("utf-8")
        result = self._fetch(
            "POST",
            f"{HPSC_BASE}/login",
            headers={
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data=data,
            source="health-product-shortages",
        )
        token = None
        for key in ("auth-token", "auth_token"):
            value = result.headers.get(key)
            if value and value.strip():
                token = value.strip()
                break
        if not token:
            raise DrugError(
                "Health Product Shortages Canada login did not return an auth-token.",
                reason="auth_failed",
            )
        return token

    def shortages(self, *, query: Any = None, limit: Any = None) -> dict[str, Any]:
        text = _clean(query)
        if text and len(text) > MAX_QUERY_CHARS:
            raise DrugError(
                f"Search query is too long (max {MAX_QUERY_CHARS} characters).",
                reason="invalid_query",
            )
        wanted = self._limit(
            limit, DEFAULT_SHORTAGE_LIMIT, MAX_SHORTAGE_LIMIT
        )
        email, password, _source = self._shortages_credentials()
        if not email or not password:
            raise DrugError(
                "Health Product Shortages Canada's API requires a free account. Set "
                "shortages_api_email and DRUG_DESK_SHORTAGES_PASSWORD (profile secret) "
                "or shortages_api_password in the drug-desk plugin settings. The old "
                "keyless drugshortagescanada.ca/api/v1/drugshortages endpoint was "
                "retired in January 2026 and now returns HTTP 404.",
                reason="auth_required",
            )
        try:
            token = self._shortages_login(email, password)
        except DrugError as exc:
            if exc.status in (400, 401, 403) or exc.reason in (
                "bad_request",
                "auth_failed",
            ):
                raise DrugError(
                    "Health Product Shortages Canada login failed. Check "
                    "shortages_api_email and the account password (and that the "
                    "account email is verified).",
                    reason="auth_failed",
                ) from exc
            raise

        params: dict[str, Any] = {
            "limit": wanted,
            "offset": 0,
            "orderby": "id",
            "order": "asc",
        }
        if text:
            if DIN_RE.match(text):
                params["din"] = text
            else:
                params["term"] = text
        url = f"{HPSC_BASE}/search?{urllib.parse.urlencode(params)}"
        try:
            payload = self._get_json(
                "Health Product Shortages Canada", url, headers={"auth-token": token}
            )
        except DrugError as exc:
            if exc.status in (401, 403) or exc.reason == "auth_failed":
                raise DrugError(
                    "Health Product Shortages Canada rejected the API token (HTTP "
                    "401/403). Check the configured account credentials.",
                    reason="auth_failed",
                ) from exc
            raise
        if not isinstance(payload, dict):
            raise DrugError(
                "health-product-shortages: unexpected response format",
                reason="bad_upstream_response",
            )
        error = payload.get("error")
        if isinstance(error, dict) and "data" not in payload:
            message = (
                _clean(error.get("en"))
                or _clean(error.get("fr"))
                or "request was rejected"
            )
            raise DrugError(
                f"health-product-shortages: {message}", reason="bad_upstream_response"
            )
        data = payload.get("data")
        if not isinstance(data, list):
            raise DrugError(
                "health-product-shortages: response did not include a data list",
                reason="bad_upstream_response",
            )
        reports = [normalize_shortage(row) for row in data if isinstance(row, dict)]
        if not reports:
            if text:
                raise DrugError(
                    f"No shortage reports matched {text!r}.", reason="not_found"
                )
            raise DrugError(
                "No shortage reports are currently available.", reason="not_found"
            )
        reports = reports[:wanted]
        return {
            "ok": True,
            "query": text,
            "count": len(reports),
            "total": _int_or_none(payload.get("total")),
            "limit": wanted,
            "offset": _int_or_none(payload.get("offset")) or 0,
            "page": _int_or_none(payload.get("page")),
            "total_pages": _int_or_none(payload.get("total_pages")),
            "shortages": reports,
            "source": "Health Product Shortages Canada",
            "source_url": HPSC_HOME,
            "attribution": (
                "Health Product Shortages Canada (Health Canada) — "
                "https://healthproductshortages.ca"
            ),
            "note": (
                "Reports are submitted by manufacturers; supply can change before "
                "the reported dates — confirm availability with your pharmacy."
            ),
            "disclaimer": DISCLAIMER,
        }

    # -- labels ---------------------------------------------------------------

    def _label_meta_by_setid(self, setid: str) -> dict[str, Any] | None:
        url = f"{DAILYMED_BASE}spls.json?{urllib.parse.urlencode({'setid': setid})}"
        payload = self._get_json("DailyMed", url)
        if not isinstance(payload, dict):
            return None
        data = payload.get("data")
        if not isinstance(data, list) or not data:
            return None
        row = data[0]
        return normalize_dailymed_hit(row) if isinstance(row, dict) else None

    def _label_detail(self, setid: str) -> dict[str, Any]:
        url = f"{DAILYMED_BASE}spls/{setid}.xml"
        body = self._get_xml("DailyMed", url)
        return parse_spl_label(body, setid)

    def label(
        self, *, query: Any = None, setid: Any = None, limit: Any = None
    ) -> dict[str, Any]:
        text = _clean(query)
        sid = _clean(setid)
        matches: list[dict[str, Any]] = []
        match_count: int | None = None

        if sid:
            sid = sid.lower()
            if not SETID_RE.match(sid):
                raise DrugError(
                    "setid must be a DailyMed SPL setid UUID "
                    "(xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx).",
                    reason="invalid_setid",
                )
            try:
                meta = self._label_meta_by_setid(sid)
            except DrugError as exc:
                if exc.reason != "not_found":
                    raise
                meta = None
            if meta is None:
                raise DrugError(
                    f"No DailyMed label found for setid {sid}.", reason="not_found"
                )
            detail = self._label_detail(sid)
            title = meta.get("title") or detail.get("title_from_xml")
        elif text:
            if len(text) > MAX_QUERY_CHARS:
                raise DrugError(
                    f"Search query is too long (max {MAX_QUERY_CHARS} characters).",
                    reason="invalid_query",
                )
            wanted = self._limit(limit, DEFAULT_LABEL_MATCHES, MAX_LABEL_MATCHES)
            matches, match_count = self._dailymed_search(text, limit=wanted)
            if not matches:
                raise DrugError(
                    f"No drug label found on DailyMed for {text!r}.",
                    reason="not_found",
                )
            top = matches[0]
            sid = str(top["setid"])
            detail = self._label_detail(sid)
            title = top.get("title") or detail.get("title_from_xml")
        else:
            raise DrugError(
                "Provide a drug name (query) or a DailyMed setid.", reason="invalid_query"
            )

        return {
            "ok": True,
            "query": text or None,
            "setid": sid,
            "title": title,
            "manufacturer": detail.get("manufacturer"),
            "effective_date": detail.get("effective_date"),
            "uses_short": detail.get("uses_short"),
            "sections": detail.get("sections") or {},
            "section_keys": detail.get("section_keys") or [],
            "truncated": bool(detail.get("truncated")),
            "matches": matches,
            "match_count": match_count,
            "source": "us-dailymed",
            "url": f"{DAILYMED_PAGE_BASE}{sid}",
            "attribution": (
                "U.S. National Library of Medicine DailyMed — "
                "https://dailymed.nlm.nih.gov"
            ),
            "disclaimer": DISCLAIMER
            + " DailyMed content is FDA-approved U.S. labeling and may differ from "
            "Canadian product monographs.",
        }

    # -- interactions ---------------------------------------------------------

    def _resolve_rxcui(self, name: str) -> list[str]:
        url = f"{RXNORM_BASE}rxcui.json?{urllib.parse.urlencode({'name': name})}"
        payload = self._get_json("RxNorm", url)
        if not isinstance(payload, dict):
            return []
        group = payload.get("idGroup")
        ids = group.get("rxnormId") if isinstance(group, dict) else None
        out: list[str] = []
        if isinstance(ids, list):
            for raw in ids:
                value = _clean(raw)
                if value and value not in out:
                    out.append(value)
        return out

    def _rxcui_name(self, cui: str) -> str | None:
        url = f"{RXNORM_BASE}rxcui/{cui}/properties.json"
        try:
            payload = self._get_json("RxNorm", url)
        except DrugError as exc:
            if exc.reason == "not_found":
                return None
            raise
        if not isinstance(payload, dict):
            return None
        props = payload.get("properties")
        return _clean(props.get("name")) if isinstance(props, dict) else None

    def _openfda_label(self, name: str) -> dict[str, Any] | None:
        safe = re.sub(r'["\\]', " ", name).strip()
        if not safe:
            return None
        search = (
            f'openfda.generic_name:"{safe}" OR openfda.brand_name:"{safe}"'
        )
        url = (
            f"{OPENFDA_LABEL_URL}?"
            f"{urllib.parse.urlencode({'search': search, 'limit': 5})}"
        )
        try:
            payload = self._get_json("openFDA", url)
        except DrugError as exc:
            if exc.reason == "not_found":
                return None
            raise
        if not isinstance(payload, dict):
            return None
        results = payload.get("results")
        if not isinstance(results, list) or not results:
            return None
        rows = [row for row in results if isinstance(row, dict)]
        if not rows:
            return None
        # The top hit can be an OTC label without a Drug Interactions section;
        # prefer the first label that actually carries interaction text.
        for row in rows:
            raw = row.get("drug_interactions") or row.get("drug_interactions_table")
            if isinstance(raw, list) and any(str(item).strip() for item in raw):
                return row
            if isinstance(raw, str) and raw.strip():
                return row
        return rows[0]

    @staticmethod
    def _interaction_text(row: Mapping[str, Any]) -> str | None:
        raw = row.get("drug_interactions")
        if raw is None:
            raw = row.get("drug_interactions_table")
        if isinstance(raw, list):
            joined = " ".join(str(item) for item in raw if item)
        elif isinstance(raw, str):
            joined = raw
        else:
            joined = ""
        return _cap(_strip_html(joined), MAX_INTERACTION_CHARS)

    def interactions(
        self, *, rxcuis: Any = None, names: Any = None
    ) -> dict[str, Any]:
        cui_list = _normalize_list(rxcuis)
        name_list = _normalize_list(names)
        if cui_list and name_list:
            raise DrugError(
                "Provide either rxcuis or names, not both.", reason="invalid_input"
            )
        if not cui_list and not name_list:
            raise DrugError(
                "Provide 2-8 RxCUIs (rxcuis) or 2-8 drug names (names).",
                reason="invalid_input",
            )
        values = cui_list or name_list
        if len(values) < MIN_LIST_ITEMS:
            raise DrugError(
                f"At least {MIN_LIST_ITEMS} drugs are required for an interaction lookup.",
                reason="invalid_input",
            )
        if len(values) > MAX_LIST_ITEMS:
            raise DrugError(
                f"At most {MAX_LIST_ITEMS} drugs are accepted per lookup.",
                reason="invalid_input",
            )
        for value in values:
            if len(value) > MAX_QUERY_CHARS:
                raise DrugError(
                    f"Each drug name is limited to {MAX_QUERY_CHARS} characters.",
                    reason="invalid_input",
                )

        entries: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []

        if name_list:
            for raw in name_list:
                entry: dict[str, Any] = {
                    "input": raw,
                    "name": raw,
                    "rxcui": None,
                    "resolved": False,
                }
                try:
                    ids = self._resolve_rxcui(raw)
                except DrugError as exc:
                    errors.append(
                        {
                            "drug": raw,
                            "stage": "rxnorm",
                            "reason": exc.reason,
                            "message": str(exc),
                        }
                    )
                else:
                    if ids:
                        entry["rxcui"] = ids[0]
                        entry["resolved"] = True
                        if len(ids) > 1:
                            entry["rxcui_candidates"] = ids[:5]
                entries.append(entry)
        else:
            for raw in cui_list:
                if not CUI_RE.match(raw):
                    raise DrugError(
                        f"RxCUI must be 1-12 digits: {raw!r}", reason="invalid_cui"
                    )
                entry = {
                    "input": raw,
                    "name": None,
                    "rxcui": raw,
                    "resolved": False,
                }
                try:
                    resolved_name = self._rxcui_name(raw)
                except DrugError as exc:
                    errors.append(
                        {
                            "drug": raw,
                            "stage": "rxnorm",
                            "reason": exc.reason,
                            "message": str(exc),
                        }
                    )
                else:
                    if resolved_name:
                        entry["name"] = resolved_name
                        entry["resolved"] = True
                entries.append(entry)

        interactions: list[dict[str, Any]] = []
        missing: list[dict[str, Any]] = []
        for entry in entries:
            lookup = _clean(entry.get("name")) or (
                _clean(entry.get("input")) if name_list else None
            )
            if not lookup:
                missing.append(
                    {
                        "drug": entry.get("input"),
                        "rxcui": entry.get("rxcui"),
                        "reason": "rxnorm_name_unresolved",
                    }
                )
                continue
            try:
                row = self._openfda_label(lookup)
            except DrugError as exc:
                errors.append(
                    {
                        "drug": lookup,
                        "stage": "openfda",
                        "reason": exc.reason,
                        "message": str(exc),
                    }
                )
                missing.append(
                    {
                        "drug": lookup,
                        "rxcui": entry.get("rxcui"),
                        "reason": exc.reason,
                    }
                )
                continue
            if row is None:
                missing.append(
                    {
                        "drug": lookup,
                        "rxcui": entry.get("rxcui"),
                        "reason": "no_label",
                    }
                )
                continue
            description = self._interaction_text(row)
            if not description:
                missing.append(
                    {
                        "drug": lookup,
                        "rxcui": entry.get("rxcui"),
                        "reason": "no_drug_interactions_section",
                    }
                )
                continue
            ofda = row.get("openfda")
            openfda = ofda if isinstance(ofda, dict) else {}
            setid = _clean(row.get("set_id"))
            if not setid:
                spl_ids = openfda.get("spl_set_id")
                if isinstance(spl_ids, list) and spl_ids:
                    setid = _clean(spl_ids[0])
            interactions.append(
                {
                    "severity": None,
                    "description": description,
                    "drugs": [lookup],
                    "drug": lookup,
                    "rxcui": entry.get("rxcui"),
                    "source": "openFDA drug label (Drug Interactions section)",
                    "label_set_id": setid,
                    "label_url": f"{DAILYMED_PAGE_BASE}{setid}" if setid else None,
                    "kind": "label_section",
                }
            )

        if not interactions:
            if errors and len(errors) >= len(entries):
                raise DrugError(
                    f"Drug interaction lookup failed — {errors[0]['message']}",
                    reason=errors[0]["reason"],
                )
            raise DrugError(
                "No Drug Interactions label text was found for: "
                + ", ".join(str(item["drug"]) for item in missing or entries),
                reason="not_found",
            )

        return {
            "ok": True,
            "drugs": [
                {
                    "input": entry["input"],
                    "name": entry["name"],
                    "rxcui": entry["rxcui"],
                    "resolved": entry["resolved"],
                    **(
                        {"rxcui_candidates": entry["rxcui_candidates"]}
                        if entry.get("rxcui_candidates")
                        else {}
                    ),
                }
                for entry in entries
            ],
            "interactions": interactions,
            "missing": missing,
            "errors": errors,
            "pairwise_available": False,
            "source": "RxNorm (name -> RxCUI) + openFDA drug labels (Drug Interactions text)",
            "note": (
                "NLM retired the RxNav drug-drug interaction API on 2024-01-02; "
                "/REST/interaction/list.json now returns HTTP 404. This tool therefore "
                "returns each drug's FDA label 'Drug Interactions' section instead of a "
                "pairwise severity check. It is not a complete interaction checker — "
                "ask a pharmacist."
            ),
            "disclaimer": DISCLAIMER,
        }
