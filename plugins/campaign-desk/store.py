"""US campaign finance via the OpenFEC API (campaign-desk plugin).

Endpoints live-verified on 2027-01-02 with ``api_key=DEMO_KEY``:

- ``GET https://api.open.fec.gov/v1/candidates/?q=Biden&per_page=2&api_key=DEMO_KEY``
  returned ``{"api_version": "1.0", "pagination": {...}, "results": [{candidate_id,
  name, office, office_full, party, party_full, state, district, cycles,
  election_years, active_through, has_raised_funds, last_file_date, ...}, ...]}``.
- ``GET /v1/candidates/search/?q=Biden`` returned the same candidate shape plus
  ``principal_committees``; the plugin uses the filterable ``/v1/candidates/`` list
  endpoint instead (it supports q, state, office and cycle).
- ``GET /v1/candidate/{candidate_id}/`` -> ``{"results": [{candidate fields,
  address_*}]}``.
- ``GET /v1/candidate/{candidate_id}/committees/`` and
  ``GET /v1/committees/?candidate_id=...`` -> committees.
- ``GET /v1/committee/{committee_id}/`` -> ``{"results": [{committee_id, name,
  committee_type, committee_type_full, designation, designation_full, candidate_ids,
  cycles, ...}]}``.
- ``GET /v1/committee/{committee_id}/totals/?cycle=2024`` -> ``{"results": [{cycle,
  receipts, disbursements, last_cash_on_hand_end_period, individual_contributions,
  coverage_start_date, coverage_end_date, ...}]}``.
- ``GET /v1/schedules/schedule_a/?committee_id=&two_year_transaction_period=2024&
  per_page=1`` -> ``{"pagination": {count, is_count_exact, page, pages, per_page,
  last_indexes}, "results": [{contributor_name, contributor_employer,
  contributor_occupation, contribution_receipt_amount, contribution_receipt_date,
  contributor_city, contributor_state, receipt_type, receipt_type_desc, is_individual,
  entity_type, amendment_indicator, sub_id, committee, ...}]}``.

The DEMO_KEY fallback is shared and low-limited: after a handful of calls the API
answered HTTP 429 ``{"error": {"code": "OVER_RATE_LIMIT", "message": "You have
exceeded your rate limit of 40 calls per hour for the DEMO_KEY, 1000 calls per hour
for a personal key, or 120 calls per minute for an upgraded key. ..."}}`` with
``Retry-After`` and ``X-Ratelimit-Limit: 10`` headers. That is surfaced as a
``rate_limited`` campaign error.

Queries are read-only HTTPS GETs with stdlib ``urllib``, timeouts, ``urlencode`` and a
descriptive User-Agent against ``https://api.open.fec.gov`` only. Tool arguments never
carry URLs. Keys come from plugin settings or the profile environment/secrets store
(``OPENFEC_API_KEY``, ``FEC_API_KEY`` or ``OPENSFEC_API_KEY``) and are redacted from
every response and error message. No cache, database, telemetry or subprocesses.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

VERSION = "0.1.0"
VERIFIED_AT = "2027-01-02"
API_BASE = "https://api.open.fec.gov"
CANDIDATES_ENDPOINT = f"{API_BASE}/v1/candidates/"
CANDIDATE_ENDPOINT = f"{API_BASE}/v1/candidate/{{candidate_id}}/"
CANDIDATE_COMMITTEES_ENDPOINT = f"{API_BASE}/v1/candidate/{{candidate_id}}/committees/"
COMMITTEE_ENDPOINT = f"{API_BASE}/v1/committee/{{committee_id}}/"
COMMITTEE_TOTALS_ENDPOINT = f"{API_BASE}/v1/committee/{{committee_id}}/totals/"
SCHEDULE_A_ENDPOINT = f"{API_BASE}/v1/schedules/schedule_a/"
SITE_BASE = "https://www.fec.gov/data"
USER_AGENT = "EvaCampaignDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_ERROR_CHARS = 240
DEMO_KEY = "DEMO_KEY"
ENV_NAMES = ("OPENFEC_API_KEY", "FEC_API_KEY", "OPENSFEC_API_KEY")
SIGNUP_URL = "https://api.data.gov/signup/"
DEFAULT_TIMEOUT = 20
MIN_TIMEOUT = 1
MAX_TIMEOUT = 120
DEFAULT_CANDIDATE_LIMIT = 10
MAX_CANDIDATE_LIMIT = 20
DEFAULT_COMMITTEE_LIMIT = 20
MAX_COMMITTEE_LIMIT = 50
DEFAULT_CONTRIBUTION_LIMIT = 10
MAX_CONTRIBUTION_LIMIT = 25
DEFAULT_CONTRIBUTION_CYCLE = 2026
MIN_CYCLE = 1980
MAX_CYCLE = 2030
MAX_QUERY_CHARS = 100

OFFICE_CODES = {
    "house": "H",
    "h": "H",
    "senate": "S",
    "s": "S",
    "president": "P",
    "p": "P",
}
STATE_CODES = frozenset({
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL",
    "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT",
    "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI",
    "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC", "AS",
    "GU", "MP", "PR", "VI", "US",
})
CANDIDATE_ID_RE = re.compile(r"^[HSP][A-Z0-9]{8}$")
COMMITTEE_ID_RE = re.compile(r"^C[0-9]{8}$")

DEFAULT_SETTINGS: dict[str, Any] = {
    "openfec_api_key": "",
    "allow_demo_key": True,
    "request_timeout_seconds": DEFAULT_TIMEOUT,
}

CAVEATS = [
    "FEC filings are self-reported by campaigns and committees and can be amended later; figures can change as amendments are filed. OpenFEC data are updated nightly per FEC documentation.",
    "FEC records show reported contributions and totals as filed; contributor names, employers and occupations are not verified by the FEC and do not establish legality, intent or wrongdoing.",
    "Schedule A rows are itemized receipts only: unitemized small-dollar contributions appear only in committee totals. Rows may include refunds, transfers, memo entries, conduits and non-individual receipts — check receipt_type and entity_type.",
    "Committee totals and contributions cover the requested two-year election cycle (named for its ending even year), not a candidate's whole career. A candidate can have several committees across cycles and candidate ids are per office, not per person.",
    "Results are capped by limit and are a slice of OpenFEC's default ordering, not an exhaustive or ranked list. pagination.count may be inexact for Schedule A.",
    "This is civic data, not voting advice, endorsement, legal or tax advice. Verify material facts against the official FEC filings at https://www.fec.gov/data/ before relying on them.",
    "The DEMO_KEY fallback is shared and low-limited (FEC's 429 message: 40 calls per hour for DEMO_KEY; 1,000 calls per hour for a personal key). HTTP 429 becomes a ToolError with reason rate_limited.",
]

VERIFICATION = (
    "Live-verified on 2027-01-02 with api_key=DEMO_KEY: GET /v1/candidates/?q=Biden"
    "&per_page=2 -> HTTP 200 {api_version, pagination, results:[{candidate_id, name, "
    "office, office_full, party, party_full, state, district, cycles, election_years, "
    "active_through, has_raised_funds, last_file_date, ...}]}; GET /v1/candidates/search/"
    "?q=Biden -> HTTP 200 with the same shape plus principal_committees; GET "
    "/v1/candidate/P80000722/ -> HTTP 200 (results[0] candidate); GET "
    "/v1/candidate/P80000722/committees/ -> HTTP 200 (4 committees); GET "
    "/v1/committees/?candidate_id=P80000722 -> HTTP 200; GET /v1/committee/C00703975/ -> "
    "HTTP 200; GET /v1/committee/C00703975/totals/?cycle=2024 -> HTTP 200 (results[0] "
    "with receipts, disbursements, last_cash_on_hand_end_period, individual_contributions, "
    "coverage dates, cycle); GET /v1/schedules/schedule_a/?committee_id=C00703975"
    "&two_year_transaction_period=2024&per_page=1 -> HTTP 200 (results[0] with "
    "contributor_name, contributor_employer, contributor_occupation, "
    "contribution_receipt_amount, contribution_receipt_date, contributor_city, "
    "contributor_state, receipt_type, receipt_type_desc, is_individual, entity_type, "
    "amendment_indicator, sub_id, nested committee; pagination.count=11237988 with "
    "is_count_exact=false). After these probes DEMO_KEY hit its limit: HTTP 429 "
    "{error:{code:OVER_RATE_LIMIT, message:'You have exceeded your rate limit of 40 calls "
    "per hour for the DEMO_KEY, 1000 calls per hour for a personal key, or 120 calls per "
    "minute for an upgraded key...'}} with Retry-After and X-Ratelimit-Limit: 10 headers. "
    "Subsequent plugin-level calls on 2027-01-02 (campaign_candidates, campaign_contributions) "
    "returned HTTP 429 and were surfaced as CampaignError/ToolError reason rate_limited with "
    "the DEMO_KEY hint and Retry-After (24307-24308 seconds)."
)

UNVERIFIED = [
    "state/office/cycle filter combinations on /v1/candidates/ follow OpenFEC's documented parameters but were not separately probed before DEMO_KEY hit its hourly limit (only q=Biden was probed live).",
    "404/401/400 error bodies were not observed live after the rate limit was reached; the plugin maps them generically (not_found, auth_failed, bad_request).",
    "Committee detail with include_totals=false skips the totals request by design; only the detail endpoint was separately verified.",
    "Candidate detail endpoint /v1/candidate/{id}/ was verified but is not used by the current tools (candidates come from /v1/candidates/).",
]

Fetcher = Callable[[str, dict[str, str]], Any]


class CampaignError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _short(text: str, *, max_length: int = MAX_ERROR_CHARS) -> str:
    text = " ".join(str(text).split())
    if len(text) > max_length:
        text = text[: max_length - 1].rstrip() + "…"
    return text


def _num_or_none(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if number != number or number in (float("inf"), float("-inf")):
            return None
        return number
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    try:
        text = str(value).strip()
        return int(text) if text else None
    except (TypeError, ValueError):
        return None


def _str_list(value: Any) -> list[str] | None:
    if not isinstance(value, (list, tuple)):
        return None
    out = [text for item in value if (text := _clean(item))]
    return out or None


def _int_list(value: Any) -> list[int] | None:
    if not isinstance(value, (list, tuple)):
        return None
    out = [n for item in value if (n := _int_or_none(item)) is not None]
    return out or None


def _secrets_to_redact(key: str) -> tuple[str, ...]:
    """Only real keys are redacted; the literal DEMO_KEY is not a secret."""
    if not key or key == DEMO_KEY:
        return ()
    return (key,)


def _redact(text: Any, *keys: str) -> str:
    out = str(text)
    for key in keys:
        if not key:
            continue
        for variant in (key, urllib.parse.quote(key, safe="")):
            if variant:
                out = out.replace(variant, "***")
    return out


def _with_detail(base: str, detail: str) -> str:
    return f"{base} {detail}" if detail else base


def _decode_error_body(raw: Any) -> str:
    if isinstance(raw, (bytes, bytearray)):
        text = raw.decode("utf-8", "replace")
    else:
        text = str(raw or "")
    text = text.strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        data = None
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("code")
            if msg:
                return _short(str(msg))
        if isinstance(err, str) and err:
            return _short(err)
        msg = data.get("message")
        if msg:
            return _short(str(msg))
    text = re.sub(r"<[^>]*>", " ", text)
    return _short(text)


def _http_error_detail(exc: BaseException) -> str:
    try:
        raw = exc.read(2000)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - best-effort error detail
        return ""
    return _decode_error_body(raw)


def _retry_after(exc: BaseException) -> int | None:
    headers = getattr(exc, "headers", None)
    if headers is None:
        return None
    try:
        raw = headers.get("Retry-After")
    except Exception:  # noqa: BLE001 - header lookup is best-effort
        return None
    if raw is None:
        return None
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


def _pagination(payload: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "count": None,
        "is_count_exact": None,
        "page": None,
        "pages": None,
        "per_page": None,
    }
    raw = payload.get("pagination") if isinstance(payload, dict) else None
    if isinstance(raw, dict):
        out["count"] = _int_or_none(raw.get("count"))
        exact = raw.get("is_count_exact")
        out["is_count_exact"] = exact if isinstance(exact, bool) else None
        out["page"] = _int_or_none(raw.get("page"))
        out["pages"] = _int_or_none(raw.get("pages"))
        out["per_page"] = _int_or_none(raw.get("per_page"))
    return out


def _public_url(endpoint: str, params: dict[str, str]) -> str:
    shown = dict(params)
    shown["api_key"] = "REDACTED"
    return f"{endpoint}?{urllib.parse.urlencode(shown)}"


def _normalize_candidate(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    cid = _clean(raw.get("candidate_id"))
    if not cid:
        return None
    raised = raw.get("has_raised_funds")
    return {
        "candidate_id": cid,
        "name": _clean(raw.get("name")),
        "party": _clean(raw.get("party")),
        "party_full": _clean(raw.get("party_full")),
        "office": _clean(raw.get("office")),
        "office_full": _clean(raw.get("office_full")),
        "state": _clean(raw.get("state")),
        "district": _clean(raw.get("district")),
        "cycles": _int_list(raw.get("cycles")),
        "election_years": _int_list(raw.get("election_years")),
        "active_through": _int_or_none(raw.get("active_through")),
        "has_raised_funds": raised if isinstance(raised, bool) else None,
        "last_file_date": _clean(raw.get("last_file_date")),
        "url": f"{SITE_BASE}/candidate/{cid}/",
    }


def _normalize_committee(raw: Any, *, detail: bool = False) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    cid = _clean(raw.get("committee_id"))
    if not cid:
        return None
    item: dict[str, Any] = {
        "committee_id": cid,
        "name": _clean(raw.get("name")),
        "type": _clean(raw.get("committee_type_full")) or _clean(raw.get("committee_type")),
        "type_code": _clean(raw.get("committee_type")),
        "designation": _clean(raw.get("designation_full")) or _clean(raw.get("designation")),
        "designation_code": _clean(raw.get("designation")),
        "candidate_ids": _str_list(raw.get("candidate_ids")),
        "cycles": _int_list(raw.get("cycles")),
        "party": _clean(raw.get("party")),
        "state": _clean(raw.get("state")),
        "url": f"{SITE_BASE}/committee/{cid}/",
    }
    if detail:
        item.update({
            "treasurer_name": _clean(raw.get("treasurer_name")),
            "affiliated_committee_name": _clean(raw.get("affiliated_committee_name")),
            "filing_frequency": _clean(raw.get("filing_frequency")),
            "email": _clean(raw.get("email")),
        })
    return item


def _normalize_totals(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    cash = raw.get("last_cash_on_hand_end_period")
    if cash is None:
        cash = raw.get("cash_on_hand_end_period")
    return {
        "cycle": _int_or_none(raw.get("cycle")),
        "receipts": _num_or_none(raw.get("receipts")),
        "disbursements": _num_or_none(raw.get("disbursements")),
        "cash_on_hand": _num_or_none(cash),
        "individual_contributions": _num_or_none(raw.get("individual_contributions")),
        "coverage_start_date": _clean(raw.get("coverage_start_date")),
        "coverage_end_date": _clean(raw.get("coverage_end_date")),
    }


def _pick_totals(rows: list[Any], cycle: int | None) -> dict[str, Any] | None:
    """Pick the totals row for the requested cycle, or the newest cycle if none asked."""
    dicts = [row for row in rows if isinstance(row, dict)]
    if cycle is not None:
        for row in dicts:
            if _int_or_none(row.get("cycle")) == cycle:
                return row
        return None
    best: dict[str, Any] | None = None
    best_cycle: int | None = None
    for row in dicts:
        row_cycle = _int_or_none(row.get("cycle"))
        if best is None or (row_cycle is not None and (best_cycle is None or row_cycle > best_cycle)):
            best = row
            best_cycle = row_cycle
    return best


def _contributor_name(raw: dict[str, Any]) -> str | None:
    name = _clean(raw.get("contributor_name"))
    if name:
        return name
    parts = [_clean(raw.get("contributor_first_name")), _clean(raw.get("contributor_last_name"))]
    joined = " ".join(part for part in parts if part)
    return joined or None


def _normalize_contribution(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    receipt = (
        _clean(raw.get("receipt_type"))
        or _clean(raw.get("receipt_type_desc"))
        or _clean(raw.get("receipt_type_full"))
    )
    individual = raw.get("is_individual")
    return {
        "contributor_name": _contributor_name(raw),
        "employer": _clean(raw.get("contributor_employer")),
        "occupation": _clean(raw.get("contributor_occupation")),
        "amount": _num_or_none(raw.get("contribution_receipt_amount")),
        "date": _clean(raw.get("contribution_receipt_date")),
        "city": _clean(raw.get("contributor_city")),
        "state": _clean(raw.get("contributor_state")),
        "receipt_type": receipt,
        "is_individual": individual if isinstance(individual, bool) else None,
        "entity_type": _clean(raw.get("entity_type")),
        "amendment_indicator": _clean(raw.get("amendment_indicator")),
        "sub_id": _clean(raw.get("sub_id")),
    }


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return default


class CampaignStore:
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
        self._settings = self._read_settings()

    # -- settings -------------------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULT_SETTINGS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULT_SETTINGS.items():
            try:
                value = settings.get(key, default)
            except Exception:  # noqa: BLE001 - settings read must not break status
                continue
            if value is not None:
                out[key] = value
        return out

    def _setting(self, key: str) -> Any:
        return self._settings.get(key, DEFAULT_SETTINGS[key])

    def _allow_demo_key(self) -> bool:
        return _as_bool(self._setting("allow_demo_key"), True)

    def _timeout(self) -> float:
        value = self._setting("request_timeout_seconds")
        if isinstance(value, bool):
            number = DEFAULT_TIMEOUT
        else:
            try:
                number = int(value)
            except (TypeError, ValueError):
                number = DEFAULT_TIMEOUT
        return float(max(MIN_TIMEOUT, min(number, MAX_TIMEOUT)))

    def _resolve_key(self) -> tuple[str, str | None]:
        """Return ``(key, source)``: setting, then env/secrets, then DEMO_KEY fallback."""
        setting = str(self._setting("openfec_api_key") or "").strip()
        if setting:
            return setting, "settings"
        secrets = getattr(self._services, "secrets", None)
        for name in ENV_NAMES:
            value = None
            if secrets is not None:
                try:
                    value = secrets.get(name)
                except Exception:  # noqa: BLE001 - undeclared/unavailable secret store
                    value = None
            if not value:
                value = os.environ.get(name)
            text = str(value or "").strip()
            if text:
                return text, "env"
        if self._allow_demo_key():
            return DEMO_KEY, "demo"
        return "", None

    def _require_key(self) -> tuple[str, str]:
        key, source = self._resolve_key()
        if not key or source is None:
            raise CampaignError(
                "OpenFEC API key not configured. Set the openfec_api_key plugin setting or "
                "OPENFEC_API_KEY (or FEC_API_KEY) in the profile .env, or enable allow_demo_key "
                f"to use the low-limited DEMO_KEY fallback. Free keys: {SIGNUP_URL}",
                reason="missing_api_key",
            )
        return key, source

    # -- HTTP -----------------------------------------------------------------

    def _map_http_error(self, exc: BaseException, *, key: str, key_source: str) -> CampaignError:
        code = _int_or_none(getattr(exc, "code", 0)) or 0
        detail = _redact(_http_error_detail(exc), *_secrets_to_redact(key))
        if code == 429:
            message = "OpenFEC API: rate limited (HTTP 429)."
            if detail:
                message += f" {detail}"
            retry = _retry_after(exc)
            if retry is not None:
                message += f" Retry-After: {retry} seconds."
            if key_source == "demo":
                message += (
                    " DEMO_KEY fallback has low shared limits (OpenFEC's message: 40 calls per "
                    "hour for DEMO_KEY); wait for the window to reset or configure a personal key "
                    "with openfec_api_key / OPENFEC_API_KEY (or FEC_API_KEY) — free keys at "
                    f"{SIGNUP_URL}."
                )
            else:
                message += (
                    " Wait and retry; OpenFEC's limit message allows 1,000 calls per hour for a "
                    "personal key."
                )
            return CampaignError(message, reason="rate_limited", status=code)
        if code in (401, 403):
            text = _with_detail(f"OpenFEC API rejected the API key (HTTP {code}).", detail)
            text += " Check openfec_api_key or OPENFEC_API_KEY (or FEC_API_KEY)."
            return CampaignError(text, reason="auth_failed", status=code)
        if code == 404:
            return CampaignError(
                _with_detail("OpenFEC API resource not found (HTTP 404).", detail),
                reason="not_found", status=code,
            )
        if code == 400:
            return CampaignError(
                _with_detail("OpenFEC API rejected the request (HTTP 400).", detail),
                reason="bad_request", status=code,
            )
        return CampaignError(
            _with_detail(f"OpenFEC API returned HTTP {code}.", detail),
            reason="http", status=code,
        )

    def _parse_payload(self, source: str, payload: Any) -> Any:
        if isinstance(payload, (bytes, bytearray, str)):
            text = (
                payload.decode("utf-8", "replace")
                if isinstance(payload, (bytes, bytearray))
                else payload
            )
            if not text.strip():
                raise CampaignError(f"{source}: empty response.", reason="bad_upstream_response")
            try:
                return json.loads(text)
            except (ValueError, TypeError) as exc:
                raise CampaignError(
                    f"{source}: response was not valid JSON.", reason="bad_upstream_response"
                ) from exc
        if payload is None:
            raise CampaignError(f"{source}: empty response.", reason="bad_upstream_response")
        return payload

    def _request(
        self,
        source: str,
        endpoint: str,
        params: dict[str, str],
        *,
        key: str,
        key_source: str,
    ) -> tuple[Any, str]:
        params = dict(params)
        params["api_key"] = key
        url = f"{endpoint}?{urllib.parse.urlencode(params)}"
        public_url = _public_url(endpoint, params)
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, headers)
            except CampaignError:
                raise
            except urllib.error.HTTPError as exc:
                raise self._map_http_error(exc, key=key, key_source=key_source) from exc
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise CampaignError(
                    f"{source}: request failed ({type(exc).__name__}).", reason="network"
                ) from exc
            return self._parse_payload(source, payload), public_url
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise CampaignError(f"{source}: response too large.", reason="too_large")
                return self._parse_payload(source, body), public_url
        except CampaignError:
            raise
        except urllib.error.HTTPError as exc:
            raise self._map_http_error(exc, key=key, key_source=key_source) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise CampaignError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise CampaignError(
                f"{source}: response was not valid JSON.", reason="bad_upstream_response"
            ) from exc

    def _results(self, payload: Any, source: str) -> list[Any]:
        if not isinstance(payload, dict):
            raise CampaignError(
                f"{source}: unexpected response (expected a JSON object).",
                reason="bad_upstream_response",
            )
        results = payload.get("results")
        if isinstance(results, list):
            return results
        err = payload.get("error") or payload.get("message")
        if err is not None:
            detail = _decode_error_body(json.dumps(payload))
            raise CampaignError(
                f"{source}: {detail or 'upstream error'}.", reason="upstream_error"
            )
        raise CampaignError(
            f"{source}: unexpected response (missing results list).",
            reason="bad_upstream_response",
        )

    # -- validation -----------------------------------------------------------

    def _validate_query(self, query: Any) -> str | None:
        if query is None:
            return None
        if isinstance(query, bool):
            raise CampaignError("query must be text.", reason="invalid_query")
        text = str(query).strip()
        if not text:
            return None
        if any(ord(ch) < 32 for ch in text):
            raise CampaignError("query must not contain control characters.", reason="invalid_query")
        if len(text) > MAX_QUERY_CHARS:
            raise CampaignError(
                f"query must be at most {MAX_QUERY_CHARS} characters.", reason="invalid_query"
            )
        return text

    def _validate_state(self, value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        code = text.upper()
        if code not in STATE_CODES:
            raise CampaignError(
                "state must be a 2-letter USPS state/territory code such as NY or CA (US for president).",
                reason="invalid_state",
            )
        return code

    def _validate_office(self, value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        code = OFFICE_CODES.get(text.lower())
        if code is None:
            raise CampaignError(
                "office must be one of house, senate, president (or H, S, P).",
                reason="invalid_office",
            )
        return code

    def _validate_cycle(self, value: Any, *, default: int | None = None) -> int | None:
        if value is None or value == "":
            return default
        if isinstance(value, bool):
            raise CampaignError("cycle must be an even year.", reason="invalid_cycle")
        if isinstance(value, float) and not value.is_integer():
            raise CampaignError("cycle must be an even year.", reason="invalid_cycle")
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise CampaignError("cycle must be an even year.", reason="invalid_cycle") from exc
        if number % 2 != 0 or number < MIN_CYCLE or number > MAX_CYCLE:
            raise CampaignError(
                f"cycle must be an even year between {MIN_CYCLE} and {MAX_CYCLE} (e.g. 2024 or 2026).",
                reason="invalid_cycle",
            )
        return number

    def _validate_candidate_id(self, value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        code = text.upper()
        if not CANDIDATE_ID_RE.fullmatch(code):
            raise CampaignError(
                "candidate_id must be an FEC candidate id (H, S or P followed by 8 letters/digits, e.g. P80000722).",
                reason="invalid_candidate_id",
            )
        return code

    def _validate_committee_id(self, value: Any, *, required: bool = False) -> str | None:
        if value is None or str(value).strip() == "":
            if required:
                raise CampaignError(
                    "committee_id is required (C followed by 8 digits, e.g. C00703975).",
                    reason="invalid_committee_id",
                )
            return None
        code = str(value).strip().upper()
        if not COMMITTEE_ID_RE.fullmatch(code):
            raise CampaignError(
                "committee_id must be an FEC committee id (C followed by 8 digits, e.g. C00703975).",
                reason="invalid_committee_id",
            )
        return code

    def _clamp_limit(self, value: Any, default: int, maximum: int) -> int:
        if value is None or value == "":
            return default
        if isinstance(value, bool):
            raise CampaignError("limit must be an integer.", reason="invalid_limit")
        if isinstance(value, float) and not value.is_integer():
            raise CampaignError("limit must be an integer.", reason="invalid_limit")
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise CampaignError("limit must be an integer.", reason="invalid_limit") from exc
        return max(1, min(number, maximum))

    # -- candidates -----------------------------------------------------------

    def candidates(
        self,
        query: Any = None,
        *,
        state: Any = None,
        office: Any = None,
        cycle: Any = None,
        limit: Any = DEFAULT_CANDIDATE_LIMIT,
    ) -> dict[str, Any]:
        text = self._validate_query(query)
        st = self._validate_state(state)
        off = self._validate_office(office)
        cyc = self._validate_cycle(cycle)
        lim = self._clamp_limit(limit, DEFAULT_CANDIDATE_LIMIT, MAX_CANDIDATE_LIMIT)
        if text is None and st is None and off is None and cyc is None:
            raise CampaignError(
                "Provide at least one of query, state, office or cycle.",
                reason="invalid_arguments",
            )
        params: dict[str, str] = {"per_page": str(lim)}
        if text:
            params["q"] = text
        if st:
            params["state"] = st
        if off:
            params["office"] = off
        if cyc is not None:
            params["cycle"] = str(cyc)
        key, key_source = self._require_key()
        source = "OpenFEC candidates"
        payload, public_url = self._request(
            source, CANDIDATES_ENDPOINT, params, key=key, key_source=key_source
        )
        raw_results = self._results(payload, source)
        candidates: list[dict[str, Any]] = []
        skipped = 0
        for raw in raw_results:
            item = _normalize_candidate(raw)
            if item is None:
                skipped += 1
                continue
            candidates.append(item)
        candidates = candidates[:lim]
        if candidates:
            note = (
                "OpenFEC /v1/candidates/ results normalized; FEC filings are self-reported "
                "and can be amended. Results are a capped slice, not an exhaustive or ranked list."
            )
        else:
            note = (
                "No matching candidates returned for this query/filter. An empty result is not "
                "evidence that no such candidate filed; try a broader name, fewer filters or "
                "another cycle."
            )
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "OpenFEC API",
            "endpoint": CANDIDATES_ENDPOINT,
            "query": text,
            "state": st,
            "office": off,
            "cycle": cyc,
            "limit": lim,
            "retrieved": len(raw_results),
            "skipped": skipped,
            "count": len(candidates),
            "pagination": _pagination(payload),
            "candidates": candidates,
            "source_url": public_url,
            "api_key_source": key_source,
            "note": note,
            "caveats": list(CAVEATS),
        }

    # -- committees -----------------------------------------------------------

    def committee(
        self,
        *,
        candidate_id: Any = None,
        committee_id: Any = None,
        cycle: Any = None,
        limit: Any = DEFAULT_COMMITTEE_LIMIT,
        include_totals: bool = True,
    ) -> dict[str, Any]:
        cand = self._validate_candidate_id(candidate_id)
        comm = self._validate_committee_id(committee_id)
        if bool(cand) == bool(comm):
            raise CampaignError(
                "Provide exactly one of candidate_id or committee_id.",
                reason="invalid_arguments",
            )
        cyc = self._validate_cycle(cycle)
        lim = self._clamp_limit(limit, DEFAULT_COMMITTEE_LIMIT, MAX_COMMITTEE_LIMIT)
        key, key_source = self._require_key()
        fetched_at = iso_utc(self._clock())

        if cand:
            source = "OpenFEC candidate committees"
            endpoint = CANDIDATE_COMMITTEES_ENDPOINT.format(candidate_id=cand)
            payload, public_url = self._request(
                source, endpoint, {"per_page": str(lim)}, key=key, key_source=key_source
            )
            raw_results = self._results(payload, source)
            committees: list[dict[str, Any]] = []
            skipped = 0
            for raw in raw_results:
                item = _normalize_committee(raw)
                if item is None:
                    skipped += 1
                    continue
                committees.append(item)
            committees = committees[:lim]
            if committees:
                note = (
                    "Committees associated with this FEC candidate id across cycles. Candidates "
                    "keep one id per office; a person who ran for another office has a separate id."
                )
            else:
                note = (
                    "No committees returned for this candidate id. The candidate may have filed "
                    "no committee or the id may be historical."
                )
            return {
                "ok": True,
                "fetched_at": fetched_at,
                "source": "OpenFEC API",
                "mode": "candidate",
                "candidate_id": cand,
                "committee_id": None,
                "cycle": cyc,
                "limit": lim,
                "retrieved": len(raw_results),
                "skipped": skipped,
                "count": len(committees),
                "pagination": _pagination(payload),
                "committees": committees,
                "committee": None,
                "totals": None,
                "totals_note": None,
                "source_url": public_url,
                "totals_source_url": None,
                "api_key_source": key_source,
                "note": note,
                "caveats": list(CAVEATS),
            }

        source = "OpenFEC committee"
        endpoint = COMMITTEE_ENDPOINT.format(committee_id=comm)
        payload, public_url = self._request(source, endpoint, {}, key=key, key_source=key_source)
        raw_results = self._results(payload, source)
        detail = _normalize_committee(raw_results[0], detail=True) if raw_results else None
        if detail is None:
            raise CampaignError(f"No committee found with id {comm}.", reason="not_found")

        totals: dict[str, Any] | None = None
        totals_note: str | None = None
        totals_url: str | None = None
        if include_totals:
            totals_source = "OpenFEC committee totals"
            totals_endpoint = COMMITTEE_TOTALS_ENDPOINT.format(committee_id=comm)
            totals_params = {"cycle": str(cyc)} if cyc is not None else {}
            try:
                tpayload, totals_url = self._request(
                    totals_source, totals_endpoint, totals_params,
                    key=key, key_source=key_source,
                )
                trows = self._results(tpayload, totals_source)
            except CampaignError as exc:
                if exc.reason == "not_found":
                    totals_note = "No totals were returned for this committee (HTTP 404)."
                else:
                    raise
            else:
                row = _pick_totals(trows, cyc)
                if row is None:
                    totals_note = (
                        f"No totals row returned for cycle {cyc}."
                        if cyc is not None
                        else "No totals rows returned for this committee."
                    )
                else:
                    totals = _normalize_totals(row)
        else:
            totals_note = "Totals lookup skipped (include_totals=false)."

        note = (
            "OpenFEC committee detail"
            + (" with cycle totals." if totals is not None else ".")
            + " Committee totals are as filed for the covered period and can be amended later."
        )
        return {
            "ok": True,
            "fetched_at": fetched_at,
            "source": "OpenFEC API",
            "mode": "committee",
            "candidate_id": None,
            "committee_id": comm,
            "cycle": cyc,
            "limit": lim,
            "retrieved": len(raw_results),
            "skipped": 0,
            "count": 1,
            "pagination": _pagination(payload),
            "committees": [detail],
            "committee": detail,
            "totals": totals,
            "totals_note": totals_note,
            "source_url": public_url,
            "totals_source_url": totals_url,
            "api_key_source": key_source,
            "note": note,
            "caveats": list(CAVEATS),
        }

    # -- contributions --------------------------------------------------------

    def contributions(
        self,
        committee_id: Any,
        *,
        cycle: Any = None,
        limit: Any = DEFAULT_CONTRIBUTION_LIMIT,
    ) -> dict[str, Any]:
        comm = self._validate_committee_id(committee_id, required=True)
        assert comm is not None
        cyc = self._validate_cycle(cycle, default=DEFAULT_CONTRIBUTION_CYCLE)
        lim = self._clamp_limit(limit, DEFAULT_CONTRIBUTION_LIMIT, MAX_CONTRIBUTION_LIMIT)
        params = {
            "committee_id": comm,
            "two_year_transaction_period": str(cyc),
            "per_page": str(lim),
        }
        key, key_source = self._require_key()
        source = "OpenFEC schedule A"
        payload, public_url = self._request(
            source, SCHEDULE_A_ENDPOINT, params, key=key, key_source=key_source
        )
        raw_results = self._results(payload, source)
        row_items: list[dict[str, Any]] = []
        skipped = 0
        for raw in raw_results:
            item = _normalize_contribution(raw)
            if item is None:
                skipped += 1
                continue
            row_items.append(item)
        row_items = row_items[:lim]
        pagination = _pagination(payload)
        if row_items:
            note = (
                "OpenFEC Schedule A itemized receipts normalized. These are reported itemized "
                "receipts for the requested two-year period, in OpenFEC's default order — a "
                "capped slice, not a total or ranked list. Unitemized contributions appear only "
                "in committee totals."
            )
        else:
            note = (
                "No itemized Schedule A receipts returned for this committee and cycle. The "
                "committee may report only unitemized receipts, may not have filed for this "
                "cycle, or the id may be historical; check committee totals and the FEC site."
            )
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "OpenFEC API",
            "endpoint": SCHEDULE_A_ENDPOINT,
            "committee_id": comm,
            "cycle": cyc,
            "limit": lim,
            "retrieved": len(raw_results),
            "skipped": skipped,
            "count": len(row_items),
            "pagination": pagination,
            "contributions": row_items,
            "source_url": public_url,
            "api_key_source": key_source,
            "note": note,
            "caveats": list(CAVEATS),
        }

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        key, source = self._resolve_key()
        configured = source in ("settings", "env")
        return {
            "ok": True,
            "plugin": "campaign-desk",
            "version": VERSION,
            "checked_at": iso_utc(self._clock()),
            "source": "OpenFEC API (api.open.fec.gov)",
            "verified": True,
            "verified_at": VERIFIED_AT,
            "endpoint": f"{API_BASE}/v1/",
            "endpoints": {
                "candidates": CANDIDATES_ENDPOINT,
                "candidate": CANDIDATE_ENDPOINT,
                "candidate_committees": CANDIDATE_COMMITTEES_ENDPOINT,
                "committee": COMMITTEE_ENDPOINT,
                "committee_totals": COMMITTEE_TOTALS_ENDPOINT,
                "schedule_a": SCHEDULE_A_ENDPOINT,
                "site": SITE_BASE,
            },
            "auth": {
                "configured": configured,
                "source": source,
                "demo_fallback": source == "demo",
                "demo_key_in_use": source == "demo",
                "setting": "openfec_api_key",
                "env_names": list(ENV_NAMES),
                "env_primary": "OPENFEC_API_KEY",
                "allow_demo_key": self._allow_demo_key(),
                "signup_url": SIGNUP_URL,
            },
            "rate_limit": {
                "demo_key": (
                    "Low shared limits. A live HTTP 429 body on 2027-01-02 read: 'You have "
                    "exceeded your rate limit of 40 calls per hour for the DEMO_KEY, 1000 calls "
                    "per hour for a personal key, or 120 calls per minute for an upgraded key.'"
                ),
                "personal_key": "1,000 calls per hour per the same OpenFEC limit message; each call is limited to 100 results per page per FEC docs.",
                "observed_headers": "X-Ratelimit-Limit: 10 with Remaining counting down; 429 responses included Retry-After (24797 seconds observed).",
                "behavior": (
                    "HTTP 429 is returned as a ToolError with reason rate_limited and a message "
                    "to wait or configure a personal key; the plugin never retries or sleeps."
                ),
            },
            "limits": {
                "candidate_limit": {"default": DEFAULT_CANDIDATE_LIMIT, "max": MAX_CANDIDATE_LIMIT},
                "committee_limit": {"default": DEFAULT_COMMITTEE_LIMIT, "max": MAX_COMMITTEE_LIMIT},
                "contribution_limit": {"default": DEFAULT_CONTRIBUTION_LIMIT, "max": MAX_CONTRIBUTION_LIMIT},
                "cycle": {
                    "min": MIN_CYCLE,
                    "max": MAX_CYCLE,
                    "default_contributions": DEFAULT_CONTRIBUTION_CYCLE,
                    "note": "Even two-year cycle named for its ending even year (e.g. 2024, 2026).",
                },
                "offices": dict(OFFICE_CODES),
                "query_max_chars": MAX_QUERY_CHARS,
            },
            "verification": VERIFICATION,
            "unverified": list(UNVERIFIED),
            "timeout_seconds": self._timeout(),
            "settings": {
                "openfec_api_key": "configured" if configured else "",
                "allow_demo_key": self._allow_demo_key(),
                "request_timeout_seconds": self._timeout(),
            },
            "settings_errors": [],
            "caveats": list(CAVEATS),
            "notes": [
                "No network request is made by campaign_status; candidates, committee and contributions fetch live from api.open.fec.gov only.",
                "Read-only HTTPS GET with stdlib urllib, timeout, urlencode and a descriptive User-Agent. The API key is sent only as the api_key query parameter to api.open.fec.gov and is redacted from source_url and every error message.",
                "Keys come from the openfec_api_key setting first, then the profile environment/secrets store (OPENFEC_API_KEY, then FEC_API_KEY, then OPENSFEC_API_KEY). With no key, allow_demo_key=true falls back to DEMO_KEY; set allow_demo_key=false to require a personal key.",
                "No cache, database, telemetry, subprocesses or background polling. Candidate detail (/v1/candidate/{id}/) exists in OpenFEC and is verified but not exposed as a tool; candidate listings come from /v1/candidates/.",
                "This plugin reports campaign finance data; it does not provide voting advice, endorsements or legal/tax advice.",
            ],
        }
