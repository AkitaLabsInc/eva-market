"""ClinicalTrials.gov API v2 access for the trial-scout plugin.

Search uses the keyless ClinicalTrials.gov API v2 studies endpoint
(``https://clinicaltrials.gov/api/v2/studies``) with the ``query.cond``,
``query.locn``, ``query.term``, ``filter.overallStatus``, ``pageSize``,
``countTotal`` and ``fields`` parameters. A single study comes from
``https://clinicaltrials.gov/api/v2/studies/{nctId}`` (no ``fields``
projection, so the full ``protocolSection`` is returned).

Live probes on 2027-01-02 confirmed the shapes used here: the search payload
is ``{totalCount, studies: [{protocolSection: {...}}], nextPageToken?}``;
``filter.overallStatus`` accepts comma-separated status enums and rejects
``ALL`` with HTTP 400 (the plugin omits the filter for ``ALL``); an unknown NCT
id answers HTTP 404 with a plain-text body; invalid parameters answer HTTP 400
with a plain-text message.

Production transport is stdlib ``urllib`` only: HTTPS, a per-request timeout, a
descriptive User-Agent and a response size cap. Tests inject a ``fetcher(url,
headers)`` returning decoded JSON or monkeypatch ``urllib.request.urlopen`` so
no test touches the network.

ClinicalTrials.gov is a registry of self-reported study information. Records
can lag, be incomplete, or change status; nothing here is medical advice.
"""
from __future__ import annotations

import gzip
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "Eva Trial Scout/0.1 (contact@example.invalid)"

API_BASE = "https://clinicaltrials.gov/api/v2/studies"
STUDY_PAGE_BASE = "https://clinicaltrials.gov/study/"

# Projection used for search so each hit stays compact. Verified live
# 2027-01-02 (LocationState and LocationFacility are accepted field names).
SEARCH_FIELDS = (
    "NCTId",
    "BriefTitle",
    "OverallStatus",
    "Phase",
    "LeadSponsorName",
    "EnrollmentCount",
    "Condition",
    "InterventionName",
    "StartDate",
    "CompletionDate",
    "StudyType",
    "LocationCity",
    "LocationState",
    "LocationCountry",
    "LocationFacility",
    "PrimaryCompletionDate",
)

MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_LIMIT = 25
DEFAULT_LIMIT = 10
MAX_QUERY_CHARS = 256
MAX_LOCATION_CHARS = 128
LOCATIONS_TOP_SEARCH = 5
LOCATIONS_TOP_DETAIL = 10
PRIMARY_OUTCOMES_MAX = 5
CONTACTS_MAX = 3
BRIEF_SUMMARY_MAX_CHARS = 1200
CRITERIA_MAX_CHARS = 4000

DEFAULT_STATUS = "RECRUITING"
STATUS_ALL = "ALL"
# Every value ClinicalTrials.gov accepted for filter.overallStatus in the live
# probe on 2027-01-02 ("ENROLLING" was rejected with HTTP 400).
ALLOWED_STATUSES = (
    "RECRUITING",
    "NOT_YET_RECRUITING",
    "ACTIVE_NOT_RECRUITING",
    "COMPLETED",
    "ENROLLING_BY_INVITATION",
    "TERMINATED",
    "SUSPENDED",
    "WITHDRAWN",
    "UNKNOWN",
    "AVAILABLE",
)

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 15,
    "default_search_limit": DEFAULT_LIMIT,
}

# ClinicalTrials.gov ids are "NCT" followed by exactly 8 ASCII digits.
NCT_RE = re.compile(r"^NCT[0-9]{8}$")

DISCLAIMER = (
    "Not medical advice. ClinicalTrials.gov is a registry of self-reported study "
    "information; records can lag, be incomplete or change. Eligibility and "
    "recruitment status must be confirmed with the study team, and decisions "
    "about care belong with a qualified clinician."
)
ATTRIBUTION = "ClinicalTrials.gov — https://clinicaltrials.gov"

Fetcher = Callable[[str, dict[str, str]], Any]


class TrialError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


# -- small normalizers -------------------------------------------------------


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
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
    return int(number) if number.is_integer() else number


def _int_or_none(value: Any) -> int | None:
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _string_list(value: Any) -> list[str]:
    """Normalize a list (or comma string) of strings, de-duplicated in order."""
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else str(value).split(",")
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = _clean(item)
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out


def _shorten(value: Any, limit: int) -> tuple[str | None, bool, int]:
    """Trim long prose to ``limit`` characters; disclose whether it was cut.

    Unlike ``_clean``, this keeps paragraph line breaks (eligibility criteria and
    brief summaries are multi-line text) while collapsing runs of spaces.
    """
    text = _clean_text(value)
    if not text:
        return None, False, 0
    total = len(text)
    if total <= limit:
        return text, False, total
    return text[: limit - 1].rstrip() + "…", True, total


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    lines = [" ".join(line.split()) for line in text.split("\n")]
    text = "\n".join(lines).strip()
    return text or None


def _date(struct: Any) -> str | None:
    return _clean(_as_dict(struct).get("date"))


def _phases(value: Any) -> str | None:
    phases = _string_list(value)
    return ", ".join(phases) if phases else None


def _intervention_names(value: Any) -> list[str]:
    items = value if isinstance(value, list) else []
    names: list[str] = []
    for item in items:
        if isinstance(item, dict):
            name = _clean(item.get("name"))
        else:
            name = _clean(item)
        if name:
            names.append(name)
    return _string_list(names)


def _interventions_detail(value: Any) -> list[dict[str, Any]]:
    items = value if isinstance(value, list) else []
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = _clean(item.get("name"))
        if not name:
            continue
        out.append({"name": name, "type": _clean(item.get("type"))})
    return out


def _locations(value: Any, cap: int) -> tuple[list[dict[str, Any]], int]:
    """Return the first ``cap`` unique locations and the total unique count."""
    items = value if isinstance(value, list) else []
    unique: list[dict[str, Any]] = []
    seen: set[tuple[str | None, ...]] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        loc = {
            "facility": _clean(item.get("facility")),
            "city": _clean(item.get("city")),
            "state": _clean(item.get("state")),
            "country": _clean(item.get("country")),
        }
        if not any(loc.values()):
            continue
        key = tuple(loc[name] for name in ("facility", "city", "state", "country"))
        if key in seen:
            continue
        seen.add(key)
        unique.append(loc)
    return unique[:cap], len(unique)


def _contacts(value: Any, cap: int) -> tuple[list[dict[str, Any]], int]:
    items = value if isinstance(value, list) else []
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        contact = {
            "name": _clean(item.get("name")),
            "role": _clean(item.get("role")),
            "phone": _clean(item.get("phone")),
            "email": _clean(item.get("email")),
        }
        if not any(contact.values()):
            continue
        out.append(contact)
    return out[:cap], len(out)


def _outcomes(value: Any, cap: int) -> tuple[list[dict[str, Any]], int]:
    items = value if isinstance(value, list) else []
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        measure = _clean(item.get("measure"))
        if not measure:
            continue
        out.append(
            {
                "measure": measure,
                "timeframe": _clean(item.get("timeFrame")),
                "description": _clean(item.get("description")),
            }
        )
    return out[:cap], len(out)


def normalize_nct_id(raw: Any) -> str:
    """Validate a ClinicalTrials.gov id exactly as NCT + 8 digits."""
    text = "" if raw is None else str(raw).strip()
    if not NCT_RE.match(text):
        raise TrialError(
            "nct_id must be a ClinicalTrials.gov id in the form NCT######## "
            "(NCT followed by exactly 8 digits).",
            reason="invalid_nct_id",
        )
    return text


def _parse_status(status: Any) -> tuple[str, list[str]]:
    """Return (label, statuses) where statuses is [] for ALL.

    Accepts a single status, a comma-separated list, or ALL (case-insensitive);
    ``None`` defaults to RECRUITING.
    """
    if status is None:
        status = DEFAULT_STATUS
    text = _clean(status)
    if not text:
        raise TrialError(
            "status must be one of the ClinicalTrials.gov overall statuses or ALL.",
            reason="invalid_status",
        )
    tokens = [token.strip().upper() for token in text.split(",") if token.strip()]
    if not tokens:
        raise TrialError(
            "status must be one of the ClinicalTrials.gov overall statuses or ALL.",
            reason="invalid_status",
        )
    if STATUS_ALL in tokens:
        if len(tokens) > 1:
            raise TrialError(
                "status ALL cannot be combined with other statuses.",
                reason="invalid_status",
            )
        return STATUS_ALL, []
    invalid = [token for token in tokens if token not in ALLOWED_STATUSES]
    if invalid:
        allowed = ", ".join(ALLOWED_STATUSES)
        raise TrialError(
            f"Unknown trial status {invalid[0]!r}; allowed: {allowed}, or ALL.",
            reason="invalid_status",
        )
    # De-duplicate while keeping the caller's order.
    unique: list[str] = []
    for token in tokens:
        if token not in unique:
            unique.append(token)
    return ",".join(unique), unique


def normalize_search_study(study: Any) -> dict[str, Any]:
    """Normalize one search hit (``studies[]``) into the plugin's stable shape."""
    section = _as_dict(_as_dict(study).get("protocolSection"))
    ident = _as_dict(section.get("identificationModule"))
    status = _as_dict(section.get("statusModule"))
    sponsor = _as_dict(section.get("sponsorCollaboratorsModule"))
    conditions = _as_dict(section.get("conditionsModule"))
    design = _as_dict(section.get("designModule"))
    arms = _as_dict(section.get("armsInterventionsModule"))
    contacts = _as_dict(section.get("contactsLocationsModule"))

    nct = _clean(ident.get("nctId"))
    locations, locations_count = _locations(
        contacts.get("locations"), LOCATIONS_TOP_SEARCH
    )
    return {
        "nct_id": nct,
        "title": _clean(ident.get("briefTitle")),
        "status": _clean(status.get("overallStatus")),
        "phase": _phases(design.get("phases")),
        "study_type": _clean(design.get("studyType")),
        "sponsor": _clean(_as_dict(sponsor.get("leadSponsor")).get("name")),
        "enrollment": _int_or_none(_as_dict(design.get("enrollmentInfo")).get("count")),
        "conditions": _string_list(conditions.get("conditions")),
        "interventions": _intervention_names(arms.get("interventions")),
        "start_date": _date(status.get("startDateStruct")),
        "completion_date": _date(status.get("completionDateStruct")),
        "primary_completion_date": _date(status.get("primaryCompletionDateStruct")),
        "locations_top": locations,
        "locations_count": locations_count,
        "url": f"{STUDY_PAGE_BASE}{nct}" if nct else None,
    }


def normalize_study(study: Any) -> dict[str, Any]:
    """Normalize a single-study payload (full ``protocolSection``)."""
    study = _as_dict(study)
    section = _as_dict(study.get("protocolSection"))
    ident = _as_dict(section.get("identificationModule"))
    status = _as_dict(section.get("statusModule"))
    sponsor = _as_dict(section.get("sponsorCollaboratorsModule"))
    conditions = _as_dict(section.get("conditionsModule"))
    design = _as_dict(section.get("designModule"))
    arms = _as_dict(section.get("armsInterventionsModule"))
    outcomes = _as_dict(section.get("outcomesModule"))
    eligibility = _as_dict(section.get("eligibilityModule"))
    contacts = _as_dict(section.get("contactsLocationsModule"))
    description = _as_dict(section.get("descriptionModule"))
    design_info = _as_dict(design.get("designInfo"))
    enrollment_info = _as_dict(design.get("enrollmentInfo"))

    nct = _clean(ident.get("nctId"))
    summary, summary_cut, summary_chars = _shorten(
        description.get("briefSummary"), BRIEF_SUMMARY_MAX_CHARS
    )
    criteria, criteria_cut, criteria_chars = _shorten(
        eligibility.get("eligibilityCriteria"), CRITERIA_MAX_CHARS
    )
    primary_outcomes, primary_total = _outcomes(
        outcomes.get("primaryOutcomes"), PRIMARY_OUTCOMES_MAX
    )
    locations, locations_count = _locations(
        contacts.get("locations"), LOCATIONS_TOP_DETAIL
    )
    contact_rows, contacts_count = _contacts(
        contacts.get("centralContacts"), CONTACTS_MAX
    )
    collaborator_items = sponsor.get("collaborators")
    if not isinstance(collaborator_items, list):
        collaborator_items = []
    collaborators = [
        name
        for name in (
            _clean(_as_dict(item).get("name")) for item in collaborator_items
        )
        if name
    ]
    healthy = eligibility.get("healthyVolunteers")
    has_results = study.get("hasResults")
    return {
        "nct_id": nct,
        "title": _clean(ident.get("briefTitle")),
        "official_title": _clean(ident.get("officialTitle")),
        "status": _clean(status.get("overallStatus")),
        "status_verified_date": _clean(status.get("statusVerifiedDate")),
        "phase": _phases(design.get("phases")),
        "study_type": _clean(design.get("studyType")),
        "sponsor": _clean(_as_dict(sponsor.get("leadSponsor")).get("name")),
        "collaborators": _string_list(collaborators),
        "enrollment": _int_or_none(enrollment_info.get("count")),
        "enrollment_type": _clean(enrollment_info.get("type")),
        "conditions": _string_list(conditions.get("conditions")),
        "interventions": _interventions_detail(arms.get("interventions")),
        "design": {
            "allocation": _clean(design_info.get("allocation")),
            "intervention_model": _clean(design_info.get("interventionModel")),
            "primary_purpose": _clean(design_info.get("primaryPurpose")),
            "masking": _clean(_as_dict(design_info.get("maskingInfo")).get("masking")),
        },
        "start_date": _date(status.get("startDateStruct")),
        "primary_completion_date": _date(status.get("primaryCompletionDateStruct")),
        "completion_date": _date(status.get("completionDateStruct")),
        "first_posted_date": _date(status.get("studyFirstPostDateStruct")),
        "last_update_posted_date": _date(status.get("lastUpdatePostDateStruct")),
        "brief_summary": summary,
        "brief_summary_truncated": summary_cut,
        "brief_summary_chars": summary_chars,
        "eligibility": {
            "sex": _clean(eligibility.get("sex")),
            "minimum_age": _clean(eligibility.get("minimumAge")),
            "maximum_age": _clean(eligibility.get("maximumAge")),
            "healthy_volunteers": healthy if isinstance(healthy, bool) else None,
            "std_ages": _string_list(eligibility.get("stdAges")),
            "criteria": criteria,
            "criteria_truncated": criteria_cut,
            "criteria_chars": criteria_chars,
        },
        "primary_outcomes": primary_outcomes,
        "primary_outcomes_total": primary_total,
        "primary_outcomes_truncated": primary_total > len(primary_outcomes),
        "locations_top": locations,
        "locations_count": locations_count,
        "contacts_top": contact_rows,
        "contacts_count": contacts_count,
        "has_results": has_results if isinstance(has_results, bool) else None,
        "source_url": f"{STUDY_PAGE_BASE}{nct}" if nct else None,
        "attribution": ATTRIBUTION,
        "disclaimer": DISCLAIMER,
    }


def _decode_json(body: bytes) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise TrialError(
                "Upstream sent an unreadable gzip response.",
                reason="bad_upstream_response",
            ) from exc
    if len(body) > MAX_BODY_BYTES:
        raise TrialError("Response too large.", reason="too_large")
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise TrialError(
            "Upstream response was not valid JSON.", reason="bad_upstream_response"
        ) from exc


def _error_text(exc: urllib.error.HTTPError) -> str:
    """Read a short plain-text error body from ClinicalTrials.gov, if any."""
    try:
        raw = exc.read(512)
    except Exception:  # noqa: BLE001 - error body is best-effort diagnostics
        return ""
    if not raw:
        return ""
    text = raw.decode("utf-8", "replace").strip()
    if "<html" in text.lower() or "<!doctype" in text.lower():
        return ""
    return _clean(text[:200]) or ""


class TrialStore:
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
        return self._int_setting("default_search_limit", DEFAULT_LIMIT, 1, MAX_LIMIT)

    # -- HTTP -----------------------------------------------------------------

    def _fetch_json(self, source: str, url: str) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                return self._fetcher(url, dict(headers))
            except TrialError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise TrialError(
                    f"{source}: request failed ({type(exc).__name__})",
                    reason="network",
                ) from exc
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise TrialError(f"{source}: response too large", reason="too_large")
                return _decode_json(body)
        except TrialError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            if source == "study" and code == 404:
                raise TrialError(
                    "Trial was not found on ClinicalTrials.gov.", reason="not_found"
                ) from exc
            detail = _error_text(exc)
            suffix = f": {detail}" if detail else ""
            raise TrialError(
                f"{source}: HTTP {code}{suffix}", reason="http"
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise TrialError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise TrialError(
                f"{source}: response was not valid JSON",
                reason="bad_upstream_response",
            ) from exc

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "trial-scout",
            "version": VERSION,
            "keyless": True,
            "sources": {
                "search": {
                    "name": "ClinicalTrials.gov API v2 — studies search",
                    "endpoint": API_BASE,
                    "method": "GET",
                    "params": [
                        "query.cond",
                        "query.locn",
                        "query.term",
                        "filter.overallStatus",
                        "pageSize",
                        "countTotal",
                        "fields",
                    ],
                    "fields": list(SEARCH_FIELDS),
                },
                "detail": {
                    "name": "ClinicalTrials.gov API v2 — single study",
                    "endpoint": f"{API_BASE}/{{nct_id}}",
                    "method": "GET",
                },
                "study_page": f"{STUDY_PAGE_BASE}{{nct_id}}",
            },
            "limits": {
                "search_limit_max": MAX_LIMIT,
                "default_search_limit": self._default_search_limit(),
                "nct_id_format": "NCT######## (NCT followed by 8 digits)",
                "status_filter": list(ALLOWED_STATUSES) + [STATUS_ALL],
                "default_status": DEFAULT_STATUS,
                "query_max_chars": MAX_QUERY_CHARS,
                "location_max_chars": MAX_LOCATION_CHARS,
                "response_bytes_max": MAX_BODY_BYTES,
                "locations_top_search": LOCATIONS_TOP_SEARCH,
                "locations_top_detail": LOCATIONS_TOP_DETAIL,
                "primary_outcomes_max": PRIMARY_OUTCOMES_MAX,
                "contacts_max": CONTACTS_MAX,
                "brief_summary_max_chars": BRIEF_SUMMARY_MAX_CHARS,
                "eligibility_criteria_max_chars": CRITERIA_MAX_CHARS,
            },
            "settings": {
                "request_timeout_seconds": self._timeout(),
                "default_search_limit": self._default_search_limit(),
            },
            "timeout_seconds": self._timeout(),
            "not_medical_advice": True,
            "disclaimer": DISCLAIMER,
            "caveats": [
                "ClinicalTrials.gov is a registry of self-reported study information: records can lag, be incomplete, or change at any time.",
                "Recruiting status reflects the registry record, not real-world availability at a specific site; confirm with the study team.",
                "Not medical advice: only the study team can confirm eligibility, and care decisions belong with a qualified clinician.",
                "locations_top is a capped sample of registered sites, not the complete list (locations_count reports the total).",
                "brief_summary and eligibility.criteria may be truncated in detail output; the *_truncated and *_chars flags disclose this.",
                "Search returns ClinicalTrials.gov's relevance order; count is the registry's totalCount for the query, not the number returned.",
            ],
            "notes": [
                "Endpoints, parameters and response shape verified live on 2027-01-02: GET /api/v2/studies returns {totalCount, studies[], nextPageToken?}; GET /api/v2/studies/{nctId} returns {protocolSection, derivedSection?, hasResults?}.",
                "filter.overallStatus accepts comma-separated status enums; the API rejects ALL with HTTP 400, so the plugin omits the filter when status is ALL.",
                "An unknown NCT id answers HTTP 404 with a plain-text body; invalid parameters answer HTTP 400 with a plain-text message.",
                "No API key, account, telemetry, subprocesses or local files; calls contact only clinicaltrials.gov over HTTPS.",
            ],
        }

    # -- search ---------------------------------------------------------------

    def search(
        self,
        condition: Any = None,
        *,
        location: Any = None,
        term: Any = None,
        status: Any = None,
        limit: Any = None,
    ) -> dict[str, Any]:
        cond = _clean(condition)
        loc = _clean(location)
        term_text = _clean(term)
        if cond is None and term_text is None:
            raise TrialError(
                "Provide a condition (query.cond) or a term (query.term) to search trials.",
                reason="invalid_query",
            )
        for label, value in (("condition", cond), ("term", term_text)):
            if value is not None and len(value) > MAX_QUERY_CHARS:
                raise TrialError(
                    f"{label} is too long (max {MAX_QUERY_CHARS} characters).",
                    reason="invalid_query",
                )
        if loc is not None and len(loc) > MAX_LOCATION_CHARS:
            raise TrialError(
                f"location is too long (max {MAX_LOCATION_CHARS} characters).",
                reason="invalid_query",
            )
        status_label, statuses = _parse_status(status)
        if limit is None:
            page_size = self._default_search_limit()
        else:
            size_num = _int_or_none(limit)
            page_size = (
                self._default_search_limit()
                if size_num is None
                else max(1, min(MAX_LIMIT, size_num))
            )

        params: dict[str, str] = {}
        if cond is not None:
            params["query.cond"] = cond
        if loc is not None:
            params["query.locn"] = loc
        if term_text is not None:
            params["query.term"] = term_text
        if statuses:
            params["filter.overallStatus"] = ",".join(statuses)
        params["pageSize"] = str(page_size)
        params["countTotal"] = "true"
        params["fields"] = ",".join(SEARCH_FIELDS)
        url = f"{API_BASE}?{urllib.parse.urlencode(params)}"

        payload = self._fetch_json("search", url)
        if not isinstance(payload, dict):
            raise TrialError(
                "search: unexpected response format", reason="bad_upstream_response"
            )
        studies = payload.get("studies")
        if not isinstance(studies, list):
            raise TrialError(
                "search: response did not include a studies list",
                reason="bad_upstream_response",
            )
        results = [
            normalize_search_study(study)
            for study in studies
            if isinstance(study, dict)
        ]
        total = _int_or_none(payload.get("totalCount"))
        return {
            "ok": True,
            "condition": cond,
            "location": loc,
            "term": term_text,
            "status": status_label,
            "limit": page_size,
            "count": total if total is not None else len(results),
            "returned": len(results),
            "results": results,
            "attribution": ATTRIBUTION,
            "disclaimer": DISCLAIMER,
        }

    # -- detail ---------------------------------------------------------------

    def detail(self, nct_id: Any) -> dict[str, Any]:
        code = normalize_nct_id(nct_id)
        url = f"{API_BASE}/{code}"
        try:
            payload = self._fetch_json("study", url)
        except TrialError as exc:
            if exc.reason == "not_found":
                raise TrialError(
                    f"Trial {code} was not found on ClinicalTrials.gov.",
                    reason="not_found",
                ) from exc
            raise
        if not isinstance(payload, dict):
            raise TrialError(
                "study: unexpected response format", reason="bad_upstream_response"
            )
        if not isinstance(payload.get("protocolSection"), dict):
            raise TrialError(
                "study: response was missing protocolSection data",
                reason="bad_upstream_response",
            )
        result = normalize_study(payload)
        if not result.get("nct_id"):
            result["nct_id"] = code
            result["source_url"] = f"{STUDY_PAGE_BASE}{code}"
        return result
