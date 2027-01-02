"""Core service for the elections-desk plugin.

Read-only client for the Google Civic Information API v2
(https://www.googleapis.com/civicinfo/v2), using only the Python standard
library (urllib). An API key is read from the ``google_civic_api_key`` setting
or the ``GOOGLE_CIVIC_API_KEY`` environment variable and sent as the ``key``
query parameter.

The key is never echoed, logged, or included in errors/source URLs. Requests
are HTTPS-only to the fixed www.googleapis.com host, with a per-request timeout
and response size cap; no telemetry, subprocesses or extra dependencies.

Honest availability notes (verified 2027-01-02):
- The current v2 reference lists only electionQuery (GET /elections),
  voterInfoQuery (GET /voterinfo) and Divisions search (GET /divisions).
- Google's Civic API team announced the turndown of the Representatives API
  (representativeInfoByAddress / representativeInfoByDivision) for 2025-04-30;
  ``elections_representatives`` is kept for legacy/best-effort use and reports
  upstream failures with that caveat.
- No clean keyless Elections Canada JSON API was verified; Canada is link-only.
"""

from __future__ import annotations

import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

PLUGIN = "elections-desk"
USER_AGENT = "EvaElectionsDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
API_HOST = "www.googleapis.com"
API_BASE = "https://www.googleapis.com/civicinfo/v2"
DOCS_URL = "https://developers.google.com/civic-information"
USING_API_URL = "https://developers.google.com/civic-information/docs/using_api"
KEY_SETTING = "google_civic_api_key"
KEY_ENV = "GOOGLE_CIVIC_API_KEY"
VERIFIED_ON = "2027-01-02"
DEFAULT_TIMEOUT = 20.0
MIN_TIMEOUT = 1.0
MAX_TIMEOUT = 60.0
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_LIST_LIMIT = 50
DEFAULT_LIST_LIMIT = 20
MAX_ADDRESS_LENGTH = 500

ELECTIONS_CANADA_VIS_URL = "https://www.elections.ca/scripts/vis/FindED?L=e&PAGEID=20"
ELECTIONS_CANADA_RESULTS_URL = "https://www.elections.ca/res/rep/off/ovrGE45/home.html"
ELECTIONS_CANADA_RAW_URL = (
    "https://www.elections.ca/content.aspx?section=res&dir=rep/off/45gedata&document=index&lang=e"
)

DISCLAIMER = (
    "Google Civic data is a convenience lookup compiled from official election sources and "
    "trusted partners; it is not an official ballot, registration record or election result. "
    "Confirm registration, polling places, hours, deadlines and ballot rules with the official "
    "state or local election office before voting."
)

REPS_TURNDOWN = (
    "Google's Civic Information API team announced the Representatives API "
    "(representativeInfoByAddress and representativeInfoByDivision) would be turned down on "
    "2025-04-30; posts in the google-civicinfo-api group confirmed the turndown and that it was "
    "no longer available. This legacy tool calls the old endpoint and may fail; Google's current "
    "v2 reference does not list Representatives methods. Use an alternative representation data "
    "source."
)

CAVEATS = [
    "Google Civic Information is not official election-night results and may be incomplete, "
    "stale or unavailable for some addresses or elections. The official state or local election "
    "office always prevails.",
    "Polling locations, early vote sites, drop-off locations and contests are only populated "
    "during elections Google supports. An empty list can mean Google has no data for that "
    "address/election rather than that no contest or location exists.",
    "The service targets U.S. residential addresses. Addresses outside the U.S. may return "
    "errors or empty data; military/overseas and newly moved voters may need the local election "
    "office's lookup.",
    "Mail voting rules (mail-only precincts, absentee ballot links, drop boxes) vary by state "
    "and change late; treat mailOnly/voting links as a pointer and verify deadlines with the "
    "official election office.",
    "The Representatives API (address-to-officials lookup) was turned down by Google on "
    "2025-04-30; elections_representatives is legacy/best-effort and may be unavailable.",
    "Google API quota (commonly 25,000 queries/day; check the current Cloud console) and "
    "Google's terms of service apply. Do not use voter data for intimidation, targeting or any "
    "unlawful purpose.",
    "Elections Canada publishes federal results as HTML/CSV downloads and a Voter Information "
    "Service web lookup; no clean keyless Elections Canada JSON API was verified, so Canada is "
    "link-only here.",
    "This plugin is not affiliated with or endorsed by Google. Data source is the Google Civic "
    "Information API v2.",
]


def _verified_notes() -> list[str]:
    return [
        "2027-01-02: https://developers.google.com/civic-information returned HTTP 200 "
        "(68,953 bytes) describing the Civic Information API (free; API key required). The current "
        "v2 reference https://developers.google.com/civic-information/docs/v2.md (last updated "
        "2025-04-30) lists only Elections methods electionQuery (GET /elections) and "
        "voterInfoQuery (GET /voterinfo), plus Divisions search (GET /divisions). Representatives "
        "methods are no longer in the reference.",
        "2027-01-02: keyless GET https://www.googleapis.com/civicinfo/v2/elections returned "
        "HTTP 403 (application/json) with error.code 403, status PERMISSION_DENIED, message "
        "\"Permission denied on the service.\" and reason ACCESS_DENIED metadata service "
        "civicinfo.googleapis.com. Keyless GET /voterinfo?address=1600 Pennsylvania Ave NW, "
        "Washington, DC 20500&electionId=2000 and keyless GET /representatives?address=... "
        "returned the same HTTP 403 body.",
        "2027-01-02: GET /elections?key=INVALID_TEST_KEY, /voterinfo?...&key=INVALID_TEST_KEY "
        "and /representatives?...&key=INVALID_TEST_KEY returned HTTP 400 (application/json) with "
        "status INVALID_ARGUMENT, message \"API key not valid. Please pass a valid API key.\" and "
        "reason API_KEY_INVALID. No valid Civic API key is configured on this host, so successful "
        "keyed responses were NOT live-verified; response shapes come from Google's official docs "
        "and legacy reference examples.",
        "2027-01-02: Google's Civic Information API team announced in April 2024 (reminded March "
        "2025) that representativeInfoByAddress and representativeInfoByDivision would be turned "
        "down on 2025-04-30; a google-civicinfo-api post on 2025-05-01 said \"The Representatives "
        "API has been turned down\", and an April 2026 reply repeated that it was turned down in "
        "April 2025.",
        "2027-01-02: Elections Canada: no clean keyless JSON API was verified. GET "
        "https://www.elections.ca/scripts/vis/FindED?L=e&PAGEID=20 returned HTTP 503 Service "
        "Unavailable (retry-after: 3600) with an HTML maintenance page. The 45th general election "
        "official results home (/res/rep/off/ovrGE45/home.html) returned HTTP 200 and raw data "
        "CSV files (e.g. /res/rep/off/ovrGE45/62/data_donnees/table_tableau11.csv) returned "
        "HTTP 200 (48,201 bytes, text/csv octet-stream). open.canada.ca CKAN API requests were "
        "rejected by the portal WAF (HTTP 200 HTML \"Request Rejected\"), so Elections Canada is "
        "link-only.",
    ]


class ElectionsError(RuntimeError):
    """An expected failure surfaced to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# ── generic helpers ───────────────────────────────────────────────────────────


def _clip(value: Any, limit: int = 300) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _redact(text: str, key: str) -> str:
    if key and key in text:
        return text.replace(key, "***")
    return text


def _text(value: Any, limit: int = 400) -> str | None:
    if value is None:
        return None
    if isinstance(value, (dict, list, tuple, set)):
        return None
    text = _clip(value, limit)
    return text or None


def _string_list(value: Any, limit: int = 400) -> list[str]:
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, list):
        items = value
    else:
        return []
    out: list[str] = []
    for item in items:
        text = _text(item, limit)
        if text:
            out.append(text)
    return out


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return int(value)
        return None
    text = str(value).strip()
    if re.fullmatch(r"-?[0-9]+", text):
        return int(text)
    return None


def _int_list(value: Any) -> list[int]:
    if not isinstance(value, list):
        return []
    out: list[int] = []
    for item in value:
        number = _int_or_none(item)
        if number is not None:
            out.append(number)
    return out


def _float_or_none(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _bool_or_none(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "y"):
        return True
    if text in ("0", "false", "no", "n"):
        return False
    return None


def _raw_id(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return str(int(value))
        return None
    text = str(value).strip()
    return _clip(text, 64) if text else None


def _google_error(raw: bytes) -> tuple[str, str]:
    """Return (message, marker) from a Google API error body."""
    if not raw:
        return "", ""
    text = raw[:8192].decode("utf-8", "replace").strip()
    if not text:
        return "", ""
    try:
        data = json.loads(text)
    except Exception:
        return _clip(text, 200), ""
    if not isinstance(data, Mapping):
        return _clip(text, 200), ""
    err = data.get("error")
    if isinstance(err, Mapping):
        message = err.get("message") if isinstance(err.get("message"), str) else ""
        markers: list[str] = []
        if isinstance(err.get("status"), str):
            markers.append(err["status"])
        for container in (err.get("errors"), err.get("details")):
            if isinstance(container, list):
                for item in container:
                    if isinstance(item, Mapping) and isinstance(item.get("reason"), str):
                        markers.append(item["reason"])
        return _clip(message, 300), " ".join(markers)
    if isinstance(err, str):
        return _clip(err, 300), ""
    return _clip(text, 200), ""


def _http_error(status: int, raw: bytes, key: str = "") -> ElectionsError:
    detail, marker = _google_error(raw)
    detail = _redact(detail, key)
    marker = _redact(marker, key)
    bits = " ".join(bit for bit in (detail, marker) if bit)
    suffix = f": {bits}" if bits else ""
    if status == 400 and ("API_KEY_INVALID" in marker.upper() or "api key not valid" in detail.lower()):
        return ElectionsError(
            "Google Civic API rejected the API key (HTTP 400" + suffix + "). Check "
            f"`{KEY_SETTING}` / {KEY_ENV}; the key must be valid for a Google Cloud project with "
            "the Civic Information API enabled.",
            reason="invalid_key", status=status,
        )
    if status == 400:
        return ElectionsError(
            "Google Civic API rejected the request (HTTP 400" + suffix + ").",
            reason="invalid_request", status=status,
        )
    if status == 401:
        return ElectionsError(
            "Google Civic API rejected the API key (HTTP 401" + suffix + ").",
            reason="unauthorized", status=status,
        )
    if status == 403:
        return ElectionsError(
            "Google Civic API denied the request (HTTP 403" + suffix + "). Check that "
            f"`{KEY_SETTING}` / {KEY_ENV} is valid and that the Civic Information API is enabled "
            "for its Google Cloud project. Google also returns this generic 403 for keyless calls.",
            reason="permission_denied", status=status,
        )
    if status == 404:
        return ElectionsError(
            "Google Civic API endpoint not found (HTTP 404" + suffix + ").",
            reason="not_found", status=status,
        )
    if status == 429:
        return ElectionsError(
            "Google Civic API rate limit or quota exceeded (HTTP 429" + suffix + "). Retry later.",
            reason="rate_limited", status=status,
        )
    return ElectionsError(
        f"Google Civic API request failed (HTTP {status}{suffix}).",
        reason="http_error", status=status,
    )


def _allowed_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(str(url or ""))
        port = parsed.port
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return (
        parsed.scheme == "https"
        and host == API_HOST
        and not parsed.username
        and not parsed.password
        and port in (None, 443)
        and not parsed.fragment
        and parsed.path.startswith("/civicinfo/v2/")
    )


def urllib_fetch(
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[int, dict[str, str], bytes]:
    """Fetch one fixed HTTPS Google Civic URL and return (status, headers, body)."""
    if not _allowed_url(url):
        raise ElectionsError(
            "Refusing a request that is not HTTPS to www.googleapis.com/civicinfo/v2/.",
            reason="invalid_url",
        )
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
    request = urllib.request.Request(url, headers=request_headers, method="GET")
    response = None
    try:
        response = urllib.request.urlopen(request, timeout=float(timeout))
        status = int(getattr(response, "status", 200) or 200)
        final_url = response.geturl() if hasattr(response, "geturl") else url
        raw = response.read(MAX_BODY_BYTES + 1)
        resp_headers = {
            str(k).lower(): str(v) for k, v in dict(getattr(response, "headers", {}) or {}).items()
        }
    except urllib.error.HTTPError as exc:
        try:
            error_raw = exc.read(8192)
        except Exception:  # noqa: BLE001 - best-effort error detail
            error_raw = b""
        raise _http_error(int(exc.code), error_raw) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise ElectionsError(
            f"Google Civic API request failed (network error): {_clip(detail, 200)}",
            reason="network_error",
        ) from None
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 - closing is best-effort
                pass
    if final_url and not _allowed_url(final_url):
        raise ElectionsError("Google Civic API redirected off the allowed host.", reason="invalid_url")
    if len(raw) > MAX_BODY_BYTES:
        raise ElectionsError("Google Civic response exceeded the size cap.", reason="response_too_large")
    return status, resp_headers, raw


def _parse_json(raw: bytes) -> Any:
    if not raw or not raw.strip():
        raise ElectionsError("Google Civic API returned an empty response.", reason="invalid_response")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ElectionsError("Google Civic API returned invalid JSON.", reason="invalid_response") from None


# ── validation ────────────────────────────────────────────────────────────────


def _validate_limit(raw: Any) -> int:
    if raw is None:
        return DEFAULT_LIST_LIMIT
    if isinstance(raw, bool):
        raise ElectionsError(
            f"limit must be an integer between 1 and {MAX_LIST_LIMIT}.", reason="invalid_limit"
        )
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ElectionsError(
            f"limit must be an integer between 1 and {MAX_LIST_LIMIT}.", reason="invalid_limit"
        ) from None
    if value < 1 or value > MAX_LIST_LIMIT:
        raise ElectionsError(
            f"limit must be between 1 and {MAX_LIST_LIMIT} (got {value}).", reason="invalid_limit"
        )
    return value


def _validate_address(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ElectionsError("address is required (a U.S. residential address).", reason="missing_address")
    text = " ".join(raw.split())
    if not text:
        raise ElectionsError("address is required (a U.S. residential address).", reason="missing_address")
    if len(text) > MAX_ADDRESS_LENGTH:
        raise ElectionsError(
            f"address is too long (max {MAX_ADDRESS_LENGTH} characters).", reason="invalid_address"
        )
    return text


def _validate_election_id(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ElectionsError(
            "election_id must be a numeric Google election id such as 2000.",
            reason="invalid_election_id",
        )
    text = str(raw).strip()
    if not text:
        return None
    if not re.fullmatch(r"[0-9]{1,20}", text):
        raise ElectionsError(
            f"Invalid election_id {_clip(raw, 40)!r}; use a numeric id from elections_list.",
            reason="invalid_election_id",
        )
    return text


# ── normalization ─────────────────────────────────────────────────────────────


def _format_address(parts: Mapping[str, str | None]) -> str:
    lines = [parts[key] for key in ("line1", "line2", "line3") if parts.get(key)]
    city = parts.get("city")
    state = parts.get("state")
    zipcode = parts.get("zip")
    tail = " ".join(bit for bit in (state, zipcode) if bit)
    city_part = ", ".join(bit for bit in (city, tail) if bit)
    if city_part:
        lines.append(city_part)
    if not lines and parts.get("location_name"):
        return str(parts["location_name"])
    return ", ".join(lines)


def _normalize_address(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    parts = {
        "location_name": _text(raw.get("locationName"), 200),
        "line1": _text(raw.get("line1"), 200),
        "line2": _text(raw.get("line2"), 200),
        "line3": _text(raw.get("line3"), 200),
        "city": _text(raw.get("city"), 120),
        "state": _text(raw.get("state"), 40),
        "zip": _text(raw.get("zip"), 20),
    }
    formatted = _format_address(parts)
    return {"formatted": formatted or None, **parts}


def _normalize_sources(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        name = _text(item.get("name"), 200)
        official = _bool_or_none(item.get("official"))
        if name is not None or official is not None:
            out.append({"name": name, "official": official})
    return out


def _normalize_election(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    eid = _raw_id(raw.get("id"))
    name = _text(raw.get("name"), 200)
    day = _text(raw.get("electionDay"), 40)
    ocd = _text(raw.get("ocdDivisionId"), 200)
    if eid is None and name is None and day is None and ocd is None:
        return None
    return {"id": eid, "name": name, "election_day": day, "ocd_division_id": ocd}


def _normalize_channels(raw: Any) -> list[dict[str, str | None]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str | None]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        channel = {"type": _text(item.get("type"), 60), "id": _text(item.get("id"), 300)}
        if channel["type"] or channel["id"]:
            out.append(channel)
    return out


def _normalize_location(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    address = _normalize_address(raw.get("address"))
    name = _text(raw.get("name"), 200)
    if not name and address:
        name = address.get("location_name")
    return {
        "name": name,
        "address": address,
        "polling_hours": _text(raw.get("pollingHours"), 200),
        "notes": _text(raw.get("notes"), 500),
        "voter_services": _text(raw.get("voterServices"), 300),
        "start_date": _text(raw.get("startDate"), 80),
        "end_date": _text(raw.get("endDate"), 80),
        "latitude": _float_or_none(raw.get("latitude")),
        "longitude": _float_or_none(raw.get("longitude")),
        "sources": _normalize_sources(raw.get("sources")),
    }


def _normalize_contest(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    district = None
    raw_district = raw.get("district")
    if isinstance(raw_district, Mapping):
        district = {
            "name": _text(raw_district.get("name"), 200),
            "scope": _text(raw_district.get("scope"), 60),
            "id": _text(raw_district.get("id"), 120),
        }
    candidates: list[dict[str, Any]] = []
    raw_candidates = raw.get("candidates")
    if isinstance(raw_candidates, list):
        for item in raw_candidates:
            if not isinstance(item, Mapping):
                continue
            candidates.append({
                "name": _text(item.get("name"), 200),
                "party": _text(item.get("party"), 120),
                "candidate_url": _text(item.get("candidateUrl"), 500),
                "phone": _text(item.get("phone"), 80),
                "photo_url": _text(item.get("photoUrl"), 500),
                "email": _text(item.get("email"), 254),
                "order_on_ballot": _int_or_none(item.get("orderOnBallot")),
                "channels": _normalize_channels(item.get("channels")),
            })
    referendum: dict[str, Any] | None = None
    ref_fields = {
        "title": _text(raw.get("referendumTitle"), 500),
        "subtitle": _text(raw.get("referendumSubtitle"), 500),
        "url": _text(raw.get("referendumUrl"), 500),
        "brief": _text(raw.get("referendumBrief"), 2000),
        "text": _text(raw.get("referendumText"), 4000),
        "pro_statement": _text(raw.get("referendumProStatement"), 2000),
        "con_statement": _text(raw.get("referendumConStatement"), 2000),
        "passage_threshold": _text(raw.get("referendumPassageThreshold"), 200),
        "effect_of_abstain": _text(raw.get("referendumEffectOfAbstain"), 200),
        "ballot_responses": _string_list(raw.get("referendumBallotResponses"), 200),
    }
    if any(value not in (None, []) for value in ref_fields.values()):
        referendum = ref_fields
    return {
        "type": _text(raw.get("type"), 60),
        "primary_party": _text(raw.get("primaryParty"), 120),
        "electorate_specifications": _text(raw.get("electorateSpecifications"), 300),
        "special": _bool_or_none(raw.get("special")),
        "ballot_title": _text(raw.get("ballotTitle"), 300),
        "office": _text(raw.get("office"), 200),
        "levels": _string_list(raw.get("level"), 80),
        "roles": _string_list(raw.get("roles"), 80),
        "district": district,
        "number_elected": _int_or_none(raw.get("numberElected")),
        "number_voting_for": _int_or_none(raw.get("numberVotingFor")),
        "ballot_placement": _int_or_none(raw.get("ballotPlacement")),
        "candidates": candidates,
        "referendum": referendum,
    }


def _normalize_election_officials(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        out.append({
            "name": _text(item.get("name"), 200),
            "title": _text(item.get("title"), 200),
            "office_phone_number": _text(item.get("officePhoneNumber"), 80),
            "fax_number": _text(item.get("faxNumber"), 80),
            "email_address": _text(item.get("emailAddress"), 200),
        })
    return out


def _normalize_admin_body(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    raw_services = raw.get("voter_services")
    if raw_services is None:
        raw_services = raw.get("voterServices")
    return {
        "name": _text(raw.get("name"), 200),
        "election_info_url": _text(raw.get("electionInfoUrl"), 500),
        "election_registration_url": _text(raw.get("electionRegistrationUrl"), 500),
        "election_registration_confirmation_url": _text(
            raw.get("electionRegistrationConfirmationUrl"), 500
        ),
        "election_notice_text": _text(raw.get("electionNoticeText"), 1000),
        "election_notice_url": _text(raw.get("electionNoticeUrl"), 500),
        "absentee_voting_info_url": _text(raw.get("absenteeVotingInfoUrl"), 500),
        "voting_location_finder_url": _text(raw.get("votingLocationFinderUrl"), 500),
        "ballot_info_url": _text(raw.get("ballotInfoUrl"), 500),
        "election_rules_url": _text(raw.get("electionRulesUrl"), 500),
        "voter_services": _string_list(raw_services, 300),
        "hours_of_operation": _text(raw.get("hoursOfOperation"), 300),
        "correspondence_address": _normalize_address(raw.get("correspondenceAddress")),
        "physical_address": _normalize_address(raw.get("physicalAddress")),
        "election_officials": _normalize_election_officials(raw.get("electionOfficials")),
    }


def _normalize_jurisdiction(raw: Any, depth: int = 0) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    local_raw = raw.get("local_jurisdiction")
    if local_raw is None:
        local_raw = raw.get("localJurisdiction")
    local = None
    if depth == 0 and isinstance(local_raw, Mapping):
        local = _normalize_jurisdiction(local_raw, depth + 1)
    return {
        "name": _text(raw.get("name"), 200),
        "administration_body": _normalize_admin_body(raw.get("electionAdministrationBody")),
        "local_jurisdiction": local,
        "sources": _normalize_sources(raw.get("sources")),
    }


def _normalize_official(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    addresses: list[dict[str, Any]] = []
    raw_address = raw.get("address")
    if isinstance(raw_address, list):
        for item in raw_address:
            address = _normalize_address(item)
            if address:
                addresses.append(address)
    elif isinstance(raw_address, Mapping):
        address = _normalize_address(raw_address)
        if address:
            addresses.append(address)
    return {
        "name": _text(raw.get("name"), 200),
        "party": _text(raw.get("party"), 120),
        "phones": _string_list(raw.get("phones"), 80),
        "urls": _string_list(raw.get("urls"), 500),
        "emails": _string_list(raw.get("emails"), 254),
        "photo_url": _text(raw.get("photoUrl"), 500),
        "addresses": addresses,
        "channels": _normalize_channels(raw.get("channels")),
    }


# ── store ─────────────────────────────────────────────────────────────────────


class ElectionsStore:
    """One Google Civic API session bound to the resolved profile settings."""

    def __init__(
        self,
        services: Any,
        *,
        fetcher: Callable[..., tuple[int, dict[str, str], bytes]] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._services = services
        self._environ = os.environ if environ is None else environ
        self._fetch = fetcher or urllib_fetch
        self._timeout = self._read_timeout()
        self._key, self._key_source = self._resolve_key()

    # ── settings and credentials ──────────────────────────────────────────────

    def _setting(self, key: str, default: Any = None) -> Any:
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return default
        try:
            value = settings.get(key)
        except Exception:  # noqa: BLE001 - optional settings reader
            return default
        return default if value is None else value

    def _read_timeout(self) -> float:
        raw = self._setting("timeout_seconds", DEFAULT_TIMEOUT)
        if isinstance(raw, bool):
            return DEFAULT_TIMEOUT
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return DEFAULT_TIMEOUT
        if not math.isfinite(value):
            return DEFAULT_TIMEOUT
        return max(MIN_TIMEOUT, min(value, MAX_TIMEOUT))

    def _resolve_key(self) -> tuple[str, str | None]:
        configured = self._setting(KEY_SETTING, "")
        if isinstance(configured, str) and configured.strip():
            return configured.strip(), "setting"
        env_value = self._environ.get(KEY_ENV, "")
        if isinstance(env_value, str) and env_value.strip():
            return env_value.strip(), "env"
        secrets = getattr(self._services, "secrets", None)
        if secrets is not None:
            try:
                secret_value = secrets.get(KEY_ENV)
            except Exception:  # noqa: BLE001 - undeclared secret or unavailable reader
                secret_value = ""
            if isinstance(secret_value, str) and secret_value.strip():
                return secret_value.strip(), "secret"
        return "", None

    def _require_key(self) -> str:
        if not self._key:
            raise ElectionsError(
                "No Google Civic Information API key is configured. Set the "
                f"`{KEY_SETTING}` plugin setting or {KEY_ENV} environment variable (enable the "
                "Civic Information API and create an API key in Google Cloud Console; see "
                f"{USING_API_URL}).",
                reason="missing_key",
            )
        return self._key

    # ── HTTP ──────────────────────────────────────────────────────────────────

    def _request(self, endpoint: str, params: Mapping[str, Any] | None = None) -> tuple[Any, str]:
        key = self._require_key()
        query = {name: value for name, value in (params or {}).items() if value is not None}
        safe_url = f"{API_BASE}/{endpoint}"
        if query:
            safe_url = f"{safe_url}?{urllib.parse.urlencode(query)}"
        query["key"] = key
        url = f"{API_BASE}/{endpoint}?{urllib.parse.urlencode(query)}"
        if not _allowed_url(url):
            raise ElectionsError("Refusing a request outside the Google Civic API.", reason="invalid_url")
        try:
            status, _headers, raw = self._fetch(
                url, headers={"Accept": "application/json"}, timeout=self._timeout
            )
        except ElectionsError as exc:
            message = _redact(str(exc), key)
            if message != str(exc):
                raise ElectionsError(message, reason=exc.reason, status=exc.status) from None
            raise
        if int(status) >= 400:
            raise _http_error(int(status), raw, key)
        return _parse_json(raw), safe_url

    # ── operations ────────────────────────────────────────────────────────────

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": PLUGIN,
            "source": "Google Civic Information API v2",
            "api_base": API_BASE,
            "endpoints": {
                "elections": f"{API_BASE}/elections?key=<{KEY_SETTING}>",
                "voterinfo": (
                    f"{API_BASE}/voterinfo?address=<address>&electionId=<id>&key=<{KEY_SETTING}>"
                ),
                "representatives": (
                    f"{API_BASE}/representatives?address=<address>&key=<{KEY_SETTING}>"
                ),
            },
            "docs_url": DOCS_URL,
            "using_api_url": USING_API_URL,
            "key_configured": bool(self._key),
            "key_source": self._key_source,
            "key_param": "key",
            "verified_on": VERIFIED_ON,
            "verified_notes": _verified_notes(),
            "availability": {
                "elections": (
                    "electionQuery (GET /elections) is in the current v2 reference (last updated "
                    "2025-04-30); keyed success unverified without a key."
                ),
                "voter_info": (
                    "voterInfoQuery (GET /voterinfo) is in the current v2 reference (last updated "
                    "2024-06-26); keyed success unverified without a key."
                ),
                "representatives": (
                    "TURNED DOWN: Google announced and confirmed turning down the Representatives "
                    "API (representativeInfoByAddress / representativeInfoByDivision) on "
                    "2025-04-30; elections_representatives is legacy/best-effort."
                ),
                "current_reference": (
                    "https://developers.google.com/civic-information/docs/v2.md lists Elections "
                    "(electionQuery, voterInfoQuery) and Divisions (search) only."
                ),
            },
            "limits": {
                "timeout_seconds": self._timeout,
                "max_body_bytes": MAX_BODY_BYTES,
                "max_list_limit": MAX_LIST_LIMIT,
                "default_list_limit": DEFAULT_LIST_LIMIT,
                "max_address_length": MAX_ADDRESS_LENGTH,
            },
            "canada": {
                "status": "link_only",
                "provider": "Elections Canada",
                "clean_keyless_api": False,
                "voter_information_service_url": ELECTIONS_CANADA_VIS_URL,
                "official_results_url": ELECTIONS_CANADA_RESULTS_URL,
                "raw_data_index_url": ELECTIONS_CANADA_RAW_URL,
                "notes": [
                    "No clean keyless Elections Canada JSON API was verified on 2027-01-02.",
                    "The Voter Information Service FindED endpoint returned HTTP 503 "
                    "(retry-after: 3600) maintenance page from this host.",
                    "Official voting results are published as HTML and CSV downloads, and "
                    "open.canada.ca CKAN requests were WAF-rejected from this host.",
                ],
            },
            "caveats": list(CAVEATS),
            "notes": [
                "Read-only HTTPS GETs to www.googleapis.com using Python stdlib urllib with a "
                f"descriptive User-Agent ({USER_AGENT}), per-request timeout and 8 MiB response cap.",
                "The API key is sent only as the `key` query parameter to www.googleapis.com and "
                "is redacted from errors; it is omitted from status, source_url and results.",
                "Addresses are passed as query parameters (never inserted into URLs by callers); "
                "only the fixed civicinfo/v2 endpoints are contacted.",
            ],
        }

    def list_elections(self, limit: Any = None) -> dict[str, Any]:
        max_rows = _validate_limit(limit)
        payload, safe_url = self._request("elections")
        if not isinstance(payload, Mapping):
            raise ElectionsError("Google Civic API returned an unexpected elections payload.", reason="invalid_response")
        rows = payload.get("elections") if isinstance(payload.get("elections"), list) else None
        if rows is None:
            if "elections" in payload:
                raise ElectionsError(
                    "Google Civic API returned an unexpected elections payload (elections was not a list).",
                    reason="invalid_response",
                )
            raise ElectionsError(
                "Google Civic API returned an unexpected elections payload (missing elections).",
                reason="invalid_response",
            )
        elections: list[dict[str, Any]] = []
        skipped = 0
        for item in rows:
            election = _normalize_election(item)
            if election is None:
                skipped += 1
                continue
            elections.append(election)
        total = len(elections)
        selected = elections[:max_rows]
        notes: list[str] = []
        if skipped:
            notes.append(f"Skipped {skipped} malformed election entr{'y' if skipped == 1 else 'ies'}.")
        if not selected:
            notes.append(
                "Google returned no available elections. The API may have none scheduled or "
                "supported at this time."
            )
        return {
            "ok": True,
            "service": "elections_list",
            "limit": max_rows,
            "count": len(selected),
            "total": total,
            "truncated": total > len(selected),
            "elections": selected,
            "source": "Google Civic Information API v2 (elections)",
            "source_url": safe_url,
            "notes": notes,
            "disclaimer": DISCLAIMER,
        }

    def voter_info(self, address: Any, election_id: Any = None) -> dict[str, Any]:
        address_text = _validate_address(address)
        election = _validate_election_id(election_id)
        params: dict[str, Any] = {"address": address_text}
        if election is not None:
            params["electionId"] = election
        payload, safe_url = self._request("voterinfo", params)
        if not isinstance(payload, Mapping):
            raise ElectionsError("Google Civic API returned an unexpected voterinfo payload.", reason="invalid_response")
        known = (
            "kind", "election", "otherElections", "normalizedInput", "pollingLocations",
            "earlyVoteSites", "dropOffLocations", "contests", "state", "mailOnly", "precinctId",
        )
        if not any(name in payload for name in known):
            raise ElectionsError(
                "Google Civic API returned an unexpected voterinfo payload (no recognised fields).",
                reason="invalid_response",
            )
        notes: list[str] = []

        def list_field(name: str) -> list[Any]:
            value = payload.get(name)
            if value is None:
                return []
            if not isinstance(value, list):
                notes.append(f"Ignored non-list {name} field in Google response.")
                return []
            return value

        locations = {}
        for name in ("pollingLocations", "earlyVoteSites", "dropOffLocations"):
            normalized = []
            for item in list_field(name):
                location = _normalize_location(item)
                if location is not None:
                    normalized.append(location)
            locations[name] = normalized

        contests = []
        for item in list_field("contests"):
            contest = _normalize_contest(item)
            if contest is not None:
                contests.append(contest)

        jurisdictions = []
        for item in list_field("state"):
            jurisdiction = _normalize_jurisdiction(item)
            if jurisdiction is not None:
                jurisdictions.append(jurisdiction)

        other_elections = []
        for item in list_field("otherElections"):
            other = _normalize_election(item)
            if other is not None:
                other_elections.append(other)

        voting_links = {
            "absentee_voting_info_urls": _collect_admin_links(jurisdictions, "absentee_voting_info_url"),
            "ballot_info_urls": _collect_admin_links(jurisdictions, "ballot_info_url"),
            "voting_location_finder_urls": _collect_admin_links(jurisdictions, "voting_location_finder_url"),
            "election_info_urls": _collect_admin_links(jurisdictions, "election_info_url"),
        }
        result: dict[str, Any] = {
            "ok": True,
            "service": "voter_info",
            "address": address_text,
            "election_id": election,
            "election": _normalize_election(payload.get("election")),
            "other_elections": other_elections,
            "normalized_address": _normalize_address(payload.get("normalizedInput")),
            "mail_only": _bool_or_none(payload.get("mailOnly")),
            "polling_locations": locations["pollingLocations"],
            "early_vote_sites": locations["earlyVoteSites"],
            "drop_off_locations": locations["dropOffLocations"],
            "contests": contests,
            "election_officials": jurisdictions,
            "voting_links": voting_links,
            "counts": {
                "other_elections": len(other_elections),
                "polling_locations": len(locations["pollingLocations"]),
                "early_vote_sites": len(locations["earlyVoteSites"]),
                "drop_off_locations": len(locations["dropOffLocations"]),
                "contests": len(contests),
                "election_officials": len(jurisdictions),
            },
            "source": "Google Civic Information API v2 (voterinfo)",
            "source_url": safe_url,
            "notes": notes,
            "disclaimer": DISCLAIMER,
        }
        return result

    def representatives(self, address: Any) -> dict[str, Any]:
        address_text = _validate_address(address)
        try:
            payload, safe_url = self._request("representatives", {"address": address_text})
        except ElectionsError as exc:
            if exc.reason in (
                "not_found", "permission_denied", "invalid_request", "http_error", "unauthorized"
            ):
                raise ElectionsError(
                    f"{exc} Note: {REPS_TURNDOWN}", reason=exc.reason, status=exc.status
                ) from None
            raise
        if not isinstance(payload, Mapping):
            raise ElectionsError("Google Civic API returned an unexpected representatives payload.", reason="invalid_response")
        known = ("kind", "normalizedInput", "divisions", "offices", "officials")
        if not any(name in payload for name in known):
            raise ElectionsError(
                "Google Civic API returned an unexpected representatives payload (no recognised fields).",
                reason="invalid_response",
            )
        notes: list[str] = [f"Legacy endpoint: {REPS_TURNDOWN}"]

        raw_officials = payload.get("officials")
        if raw_officials is None:
            raw_officials = []
        if not isinstance(raw_officials, list):
            raise ElectionsError(
                "Google Civic API representatives payload had a non-list officials field.",
                reason="invalid_response",
            )
        raw_offices = payload.get("offices")
        if raw_offices is None:
            raw_offices = []
        if not isinstance(raw_offices, list):
            raise ElectionsError(
                "Google Civic API representatives payload had a non-list offices field.",
                reason="invalid_response",
            )

        official_by_index: dict[int, dict[str, Any]] = {}
        skipped = 0
        for index, item in enumerate(raw_officials):
            official = _normalize_official(item)
            if official is None:
                skipped += 1
                continue
            official_by_index[index] = official
        linked: dict[int, list[dict[str, Any]]] = {}
        offices: list[dict[str, Any]] = []
        for item in raw_offices:
            if not isinstance(item, Mapping):
                continue
            indices = [idx for idx in _int_list(item.get("officialIndices")) if idx in official_by_index]
            office = {
                "name": _text(item.get("name"), 200),
                "division_id": _text(item.get("divisionId"), 200),
                "levels": _string_list(item.get("levels"), 80),
                "roles": _string_list(item.get("roles"), 80),
            }
            offices.append({
                **office,
                "official_indices": indices,
                "official_names": [
                    official_by_index[idx].get("name")
                    for idx in indices
                    if official_by_index[idx].get("name")
                ],
                "sources": _normalize_sources(item.get("sources")),
            })
            for idx in indices:
                linked.setdefault(idx, []).append(dict(office))

        officials: list[dict[str, Any]] = []
        for index in sorted(official_by_index):
            official = official_by_index[index]
            official["offices"] = linked.get(index, [])
            officials.append(official)

        divisions: dict[str, dict[str, Any]] = {}
        raw_divisions = payload.get("divisions")
        if isinstance(raw_divisions, Mapping):
            for key, item in raw_divisions.items():
                if not isinstance(item, Mapping):
                    continue
                divisions[str(key)] = {
                    "name": _text(item.get("name"), 200),
                    "also_known_as": _string_list(item.get("alsoKnownAs"), 200),
                    "office_indices": _int_list(item.get("officeIndices")),
                }
        elif raw_divisions is not None:
            notes.append("Ignored non-object divisions field in Google response.")

        if skipped:
            notes.append(f"Skipped {skipped} malformed official entr{'y' if skipped == 1 else 'ies'}.")
        return {
            "ok": True,
            "service": "representatives",
            "address": address_text,
            "normalized_address": _normalize_address(payload.get("normalizedInput")),
            "count": len(officials),
            "officials": officials,
            "offices": offices,
            "divisions": divisions,
            "counts": {
                "officials": len(officials),
                "offices": len(offices),
                "divisions": len(divisions),
            },
            "source": "Google Civic Information API v2 (representatives, legacy)",
            "source_url": safe_url,
            "notes": notes,
            "disclaimer": DISCLAIMER,
        }


def _collect_admin_links(jurisdictions: list[dict[str, Any]], field: str) -> list[str]:
    links: list[str] = []
    seen: set[str] = set()
    for jurisdiction in jurisdictions:
        bodies = []
        if jurisdiction.get("administration_body"):
            bodies.append(jurisdiction["administration_body"])
        local = jurisdiction.get("local_jurisdiction") or {}
        if local.get("administration_body"):
            bodies.append(local["administration_body"])
        for body in bodies:
            value = body.get(field)
            if isinstance(value, str) and value and value not in seen:
                seen.add(value)
                links.append(value)
    return links
