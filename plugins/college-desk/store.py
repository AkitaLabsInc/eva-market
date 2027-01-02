"""US college data via the College Scorecard API (college-desk plugin).

Endpoints live-verified on 2027-01-02 with ``api_key=DEMO_KEY``:

- ``GET https://api.data.gov/ed/collegescorecard/v1/schools?school.name=Harvard&
  per_page=2&fields=...`` returned ``{"metadata": {"page": 0, "total": 1, "per_page": 2},
  "results": [{flat dotted keys such as "school.name", "school.city", "school.state",
  "school.zip", "school.ownership", "latest.student.size",
  "latest.cost.tuition.in_state", "latest.cost.tuition.out_of_state",
  "latest.admissions.admission_rate.overall", "latest.earnings.10_yrs_after_entry.median",
  "latest.completion.completion_rate_4yr_150nt", "id"}]}``.
- ``GET /v1/schools?school.state=RI&per_page=2&fields=...`` -> HTTP 200 with metadata
  total 23; ``school.ownership=1`` filter -> HTTP 200; unknown name -> HTTP 200 with
  ``metadata.total = 0`` and ``results = []``.
- ``GET /v1/schools?id=166027&fields=...`` -> HTTP 200 single result (all detail fields
  below). NOTE: the path-style endpoint ``GET /v1/schools/166027?api_key=DEMO_KEY``
  returned HTTP 404 (HTML "An Error Occurred: Not Found") on 2027-01-02, as did
  ``/v1/schools/999999999``; an unknown id via the ``?id=`` filter also returned HTTP 404.
  The plugin therefore uses the verified ``?id=`` filter for ``college_detail``.

Scorecard field names follow ``metric.measure`` paths under the ``latest`` object, the
most recent available data for each metric (metrics may come from different years, per
College Scorecard docs). api.data.gov rate limits per its docs: DEMO_KEY = 30 requests per
IP per hour and 50 per day; personal keys default to 1,000 requests per hour. HTTP 429 is
surfaced as a ``rate_limited`` college error.

Queries are read-only HTTPS GETs with stdlib ``urllib``, timeouts, ``urlencode`` and a
descriptive User-Agent against ``https://api.data.gov`` only. Tool arguments never carry
URLs. Keys come from plugin settings or the profile environment/secrets store and are
redacted from every response and error message. No cache, database, telemetry or
subprocesses.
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
SCORECARD_BASE = "https://api.data.gov/ed/collegescorecard/v1/schools"
API_HOST = "api.data.gov"
USER_AGENT = "EvaCollegeDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_ERROR_CHARS = 240
DEMO_KEY = "DEMO_KEY"
ENV_NAMES = ("SCORECARD_API_KEY", "COLLEGE_SCORECARD_API_KEY")
SIGNUP_URL = "https://api.data.gov/signup/"
SITE_URL = "https://collegescorecard.ed.gov/"
DEFAULT_TIMEOUT = 20
MIN_TIMEOUT = 1
MAX_TIMEOUT = 120
DEFAULT_LIMIT = 10
MAX_LIMIT = 20
DEFAULT_PAGE = 0
MAX_PAGE = 100
MIN_SCHOOL_ID = 1
MAX_SCHOOL_ID = 99_999_999
MAX_QUERY_CHARS = 200

OWNERSHIP_CODES = {"public": 1, "private_nonprofit": 2, "private_forprofit": 3}
OWNERSHIP_LABELS = {1: "public", 2: "private_nonprofit", 3: "private_forprofit"}

STATE_CODES = frozenset({
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL",
    "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT",
    "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI",
    "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC", "AS",
    "GU", "MP", "PR", "VI",
})

SEARCH_FIELDS: tuple[str, ...] = (
    "id",
    "school.name",
    "school.city",
    "school.state",
    "school.zip",
    "school.school_url",
    "school.ownership",
    "latest.student.size",
    "latest.admissions.admission_rate.overall",
    "latest.cost.tuition.in_state",
    "latest.cost.tuition.out_of_state",
    "latest.earnings.10_yrs_after_entry.median",
    "latest.completion.completion_rate_4yr_150nt",
)

DETAIL_FIELDS: tuple[str, ...] = SEARCH_FIELDS + (
    "school.locale",
    "latest.admissions.sat_scores.average.overall",
    "latest.cost.attendance.academic_year",
    "latest.aid.median_debt.completers.overall",
    "latest.aid.pell_grant_rate",
    "latest.student.retention_rate.four_year.full_time",
)

DEFAULT_SETTINGS: dict[str, Any] = {
    "scorecard_api_key": "",
    "allow_demo_key": True,
    "request_timeout_seconds": DEFAULT_TIMEOUT,
}

CAVEATS = [
    "Outcomes describe historical cohorts, not the school today: latest.* is the most recent available data for each metric, and different metrics may come from different data years (College Scorecard docs). Figures lag and refresh periodically.",
    "Not a ranking: College Scorecard is a U.S. Department of Education dataset of institution-reported figures; it does not measure program quality, fit or value for a particular student.",
    "Missing values are null, not zero: small cohorts, privacy suppression or non-reporting can omit fields. A null admission rate often means open admissions or no reported admissions data.",
    "admission_rate is overall (all applicants), not by residency, program or aid status. tuition_in_state / tuition_out_state are published sticker tuition for the latest year, not net price after grants; attendance_cost is total cost of attendance before aid.",
    "median_earnings covers students who received federal aid and were working 10 years after entry; it excludes non-recipients, non-workers and many graduate outcomes. completion_rate is the share of first-time full-time students completing within 150% of normal time. median_debt_completers is federal loan debt among completers with loans; pell_grant_rate is the share of undergraduates receiving Pell grants.",
    "Data are institution-reported and may change without notice. Verify material decisions with the school's official site, financial aid office and College Navigator (https://collegescorecard.ed.gov/).",
    "The DEMO_KEY fallback is shared and low-limited (api.data.gov docs: 30 requests per IP per hour and 50 per day for DEMO_KEY; 1,000 per hour for a personal key). HTTP 429 becomes a ToolError with reason rate_limited.",
]

VERIFICATION = (
    "Live-verified on 2027-01-02 with api_key=DEMO_KEY: GET /v1/schools?school.name=Harvard"
    "&per_page=2&fields=... -> HTTP 200 {metadata:{page:0,total:1,per_page:2}, "
    "results:[{school.name:'Harvard University', school.city:'Cambridge', school.state:'MA', "
    "school.zip:'02138', school.ownership:2, id:166027, latest.student.size:7601, "
    "latest.admissions.admission_rate.overall:0.0365, latest.cost.tuition.in_state:64796, "
    "latest.cost.tuition.out_of_state:64796, latest.earnings.10_yrs_after_entry.median:121957, "
    "latest.completion.completion_rate_4yr_150nt:0.9708}]}; GET /v1/schools?school.state=RI"
    "&per_page=2&fields=... -> HTTP 200 (total 23); GET /v1/schools?school.state=MA"
    "&school.ownership=1&per_page=1 -> HTTP 200; GET /v1/schools?id=166027&fields=... -> "
    "HTTP 200 single result also returning school.school_url 'www.harvard.edu/', "
    "school.locale 12, latest.admissions.sat_scores.average.overall 1553, "
    "latest.cost.attendance.academic_year 89279, latest.aid.median_debt.completers.overall "
    "17559, latest.aid.pell_grant_rate 0.1993 and latest.student.retention_rate.four_year."
    "full_time 0.983; GET /v1/schools?school.name=NonexistentZzz -> HTTP 200 "
    "{metadata:{page:0,total:0,per_page:2},results:[]}. Path-style GET /v1/schools/166027"
    "?api_key=DEMO_KEY returned HTTP 404 (HTML 'An Error Occurred: Not Found') on 2027-01-02, "
    "as did /v1/schools/999999999; the id-filter request ?id=999999999 also returned HTTP 404. "
    "Plugin-level calls with DEMO_KEY on 2027-01-02: college_search('Harvard', state='MA') and "
    "college_detail(166027) returned HTTP 200 and normalized rows as listed above; the next call "
    "returned HTTP 429 ('You have exceeded your rate limit. Try again later or contact us for "
    "assistance: https://api.data.gov:443', Retry-After 24310 seconds), surfaced as reason "
    "rate_limited."
)

UNVERIFIED = [
    "school.ownership filter values 1, 2 and 3 follow the College Scorecard data dictionary; ownership=1 was probed live as a filter, code 2 was observed in results, and code 3 (private_forprofit) was not separately observed.",
    "HTTP 429 and 401/403 response bodies were not observed live; the plugin maps them generically (rate_limited, auth_failed).",
    "No program-level (field-of-study) fields are requested; only the verified institution-level fields listed in status.fields are used.",
]

Fetcher = Callable[[str, dict[str, str]], Any]


class CollegeError(RuntimeError):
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
            msg = err.get("message") or err.get("code") or err.get("detail")
            if msg:
                return _short(str(msg))
        if isinstance(err, str) and err:
            return _short(err)
        msg = data.get("message") or data.get("detail")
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


def _public_url(params: dict[str, str]) -> str:
    shown = dict(params)
    shown["api_key"] = "REDACTED"
    return f"{SCORECARD_BASE}?{urllib.parse.urlencode(shown)}"


def _normalize_website(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    if any(ord(ch) <= 32 for ch in text):
        return None
    if text.lower().startswith(("http://", "https://")):
        candidate = text
    else:
        candidate = "https://" + text.lstrip("/")
    try:
        parsed = urllib.parse.urlsplit(candidate)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    return candidate


def _ownership(raw: dict[str, Any]) -> tuple[str | None, int | None]:
    code = _int_or_none(raw.get("school.ownership"))
    label = OWNERSHIP_LABELS.get(code) if code is not None else None
    return label, code if label is not None else None


def _normalize_school(raw: Any, *, detail: bool = False) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    school_id = _int_or_none(raw.get("id"))
    if school_id is None:
        return None
    label, code = _ownership(raw)
    size = _int_or_none(raw.get("latest.student.size"))
    school: dict[str, Any] = {
        "id": school_id,
        "name": _clean(raw.get("school.name")),
        "city": _clean(raw.get("school.city")),
        "state": _clean(raw.get("school.state")),
        "zip": _clean(raw.get("school.zip")),
        "ownership": label,
        "ownership_code": code,
        "url": _normalize_website(raw.get("school.school_url")),
        "size": size,
        "admission_rate": _num_or_none(raw.get("latest.admissions.admission_rate.overall")),
        "tuition_in_state": _num_or_none(raw.get("latest.cost.tuition.in_state")),
        "tuition_out_state": _num_or_none(raw.get("latest.cost.tuition.out_of_state")),
        "median_earnings": _num_or_none(raw.get("latest.earnings.10_yrs_after_entry.median")),
        "completion_rate": _num_or_none(raw.get("latest.completion.completion_rate_4yr_150nt")),
    }
    if detail:
        school.update({
            "locale": _int_or_none(raw.get("school.locale")),
            "sat_average": _num_or_none(raw.get("latest.admissions.sat_scores.average.overall")),
            "attendance_cost": _num_or_none(raw.get("latest.cost.attendance.academic_year")),
            "median_debt_completers": _num_or_none(
                raw.get("latest.aid.median_debt.completers.overall")
            ),
            "pell_grant_rate": _num_or_none(raw.get("latest.aid.pell_grant_rate")),
            "retention_rate": _num_or_none(
                raw.get("latest.student.retention_rate.four_year.full_time")
            ),
        })
    return school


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


class CollegeStore:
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
        setting = str(self._setting("scorecard_api_key") or "").strip()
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
            raise CollegeError(
                "College Scorecard API key not configured. Set the scorecard_api_key plugin "
                "setting or SCORECARD_API_KEY in the profile .env, or enable allow_demo_key to "
                f"use the low-limited DEMO_KEY fallback. Free keys: {SIGNUP_URL}",
                reason="missing_api_key",
            )
        return key, source

    # -- HTTP -----------------------------------------------------------------

    def _map_http_error(self, exc: BaseException, *, key: str, key_source: str) -> CollegeError:
        code = _int_or_none(getattr(exc, "code", 0)) or 0
        detail = _redact(_http_error_detail(exc), *_secrets_to_redact(key))
        if code == 429:
            message = "College Scorecard API: rate limited (HTTP 429)."
            if detail:
                message += f" {detail}"
            retry = _retry_after(exc)
            if retry is not None:
                message += f" Retry-After: {retry} seconds."
            if key_source == "demo":
                message += (
                    " DEMO_KEY fallback is shared and low-limited (api.data.gov docs: 30 requests "
                    "per IP per hour and 50 per day for DEMO_KEY); wait for the window to reset or "
                    "configure a personal key with scorecard_api_key / SCORECARD_API_KEY — free "
                    f"keys at {SIGNUP_URL}."
                )
            else:
                message += (
                    " Wait and retry; personal keys default to 1,000 requests per IP per hour per "
                    "College Scorecard docs."
                )
            return CollegeError(message, reason="rate_limited", status=code)
        if code in (401, 403):
            text = _with_detail(f"College Scorecard API rejected the API key (HTTP {code}).", detail)
            text += " Check scorecard_api_key or SCORECARD_API_KEY."
            return CollegeError(text, reason="auth_failed", status=code)
        if code == 404:
            return CollegeError(
                _with_detail("College Scorecard API resource not found (HTTP 404).", detail),
                reason="not_found", status=code,
            )
        if code == 400:
            return CollegeError(
                _with_detail("College Scorecard API rejected the request (HTTP 400).", detail),
                reason="bad_request", status=code,
            )
        return CollegeError(
            _with_detail(f"College Scorecard API returned HTTP {code}.", detail),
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
                raise CollegeError(f"{source}: empty response.", reason="bad_upstream_response")
            try:
                return json.loads(text)
            except (ValueError, TypeError) as exc:
                raise CollegeError(
                    f"{source}: response was not valid JSON.", reason="bad_upstream_response"
                ) from exc
        if payload is None:
            raise CollegeError(f"{source}: empty response.", reason="bad_upstream_response")
        return payload

    def _request(
        self,
        source: str,
        params: dict[str, str],
        *,
        key: str,
        key_source: str,
    ) -> tuple[Any, str]:
        params = dict(params)
        params["api_key"] = key
        url = f"{SCORECARD_BASE}?{urllib.parse.urlencode(params)}"
        public_url = _public_url(params)
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, headers)
            except CollegeError:
                raise
            except urllib.error.HTTPError as exc:
                raise self._map_http_error(exc, key=key, key_source=key_source) from exc
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise CollegeError(
                    f"{source}: request failed ({type(exc).__name__}).", reason="network"
                ) from exc
            return self._parse_payload(source, payload), public_url
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise CollegeError(f"{source}: response too large.", reason="too_large")
                return self._parse_payload(source, body), public_url
        except CollegeError:
            raise
        except urllib.error.HTTPError as exc:
            raise self._map_http_error(exc, key=key, key_source=key_source) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise CollegeError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise CollegeError(
                f"{source}: response was not valid JSON.", reason="bad_upstream_response"
            ) from exc

    def _results(self, payload: Any, source: str) -> tuple[list[Any], dict[str, Any]]:
        if not isinstance(payload, dict):
            raise CollegeError(
                f"{source}: unexpected response (expected a JSON object).",
                reason="bad_upstream_response",
            )
        results = payload.get("results")
        if isinstance(results, list):
            raw_meta = payload.get("metadata")
            meta = raw_meta if isinstance(raw_meta, dict) else {}
            return results, meta
        err = payload.get("error") or payload.get("message")
        if err is not None:
            detail = _decode_error_body(json.dumps(payload))
            raise CollegeError(
                f"{source}: {detail or 'upstream error'}.", reason="upstream_error"
            )
        raise CollegeError(
            f"{source}: unexpected response (missing results list).",
            reason="bad_upstream_response",
        )

    # -- validation -----------------------------------------------------------

    def _validate_query(self, query: Any) -> str | None:
        if query is None:
            return None
        if isinstance(query, bool):
            raise CollegeError("query must be text.", reason="invalid_query")
        text = str(query).strip()
        if not text:
            return None
        if any(ord(ch) < 32 for ch in text):
            raise CollegeError("query must not contain control characters.", reason="invalid_query")
        if len(text) > MAX_QUERY_CHARS:
            raise CollegeError(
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
            raise CollegeError(
                "state must be a 2-letter USPS state/territory code such as MA or CA.",
                reason="invalid_state",
            )
        return code

    def _validate_ownership(self, value: Any) -> tuple[int | None, str | None]:
        if value is None:
            return None, None
        text = str(value).strip().lower().replace("-", "_").replace(" ", "_")
        if not text:
            return None, None
        if text in ("1", "2", "3"):
            code = int(text)
            return code, OWNERSHIP_LABELS[code]
        code = OWNERSHIP_CODES.get(text)
        if code is None:
            raise CollegeError(
                "ownership must be one of public, private_nonprofit or private_forprofit.",
                reason="invalid_ownership",
            )
        return code, OWNERSHIP_LABELS[code]

    def _validate_limit(self, value: Any) -> int:
        if value is None or value == "":
            return DEFAULT_LIMIT
        if isinstance(value, bool):
            raise CollegeError("limit must be an integer.", reason="invalid_limit")
        if isinstance(value, float) and not value.is_integer():
            raise CollegeError("limit must be an integer.", reason="invalid_limit")
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise CollegeError("limit must be an integer.", reason="invalid_limit") from exc
        return max(1, min(number, MAX_LIMIT))

    def _validate_page(self, value: Any) -> int:
        if value is None or value == "":
            return DEFAULT_PAGE
        if isinstance(value, bool):
            raise CollegeError("page must be a zero-indexed integer.", reason="invalid_page")
        if isinstance(value, float) and not value.is_integer():
            raise CollegeError("page must be a zero-indexed integer.", reason="invalid_page")
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise CollegeError("page must be a zero-indexed integer.", reason="invalid_page") from exc
        if number < 0 or number > MAX_PAGE:
            raise CollegeError(
                f"page must be between 0 and {MAX_PAGE} (zero-indexed).", reason="invalid_page"
            )
        return number

    def _validate_school_id(self, value: Any) -> int:
        if value is None or str(value).strip() == "":
            raise CollegeError(
                "id is required (College Scorecard numeric school id, e.g. 166027).",
                reason="invalid_id",
            )
        if isinstance(value, bool):
            raise CollegeError("id must be a positive integer.", reason="invalid_id")
        if isinstance(value, float) and not value.is_integer():
            raise CollegeError("id must be a positive integer.", reason="invalid_id")
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError) as exc:
            raise CollegeError("id must be a positive integer.", reason="invalid_id") from exc
        if number < MIN_SCHOOL_ID or number > MAX_SCHOOL_ID:
            raise CollegeError(
                "id must be a College Scorecard numeric school id (positive integer, e.g. 166027).",
                reason="invalid_id",
            )
        return number

    # -- search ---------------------------------------------------------------

    def search(
        self,
        query: Any = None,
        *,
        state: Any = None,
        ownership: Any = None,
        limit: Any = DEFAULT_LIMIT,
        page: Any = DEFAULT_PAGE,
    ) -> dict[str, Any]:
        text = self._validate_query(query)
        st = self._validate_state(state)
        own_code, own_label = self._validate_ownership(ownership)
        lim = self._validate_limit(limit)
        requested_page = self._validate_page(page)
        if text is None and st is None and own_code is None:
            raise CollegeError(
                "Provide at least one of query (school name), state or ownership.",
                reason="invalid_arguments",
            )
        params: dict[str, str] = {
            "fields": ",".join(SEARCH_FIELDS),
            "per_page": str(lim),
            "page": str(requested_page),
        }
        if text:
            params["school.name"] = text
        if st:
            params["school.state"] = st
        if own_code is not None:
            params["school.ownership"] = str(own_code)
        key, key_source = self._require_key()
        source = "College Scorecard search"
        payload, public_url = self._request(
            source, params, key=key, key_source=key_source
        )
        raw_results, meta = self._results(payload, source)
        schools: list[dict[str, Any]] = []
        skipped = 0
        for raw in raw_results:
            item = _normalize_school(raw)
            if item is None:
                skipped += 1
                continue
            schools.append(item)
        schools = schools[:lim]
        total = _int_or_none(meta.get("total"))
        returned_page = _int_or_none(meta.get("page"))
        per_page = _int_or_none(meta.get("per_page"))
        if schools:
            note = (
                "College Scorecard institution-level results normalized from the requested "
                "fields. latest.* metrics are the most recent available data per metric, not "
                "necessarily the same year; this is not a ranking."
            )
        else:
            note = (
                "No schools matched this query/filter. An empty result is not evidence that no "
                "such institution exists; try a shorter name or drop filters."
            )
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "College Scorecard API",
            "endpoint": SCORECARD_BASE,
            "query": text,
            "state": st,
            "ownership": own_label,
            "ownership_code": own_code,
            "limit": lim,
            "page": returned_page if returned_page is not None else requested_page,
            "requested_page": requested_page,
            "total": total,
            "per_page": per_page,
            "retrieved": len(raw_results),
            "skipped": skipped,
            "count": len(schools),
            "schools": schools,
            "source_url": public_url,
            "api_key_source": key_source,
            "note": note,
            "caveats": list(CAVEATS),
        }

    # -- detail ---------------------------------------------------------------

    def detail(self, school_id: Any) -> dict[str, Any]:
        sid = self._validate_school_id(school_id)
        params = {"id": str(sid), "fields": ",".join(DETAIL_FIELDS)}
        key, key_source = self._require_key()
        source = "College Scorecard detail"
        try:
            payload, public_url = self._request(
                source, params, key=key, key_source=key_source
            )
        except CollegeError as exc:
            if exc.reason == "not_found":
                raise CollegeError(
                    f"No school found with id {sid} (College Scorecard returned HTTP 404).",
                    reason="not_found",
                ) from exc
            raise
        raw_results, meta = self._results(payload, source)
        school = _normalize_school(raw_results[0], detail=True) if raw_results else None
        if school is None:
            raise CollegeError(
                f"No school found with id {sid} (College Scorecard returned no result).",
                reason="not_found",
            )
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "College Scorecard API",
            "endpoint": SCORECARD_BASE,
            "id": sid,
            "retrieved": len(raw_results),
            "total": _int_or_none(meta.get("total")),
            "school": school,
            "source_url": public_url,
            "api_key_source": key_source,
            "note": (
                "College Scorecard detail normalized from the verified ?id= filter endpoint "
                "(the path-style /v1/schools/{id} endpoint returned HTTP 404 on 2027-01-02). "
                "latest.* metrics can come from different data years and missing values are null, "
                "not zero; not a ranking."
            ),
            "caveats": list(CAVEATS),
        }

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        key, source = self._resolve_key()
        configured = source in ("settings", "env")
        return {
            "ok": True,
            "plugin": "college-desk",
            "version": VERSION,
            "checked_at": iso_utc(self._clock()),
            "source": "College Scorecard API (api.data.gov)",
            "verified": True,
            "verified_at": VERIFIED_AT,
            "endpoint": SCORECARD_BASE,
            "detail_filter": f"{SCORECARD_BASE}?id={{id}}&fields=...",
            "path_style_endpoint": {
                "url": "https://api.data.gov/ed/collegescorecard/v1/schools/{id}",
                "available": False,
                "note": (
                    "Returned HTTP 404 (HTML 'An Error Occurred: Not Found') on 2027-01-02 for "
                    "both a valid id (166027) and an unknown id; college_detail uses the verified "
                    "?id= filter instead."
                ),
            },
            "auth": {
                "configured": configured,
                "source": source,
                "demo_fallback": source == "demo",
                "demo_key_in_use": source == "demo",
                "setting": "scorecard_api_key",
                "env_names": list(ENV_NAMES),
                "env_primary": "SCORECARD_API_KEY",
                "allow_demo_key": self._allow_demo_key(),
                "signup_url": SIGNUP_URL,
            },
            "rate_limits": {
                "demo_key": (
                    "30 requests per IP per hour and 50 requests per IP per day (api.data.gov "
                    "DEMO_KEY limits); shared and low. DEMO_KEY worked for the 2027-01-02 probes."
                ),
                "personal_key": "1,000 requests per IP per hour by default (College Scorecard docs); HTTP 429 Too Many Requests when exceeded.",
                "behavior": (
                    "HTTP 429 becomes a ToolError with reason rate_limited and a message to wait "
                    "or configure a personal key; the plugin never retries or sleeps."
                ),
            },
            "limits": {
                "search_limit": {"default": DEFAULT_LIMIT, "max": MAX_LIMIT},
                "page": {"default": DEFAULT_PAGE, "max": MAX_PAGE, "note": "Zero-indexed; metadata.page was 0 for the first page in live probes."},
                "ownership": dict(OWNERSHIP_CODES),
                "query_max_chars": MAX_QUERY_CHARS,
                "school_id": {"min": MIN_SCHOOL_ID, "max": MAX_SCHOOL_ID},
            },
            "fields": {
                "search": list(SEARCH_FIELDS),
                "detail": list(DETAIL_FIELDS),
                "note": "All requested field names were live-verified on 2027-01-02; missing values come back omitted and normalize to null.",
            },
            "verification": VERIFICATION,
            "unverified": list(UNVERIFIED),
            "timeout_seconds": self._timeout(),
            "settings": {
                "scorecard_api_key": "configured" if configured else "",
                "allow_demo_key": self._allow_demo_key(),
                "request_timeout_seconds": self._timeout(),
            },
            "settings_errors": [],
            "caveats": list(CAVEATS),
            "notes": [
                "No network request is made by college_status; college_search and college_detail fetch live from api.data.gov only.",
                "Read-only HTTPS GET with stdlib urllib, timeout, urlencode and a descriptive User-Agent. The API key is sent only as the api_key query parameter to api.data.gov and is redacted from source_url and every error message.",
                "Keys come from the scorecard_api_key setting first, then the profile environment/secrets store (SCORECARD_API_KEY, then COLLEGE_SCORECARD_API_KEY). With no key, allow_demo_key=true falls back to DEMO_KEY; set allow_demo_key=false to require a personal key.",
                "college_detail uses GET /v1/schools?id=<id>&fields=..., not the path-style /v1/schools/<id> endpoint (which returned 404 live).",
                "No cache, database, telemetry, subprocesses or background polling. No program-level (field-of-study) data is requested.",
                "This plugin reports Department of Education data; it is not a ranking and not advice on where to enroll.",
            ],
        }
