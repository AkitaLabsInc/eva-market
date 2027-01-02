"""Hospital quality and waiting-time comparison for the hospital-compare plugin.

Two live sources are used:

* **US CMS Provider Data API** — dataset ``xubh-q36u`` ("Hospital General
  Information"), keyless. Verified live 2027-01-02: 5,435 hospitals; dataset
  metadata modified 2026-10-26, issued 2025-01-08; filters use
  ``conditions[i][property]``, ``conditions[i][operator]`` and
  ``conditions[i][value]`` with ``=`` and ``contains``. Ratings and measure
  group counts are historic, self-reported quality data.
* **HospitalWaits Public API v1** (https://hospitalwaits.co.uk/api/v1) — a
  third-party free keyless API by Doctor Data Ltd built on monthly NHS England
  RTT statistics. Verified live 2027-01-02: 18 specialties, 574 trusts,
  ``/wait`` and ``/national/{specialty}`` returned data through October 2026
  (``lastUpdated`` 2026-10-31). A&E data is monthly statistics, not live queue
  times. Responses are envelope-checked and treated as unavailable if they do
  not match the documented shape.

Ontario Health's time-spent page and CMS hospital price-transparency files are
link-only notes: no scraping and no multi-hundred-megabyte price files are
fetched.

Production transport is stdlib ``urllib`` only (HTTPS GET, timeout,
descriptive User-Agent, ``urlencode``, 4 MiB response cap). Tests inject a
``fetcher(url, headers)`` returning decoded JSON or monkeypatch
``urllib.request.urlopen``.
"""
from __future__ import annotations

import gzip
import json
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "Eva Hospital Compare/0.1 (contact@example.invalid)"
VERIFIED_ON = "2027-01-02"

CMS_DATASET_ID = "xubh-q36u"
CMS_DATASET_NAME = "Hospital General Information"
CMS_DATASET_MODIFIED = "2026-10-26"
CMS_DATASET_ISSUED = "2025-01-08"
CMS_HOSPITALS_OBSERVED = 5435
CMS_QUERY_BASE = (
    f"https://data.cms.gov/provider-data/api/1/datastore/query/{CMS_DATASET_ID}/0"
)
CMS_DATASET_URL = (
    f"https://data.cms.gov/provider-data/dataset/{CMS_DATASET_ID}"
)
CMS_META_URL = (
    "https://data.cms.gov/provider-data/api/1/metastore/schemas/dataset/items/"
    f"{CMS_DATASET_ID}"
)
CMS_CARE_COMPARE_BASE = "https://www.medicare.gov/care-compare/details/hospital/"
CMS_ATTRIBUTION = (
    "Centers for Medicare & Medicaid Services (CMS) Provider Data — "
    f"{CMS_DATASET_NAME} ({CMS_DATASET_ID})"
)
CMS_DISCLAIMER = (
    f"CMS {CMS_DATASET_NAME} (dataset metadata modified "
    f"{CMS_DATASET_MODIFIED}) is historic, self-reported quality data — not "
    "medical advice and not a live measure of care quality."
)

NHS_BASE = "https://hospitalwaits.co.uk/api/v1"
NHS_DOCS = "https://hospitalwaits.co.uk/api/docs"
NHS_OPENAPI = "https://hospitalwaits.co.uk/api/openapi.json"
NHS_TERMS = "https://hospitalwaits.co.uk/terms"
NHS_DATA_LAST_UPDATED = "2026-10-31"
NHS_SPECIALTIES_OBSERVED = 18
NHS_TRUSTS_OBSERVED = 574
NHS_SOURCE = "NHS England RTT via HospitalWaits (OGL v3.0)"
NHS_ATTRIBUTION = (
    "Source: NHS England RTT (Open Government Licence v3.0), compiled by "
    "HospitalWaits (https://hospitalwaits.co.uk)."
)
NHS_LICENSE = {
    "source_data": "Open Government Licence v3.0 (NHS England RTT statistics)",
    "compilation": (
        "© Doctor Data Ltd — the compilation, rankings and derived figures are "
        "not covered by the OGL; attribution required, bulk reuse by arrangement."
    ),
    "terms": NHS_TERMS,
    "attribution": NHS_ATTRIBUTION,
}
NHS_DISCLAIMERS = [
    "Not medical advice. In an emergency call 999 (UK) or 911 (US); for urgent NHS advice call 111.",
    "NHS waiting times come from a third-party API (HospitalWaits / Doctor Data Ltd, not affiliated with the NHS) built on monthly NHS England RTT statistics — historic medians, not live queue times.",
    "NHS A&E data is monthly statistics, not live queue times; never use it to advise on an emergency.",
    "Rankings and medians are Doctor Data Ltd's compilation; individual waits vary and the official NHS source is authoritative.",
]

ONTARIO_URL = (
    "https://ontariohealth.ca/system/reporting/performance/"
    "time-spent-in-emergency-departments"
)
PRICE_TRANSPARENCY_URL = (
    "https://www.cms.gov/priorities/key-initiatives/hospital-price-transparency"
)

MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_SEARCH_LIMIT = 25
DEFAULT_SEARCH_LIMIT = 10
MAX_WAITS_LIMIT = 25
MAX_QUERY_CHARS = 100
DEFAULT_TIMEOUT_SECONDS = 15
DEFAULT_CACHE_TTL_SECONDS = 300

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
    "cache_ttl_seconds": DEFAULT_CACHE_TTL_SECONDS,
    "nhs_enabled": True,
}

_STATE_RE = re.compile(r"^[A-Za-z]{2}$")
_PROVIDER_ID_RE = re.compile(r"^[0-9]{6}$")
_TOKEN_RE = re.compile(r"[^a-z0-9]+")
_SPEC_STOP = {"the", "and", "nhs", "service", "services"}
_TRUST_STOP = {"the", "and", "nhs"}
_NHS_NOT_FOUND_CODES = {
    "no_data",
    "unknown_trust",
    "unknown_specialty",
    "unknown_provider",
    "not_found",
}

Fetcher = Callable[[str, dict[str, str]], Any]
_MISSING = object()
_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_LOCK = threading.Lock()


class HospitalError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.details = details or {}


def clear_cache() -> None:
    """Drop every in-process cached payload (used by tests and manual refresh)."""
    with _CACHE_LOCK:
        _CACHE.clear()


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
    """Parse a number defensively; accept numeric strings and comma decimals."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.count(",") == 1 and "." not in text:
            text = text.replace(",", ".")
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def _int_or_none(value: Any) -> int | None:
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _bool_yes_no(value: Any) -> bool | None:
    text = _clean(value)
    if text is None:
        return None
    lowered = text.lower()
    if lowered in ("yes", "y", "true", "1"):
        return True
    if lowered in ("no", "n", "false", "0"):
        return False
    return None


def _bool_setting(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    text = _clean(value)
    if text is None:
        return default
    lowered = text.lower()
    if lowered in ("true", "1", "yes", "on"):
        return True
    if lowered in ("false", "0", "no", "off"):
        return False
    return default


def _cms_dataset() -> dict[str, Any]:
    return {
        "id": CMS_DATASET_ID,
        "name": CMS_DATASET_NAME,
        "modified": CMS_DATASET_MODIFIED,
        "issued": CMS_DATASET_ISSUED,
        "verified_on": VERIFIED_ON,
        "source_url": CMS_DATASET_URL,
    }


def _decode_json(body: bytes) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise HospitalError(
                "Upstream sent an unreadable gzip response.",
                reason="bad_upstream_response",
            ) from exc
    if len(body) > MAX_BODY_BYTES:
        raise HospitalError("Response too large.", reason="too_large")
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise HospitalError(
            "Upstream response was not valid JSON.",
            reason="bad_upstream_response",
        ) from exc


def _normalize_state(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    if not _STATE_RE.match(text):
        raise HospitalError(
            "state must be a two-letter US state/territory code (e.g. CA, VT, DC).",
            reason="invalid_state",
        )
    return text.upper()


def _normalize_provider_id(value: Any) -> str:
    text = "" if value is None else str(value).strip()
    if not _PROVIDER_ID_RE.match(text):
        raise HospitalError(
            "provider_id must be the 6-digit CMS facility_id (for example "
            "010001; keep leading zeros).",
            reason="invalid_provider_id",
        )
    return text


# -- CMS normalization --------------------------------------------------------


def normalize_cms_search(row: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize one CMS Hospital General Information row for search results."""
    if not isinstance(row, dict):
        return None
    provider_id = _clean(row.get("facility_id"))
    if provider_id is None:
        return None
    name = _clean(row.get("facility_name")) or f"Hospital {provider_id}"
    state = _clean(row.get("state"))
    rating = _int_or_none(row.get("hospital_overall_rating"))
    if rating is not None and not (1 <= rating <= 5):
        rating = None
    return {
        "provider_id": provider_id,
        "name": name,
        "address": _clean(row.get("address")),
        "city": _clean(row.get("citytown")),
        "state": state.upper() if state else None,
        "zip": _clean(row.get("zip_code")),
        "phone": _clean(row.get("telephone_number")),
        "type": _clean(row.get("hospital_type")),
        "ownership": _clean(row.get("hospital_ownership")),
        "emergency_services": _bool_yes_no(row.get("emergency_services")),
        "rating": rating,
        "url": (f"{CMS_CARE_COMPARE_BASE}{provider_id}/" if provider_id else CMS_DATASET_URL),
    }


def _group_counts(row: dict[str, Any], prefix: str) -> dict[str, Any]:
    """Extract a CMS measure group (better/no-different/worse are counts)."""
    return {
        "group_measure_count": _int_or_none(row.get(f"{prefix}_group_measure_count")),
        "facility_measure_count": _int_or_none(
            row.get(f"count_of_facility_{prefix}_measures")
        ),
        "better": _int_or_none(row.get(f"count_of_{prefix}_measures_better")),
        "no_different": _int_or_none(
            row.get(f"count_of_{prefix}_measures_no_different")
        ),
        "worse": _int_or_none(row.get(f"count_of_{prefix}_measures_worse")),
        "footnote": _clean(row.get(f"{prefix}_group_footnote")),
    }


def _simple_group_counts(row: dict[str, Any], prefix: str) -> dict[str, Any]:
    """Extract a CMS group that publishes only measure counts and a footnote."""
    return {
        "group_measure_count": _int_or_none(row.get(f"{prefix}_group_measure_count")),
        "facility_measure_count": _int_or_none(
            row.get(f"count_of_facility_{prefix}_measures")
        ),
        "footnote": _clean(row.get(f"{prefix}_group_footnote")),
    }


def normalize_cms_detail(row: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize one CMS hospital into the fuller detail shape."""
    base = normalize_cms_search(row)
    if base is None:
        return None
    detail = dict(base)
    detail.update(
        {
            "county": _clean(row.get("countyparish")),
            "birthing_friendly": _bool_yes_no(
                row.get("meets_criteria_for_birthing_friendly_designation")
            ),
            "rating_footnote": _clean(row.get("hospital_overall_rating_footnote")),
            "mortality": _group_counts(row, "mort"),
            "safety": _group_counts(row, "safety"),
            "readmission": _group_counts(row, "readm"),
            "patient_experience": _simple_group_counts(row, "pt_exp"),
            "timely_and_effective_care": _simple_group_counts(row, "te"),
            "source": "cms",
            "source_url": CMS_DATASET_URL,
            "dataset": _cms_dataset(),
            "disclaimer": CMS_DISCLAIMER,
        }
    )
    return detail


# -- NHS normalization --------------------------------------------------------


def _normalize_specialty(row: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    slug = _clean(row.get("slug"))
    name = _clean(row.get("name"))
    if not slug or not name:
        return None
    return {
        "code": _clean(row.get("code")),
        "slug": slug,
        "name": name,
        "url": _clean(row.get("url")),
        "api_url": _clean(row.get("apiUrl")),
    }


def _normalize_trust(row: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    slug = _clean(row.get("slug"))
    name = _clean(row.get("name"))
    if not slug or not name:
        return None
    independent = row.get("isIndependent")
    if not isinstance(independent, bool):
        independent = _bool_yes_no(independent)
    return {
        "ods_code": _clean(row.get("odsCode")),
        "slug": slug,
        "name": name,
        "city": _clean(row.get("city")),
        "postcode": _clean(row.get("postcode")),
        "cqc_rating": _clean(row.get("cqcRating")),
        "is_independent": independent,
    }


def normalize_nhs_wait(
    trust: dict[str, Any],
    specialty: dict[str, Any],
    wait: dict[str, Any],
    payload: dict[str, Any],
) -> dict[str, Any] | None:
    trust_name = _clean(trust.get("name")) or _clean(trust.get("slug"))
    spec_name = _clean(specialty.get("name")) or _clean(specialty.get("slug"))
    if not trust_name:
        return None
    return {
        "trust": trust_name,
        "specialty": spec_name,
        "wait_weeks": _num(wait.get("medianWeeks")),
        "patients_waiting": _int_or_none(wait.get("totalWaiting")),
        "period": (
            _clean(wait.get("period"))
            or _clean(wait.get("periodDate"))
            or _clean(payload.get("lastUpdated"))
        ),
        "source": NHS_SOURCE,
    }


def normalize_nhs_ranking(
    row: dict[str, Any], specialty_name: str | None, payload: dict[str, Any]
) -> dict[str, Any] | None:
    trust_name = _clean(row.get("name")) or _clean(row.get("slug"))
    if not trust_name:
        return None
    return {
        "trust": trust_name,
        "specialty": specialty_name,
        "wait_weeks": _num(row.get("medianWeeks")),
        "patients_waiting": _int_or_none(row.get("totalWaiting")),
        # The national ranking rows omit the RTT period label; the envelope's
        # lastUpdated date is the reference date for the data.
        "period": _clean(payload.get("lastUpdated")),
        "source": NHS_SOURCE,
    }


def _nhs_dataset_note(last_updated: Any) -> str:
    updated = _clean(last_updated) or NHS_DATA_LAST_UPDATED
    return (
        "NHS England RTT monthly statistics through "
        f"{updated} (data period as published by the source) — historic "
        "waiting-list medians, not live queue times."
    )


# -- matching helpers ---------------------------------------------------------


def _tokens(text: str, stop: set[str]) -> list[str]:
    parts = [part for part in _TOKEN_RE.split(text.casefold()) if part]
    return [part for part in parts if len(part) >= 3 and part not in stop]


def _token_match(tokens: list[str], haystack: str) -> bool:
    if not tokens:
        return False
    lowered = haystack.casefold().replace("&", " and ")
    return all(token[:6] in lowered for token in tokens)


class HospitalCompareStore:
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
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULTS.items():
            try:
                value = settings.get(key, default)
            except Exception:  # noqa: BLE001 - settings boundary
                continue
            if value is not None:
                out[key] = value
        return out

    def _setting(self, key: str) -> Any:
        return self._settings.get(key, DEFAULTS[key])

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw = _num(self._setting(key))
        if raw is None or not float(raw).is_integer():
            value = default
        else:
            value = int(raw)
        return max(low, min(high, value))

    def _timeout(self) -> float:
        return float(
            self._int_setting(
                "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS, 1, 120
            )
        )

    def _cache_ttl(self) -> int:
        return self._int_setting(
            "cache_ttl_seconds", DEFAULT_CACHE_TTL_SECONDS, 0, 3600
        )

    def _long_ttl(self) -> int:
        ttl = self._cache_ttl()
        return 0 if ttl <= 0 else max(ttl, 3600)

    def _nhs_enabled(self) -> bool:
        return _bool_setting(self._setting("nhs_enabled"), True)

    # -- cache ----------------------------------------------------------------

    def _cache_get(self, key: str) -> Any:
        with _CACHE_LOCK:
            entry = _CACHE.get(key)
            if entry is None:
                return _MISSING
            expires, value = entry
            if expires <= self._clock():
                _CACHE.pop(key, None)
                return _MISSING
            return value

    def _cache_put(self, key: str, value: Any, *, ttl: int | None = None) -> None:
        lifetime = self._cache_ttl() if ttl is None else ttl
        if lifetime <= 0:
            return
        with _CACHE_LOCK:
            _CACHE[key] = (self._clock() + lifetime, value)

    # -- HTTP -----------------------------------------------------------------

    def _http_error(self, source: str, code: int) -> HospitalError:
        if code == 404:
            return HospitalError(f"{source}: HTTP 404 (not found)", reason="http")
        if code == 429:
            return HospitalError(
                f"{source}: HTTP 429 (rate limited); slow down requests.",
                reason="rate_limited",
            )
        return HospitalError(f"{source}: HTTP {code}", reason="http")

    def _fetch_json(self, source: str, url: str) -> Any:
        cache_key = f"url:{url}"
        cached = self._cache_get(cache_key)
        if cached is not _MISSING:
            return cached

        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, dict(headers))
            except HospitalError:
                raise
            except urllib.error.HTTPError as exc:
                raise self._http_error(source, int(exc.code)) from exc
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise HospitalError(
                    f"{source}: request failed ({type(exc).__name__})",
                    reason="network",
                ) from exc
        else:
            request = urllib.request.Request(url, headers=headers, method="GET")
            try:
                with urllib.request.urlopen(
                    request, timeout=self._timeout()
                ) as response:
                    body = response.read(MAX_BODY_BYTES + 1)
                    if len(body) > MAX_BODY_BYTES:
                        raise HospitalError(
                            f"{source}: response too large", reason="too_large"
                        )
                    payload = _decode_json(body)
            except HospitalError:
                raise
            except urllib.error.HTTPError as exc:
                raise self._http_error(source, int(exc.code)) from exc
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                raise HospitalError(
                    f"{source}: network error ({type(exc).__name__})",
                    reason="network",
                ) from exc
            except (ValueError, TypeError) as exc:
                raise HospitalError(
                    f"{source}: response was not valid JSON",
                    reason="bad_upstream_response",
                ) from exc

        self._cache_put(cache_key, payload)
        return payload

    # -- CMS ------------------------------------------------------------------

    def _cms_url(self, conditions: list[tuple[str, str, str]], limit: int) -> str:
        params: list[tuple[str, str]] = [("limit", str(limit))]
        for index, (prop, operator, value) in enumerate(conditions):
            params.append((f"conditions[{index}][property]", prop))
            params.append((f"conditions[{index}][operator]", operator))
            params.append((f"conditions[{index}][value]", str(value)))
        return CMS_QUERY_BASE + "?" + urllib.parse.urlencode(params)

    def _cms_query(
        self, conditions: list[tuple[str, str, str]], limit: int
    ) -> tuple[list[dict[str, Any]], int | None]:
        url = self._cms_url(conditions, limit)
        payload = self._fetch_json("cms hospitals", url)
        if not isinstance(payload, dict):
            raise HospitalError(
                "cms hospitals: unexpected response format (expected a JSON object).",
                reason="bad_upstream_response",
            )
        results = payload.get("results")
        if not isinstance(results, list):
            message = _clean(payload.get("message"))
            suffix = f" ({message[:200]})" if message else ""
            raise HospitalError(
                f"cms hospitals: response did not include a results list{suffix}",
                reason="bad_upstream_response",
            )
        rows = [item for item in results if isinstance(item, dict)]
        return rows, _int_or_none(payload.get("count"))

    def _limit(self, value: Any, default: int, maximum: int) -> int:
        if value is None:
            return default
        number = _num(value)
        if number is None:
            return default
        return max(1, min(maximum, int(number)))

    # -- NHS directory --------------------------------------------------------

    def _check_nhs_envelope(self, payload: Any, context: str) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise HospitalError(
                f"{context}: NHS source returned an unrecognized response — "
                "treated as unavailable.",
                reason="source_unavailable",
            )
        source = payload.get("source")
        publisher = payload.get("publisher")
        if not isinstance(source, str) or not source.strip() or not isinstance(
            publisher, str
        ) or not publisher.strip():
            raise HospitalError(
                f"{context}: NHS source response did not match the documented "
                "HospitalWaits envelope — treated as unavailable.",
                reason="source_unavailable",
            )
        return payload

    def _raise_nhs_error(self, payload: dict[str, Any], context: str) -> None:
        error = payload.get("error")
        if isinstance(error, dict) and error:
            code = _clean(error.get("code")) or "error"
            message = _clean(error.get("message")) or "request failed"
            hint = _clean(error.get("hint"))
            reason = "not_found" if code in _NHS_NOT_FOUND_CODES else "source_unavailable"
            text = f"{context}: {message}"
            if hint:
                text += f" ({hint})"
            raise HospitalError(text, reason=reason, details={"nhs_code": code})

    def _nhs_get(
        self, path: str, params: dict[str, Any] | None, source: str
    ) -> dict[str, Any]:
        url = f"{NHS_BASE}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        try:
            payload = self._fetch_json(source, url)
        except HospitalError as exc:
            if exc.reason in (
                "http",
                "network",
                "too_large",
                "bad_upstream_response",
                "rate_limited",
            ):
                raise HospitalError(
                    f"{source}: NHS waiting-times source is unavailable ({exc}).",
                    reason="source_unavailable",
                ) from exc
            raise
        return self._check_nhs_envelope(payload, source)

    def nhs_specialties(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        cache_key = "nhs:specialties:v1"
        cached = self._cache_get(cache_key)
        if cached is not _MISSING:
            return cached["rows"], cached["meta"]
        payload = self._nhs_get("/specialties", None, "NHS specialties")
        self._raise_nhs_error(payload, "NHS specialties")
        data = payload.get("data")
        if not isinstance(data, list):
            raise HospitalError(
                "NHS specialties: response did not include a specialties list — "
                "treated as unavailable.",
                reason="source_unavailable",
            )
        rows = [
            normalized
            for normalized in (_normalize_specialty(item) for item in data)
            if normalized is not None
        ]
        if not rows:
            raise HospitalError(
                "NHS specialties: source returned no specialties — treated as "
                "unavailable.",
                reason="source_unavailable",
            )
        meta = {
            "last_updated": _clean(payload.get("lastUpdated")),
            "source": _clean(payload.get("source")),
            "license": _clean(payload.get("license")),
        }
        self._cache_put(
            cache_key, {"rows": rows, "meta": meta}, ttl=self._long_ttl()
        )
        return rows, meta

    def nhs_trusts(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        cache_key = "nhs:trusts:v1"
        cached = self._cache_get(cache_key)
        if cached is not _MISSING:
            return cached["rows"], cached["meta"]
        rows: list[dict[str, Any]] = []
        offset = 0
        meta: dict[str, Any] = {}
        last_payload: dict[str, Any] = {}
        for _page in range(12):
            payload = self._nhs_get(
                "/trusts",
                {"limit": 100, "offset": offset},
                "NHS trusts",
            )
            self._raise_nhs_error(payload, "NHS trusts")
            data = payload.get("data")
            if not isinstance(data, list):
                raise HospitalError(
                    "NHS trusts: response did not include a trust list — treated "
                    "as unavailable.",
                    reason="source_unavailable",
                )
            last_payload = payload
            for item in data:
                normalized = _normalize_trust(item)
                if normalized is not None:
                    rows.append(normalized)
            page_meta = payload.get("meta")
            if not isinstance(page_meta, dict):
                page_meta = {}
            total = _int_or_none(page_meta.get("total"))
            if total is not None:
                meta["total"] = total
            if not data or not page_meta.get("nextUrl"):
                break
            if total is not None and len(rows) >= total:
                break
            offset += len(data)
        if not rows:
            raise HospitalError(
                "NHS trusts: source returned no trusts — treated as unavailable.",
                reason="source_unavailable",
            )
        meta.update(
            {
                "last_updated": _clean(last_payload.get("lastUpdated")),
                "source": _clean(last_payload.get("source")),
                "license": _clean(last_payload.get("license")),
            }
        )
        self._cache_put(
            cache_key, {"rows": rows, "meta": meta}, ttl=self._long_ttl()
        )
        return rows, meta

    def _resolve_specialty(self, value: Any) -> dict[str, Any]:
        text = _clean(value)
        if not text:
            raise HospitalError(
                "specialty is required (a specialty slug, code or name; see "
                "hospital_status for the source link).",
                reason="invalid_specialty",
            )
        rows, _meta = self.nhs_specialties()
        wanted = text.casefold()
        exact = [
            row
            for row in rows
            if wanted
            in {
                row["slug"].casefold(),
                (row.get("code") or "").casefold(),
                row["name"].casefold(),
                row["name"].casefold().replace("&", "and"),
                row["name"].casefold().replace("&", "and").removesuffix(" service"),
            }
        ]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            raise HospitalError(
                f"Ambiguous NHS specialty {text!r} — use a slug: "
                + ", ".join(row["slug"] for row in exact),
                reason="invalid_specialty",
                details={"candidates": [row["slug"] for row in exact]},
            )
        tokens = _tokens(text, _SPEC_STOP)
        matches = [
            row
            for row in rows
            if _token_match(tokens, f"{row['slug']} {row['name']}")
        ]
        if len(matches) == 1:
            return matches[0]
        available = [row["slug"] for row in rows]
        if not matches:
            raise HospitalError(
                f"Unknown NHS specialty {text!r}. Available slugs: "
                + ", ".join(available),
                reason="invalid_specialty",
                details={"available": available},
            )
        raise HospitalError(
            f"Ambiguous NHS specialty {text!r} matches: "
            + ", ".join(row["slug"] for row in matches)
            + ". Use a slug.",
            reason="invalid_specialty",
            details={"candidates": [row["slug"] for row in matches]},
        )

    def _match_trusts(
        self, text: str, rows: list[dict[str, Any]], limit: int
    ) -> list[dict[str, Any]]:
        wanted = text.casefold()
        exact = [
            row
            for row in rows
            if wanted
            in {
                row["slug"].casefold(),
                row["name"].casefold(),
                (row.get("ods_code") or "").casefold(),
                (row.get("postcode") or "").casefold(),
            }
        ]
        if exact:
            return exact[:limit]
        tokens = _tokens(text, _TRUST_STOP)
        matches: list[dict[str, Any]] = []
        for row in rows:
            haystack = " ".join(
                str(row.get(field) or "")
                for field in ("name", "slug", "city", "postcode", "ods_code")
            )
            if _token_match(tokens, haystack):
                matches.append(row)
                if len(matches) >= limit:
                    break
        return matches

    def _resolve_trust(
        self, value: Any, rows: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        text = _clean(value)
        if not text:
            raise HospitalError(
                "trust must not be empty.", reason="invalid_arguments"
            )
        if rows is None:
            rows, _meta = self.nhs_trusts()
        matches = self._match_trusts(text, rows, 10)
        if not matches:
            raise HospitalError(
                f"Unknown NHS trust {text!r}. Use a trust name, slug or ODS code "
                f"(directory: {NHS_BASE}/trusts).",
                reason="not_found",
            )
        if len(matches) > 1:
            candidates = [
                {"slug": row["slug"], "name": row["name"]} for row in matches[:10]
            ]
            raise HospitalError(
                f"Ambiguous NHS trust {text!r} matches: "
                + ", ".join(item["slug"] for item in candidates)
                + ". Use the trust slug.",
                reason="ambiguous_trust",
                details={"candidates": candidates},
            )
        return matches[0]

    def nhs_wait(
        self, trust_slug: str, specialty_slug: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        payload = self._nhs_get(
            "/wait",
            {"trust": trust_slug, "specialty": specialty_slug},
            "NHS wait",
        )
        self._raise_nhs_error(payload, "NHS wait")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise HospitalError(
                "NHS wait: source returned no data object — treated as unavailable.",
                reason="source_unavailable",
            )
        trust = data.get("trust")
        specialty = data.get("specialty")
        if not isinstance(trust, dict) or not isinstance(specialty, dict):
            raise HospitalError(
                "NHS wait: response omitted trust or specialty — treated as "
                "unavailable.",
                reason="source_unavailable",
            )
        if "wait" not in data:
            raise HospitalError(
                "NHS wait: response omitted the wait field — treated as unavailable.",
                reason="source_unavailable",
            )
        wait = data.get("wait")
        if wait is None:
            raise HospitalError(
                f"No RTT wait data published for {trust_slug} / {specialty_slug}.",
                reason="not_found",
                details={"nhs_code": "no_data"},
            )
        if not isinstance(wait, dict):
            raise HospitalError(
                "NHS wait: response wait was not an object — treated as unavailable.",
                reason="source_unavailable",
            )
        row = normalize_nhs_wait(trust, specialty, wait, payload)
        if row is None:
            raise HospitalError(
                "NHS wait: response omitted the trust name — treated as unavailable.",
                reason="source_unavailable",
            )
        return row, payload

    def nhs_national(
        self, specialty: dict[str, Any], limit: int
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        slug = specialty["slug"]
        payload = self._nhs_get(
            f"/national/{urllib.parse.quote(slug, safe='')}",
            {"limit": limit, "sort": "wait"},
            "NHS national waits",
        )
        self._raise_nhs_error(payload, "NHS national waits")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise HospitalError(
                "NHS national waits: source returned no data object — treated as "
                "unavailable.",
                reason="source_unavailable",
            )
        ranking = data.get("ranking")
        if not isinstance(ranking, list):
            raise HospitalError(
                "NHS national waits: response omitted the ranking list — treated "
                "as unavailable.",
                reason="source_unavailable",
            )
        spec = data.get("specialty")
        spec_name = (
            _clean(spec.get("name")) if isinstance(spec, dict) else None
        ) or specialty.get("name")
        rows = [
            normalized
            for normalized in (
                normalize_nhs_ranking(item, spec_name, payload)
                for item in ranking
                if isinstance(item, dict)
            )
            if normalized is not None
        ]
        raw_stats = data.get("stats")
        stats = None
        if isinstance(raw_stats, dict):
            stats = {
                "trust_count": _int_or_none(raw_stats.get("trustCount")),
                "total_waiting": _int_or_none(raw_stats.get("totalWaiting")),
                "median_wait_weeks": _num(raw_stats.get("medianWaitWeeks")),
                "pct_within_18_weeks": _num(raw_stats.get("pctWithin18Weeks")),
            }
        payload_meta = payload.get("meta")
        methodology = (
            _clean(payload_meta.get("methodologyNote"))
            if isinstance(payload_meta, dict)
            else None
        )
        meta = {
            "stats": stats,
            "methodology_note": methodology,
            "last_updated": _clean(payload.get("lastUpdated")),
            "specialty_info": {
                "code": specialty.get("code"),
                "slug": specialty.get("slug"),
                "name": spec_name or specialty.get("name"),
            },
        }
        return rows, meta

    # -- public: status -------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "hospital-compare",
            "version": VERSION,
            "keyless": True,
            "verified_on": VERIFIED_ON,
            "sources": {
                "cms": {
                    "name": f"CMS Provider Data API — {CMS_DATASET_NAME}",
                    "dataset_id": CMS_DATASET_ID,
                    "endpoint": CMS_QUERY_BASE,
                    "dataset_url": CMS_DATASET_URL,
                    "metadata_url": CMS_META_URL,
                    "method": "GET",
                    "auth": "none",
                    "verified_on": VERIFIED_ON,
                    "dataset_modified": CMS_DATASET_MODIFIED,
                    "dataset_issued": CMS_DATASET_ISSUED,
                    "hospitals_observed": CMS_HOSPITALS_OBSERVED,
                    "filters": "conditions[i][property] with operator '=' or 'contains' on state, facility_name, citytown and facility_id",
                    "status": "live-verified",
                    "third_party": False,
                    "notes": [
                        "Live verification on 2027-01-02: dataset xubh-q36u returned count 5435; state '=' and facility_name/citytown 'contains' plus facility_id '=' filters worked.",
                        "Dataset metadata (metastore) reported modified 2026-10-26 and issued 2025-01-08.",
                        "Overall rating is 1-5 or absent; better/no-different/worse values are counts of quality measures, not rates.",
                    ],
                },
                "nhs_waits": {
                    "name": "HospitalWaits Public API v1 — NHS England RTT (third party)",
                    "endpoint": NHS_BASE,
                    "docs": NHS_DOCS,
                    "openapi": NHS_OPENAPI,
                    "method": "GET",
                    "auth": "none",
                    "third_party": True,
                    "publisher": "Doctor Data Ltd (hospitalwaits.co.uk) — not affiliated with the NHS",
                    "terms": NHS_TERMS,
                    "verified_on": VERIFIED_ON,
                    "last_updated_observed": NHS_DATA_LAST_UPDATED,
                    "specialties_observed": NHS_SPECIALTIES_OBSERVED,
                    "trusts_observed": NHS_TRUSTS_OBSERVED,
                    "endpoints": {
                        "specialties": f"{NHS_BASE}/specialties",
                        "trusts": f"{NHS_BASE}/trusts?limit=100&offset=0",
                        "wait": f"{NHS_BASE}/wait?trust=SLUG&specialty=SLUG",
                        "national": f"{NHS_BASE}/national/SPECIALTY?limit=25&sort=wait",
                        "diagnostic": f"{NHS_BASE}/diagnostic?trust=SLUG&procedure=DM01_01",
                        "ae": f"{NHS_BASE}/ae",
                    },
                    "enabled": self._nhs_enabled(),
                    "license": dict(NHS_LICENSE),
                    "status": "live-verified (third-party; keyless)",
                    "data_note": (
                        "NHS England RTT monthly statistics through October 2026 "
                        "(lastUpdated 2026-10-31, verified 2027-01-02) — "
                        "historic waiting-list medians, not live queue times. "
                        "A&E data is monthly statistics, never live waits."
                    ),
                    "notes": [
                        "Live checks on 2027-01-02: /specialties returned 18 entries; /trusts reported total 574; /wait and /national/{specialty} returned data through 2026-10-31.",
                        "This is a free keyless third-party API built on OGL v3.0 NHS England statistics; the compilation, rankings and derived figures are © Doctor Data Ltd and are not OGL.",
                        "A&E and DM01 responses are monthly statistics; hospital_waits exposes RTT medians only.",
                        "Responses are envelope-checked and rejected with source_unavailable if the source is unrecognized or unavailable.",
                    ],
                },
                "ontario_health": {
                    "name": "Ontario Health — Time Spent in Emergency Departments",
                    "url": ONTARIO_URL,
                    "scraped": False,
                    "note": (
                        "Reporting web page; no clean public JSON API found. Link "
                        "only — the plugin does not scrape it and its data is not "
                        "included in results."
                    ),
                },
                "price_transparency": {
                    "name": "CMS Hospital Price Transparency",
                    "url": PRICE_TRANSPARENCY_URL,
                    "fetched": False,
                    "note": (
                        "Machine-readable price-transparency files are per-hospital "
                        "and very large; no clean API — link only, not queried or "
                        "parsed by this plugin."
                    ),
                },
            },
            "limits": {
                "search_limit_max": MAX_SEARCH_LIMIT,
                "default_search_limit": DEFAULT_SEARCH_LIMIT,
                "waits_limit_max": MAX_WAITS_LIMIT,
                "query_max_chars": MAX_QUERY_CHARS,
                "response_bytes_max": MAX_BODY_BYTES,
            },
            "settings": {
                "request_timeout_seconds": self._timeout(),
                "cache_ttl_seconds": float(self._cache_ttl()),
                "nhs_enabled": self._nhs_enabled(),
            },
            "timeout_seconds": self._timeout(),
            "cache_ttl_seconds": self._cache_ttl(),
            "disclaimers": [
                "Not medical advice. In an emergency call 911 (US) or 999 (UK); for urgent NHS advice call 111.",
                CMS_DISCLAIMER,
                "CMS overall ratings are not a ranking and should not be the sole basis for choosing a hospital; group counts are counts of measures, not rates.",
                "NHS waiting times come from a third-party free API (HospitalWaits / Doctor Data Ltd, not affiliated with the NHS) built on monthly NHS England RTT statistics — historic medians, not live queue times.",
                "NHS A&E data is monthly statistics, not live queue times; never use it to advise on an emergency.",
                "Ontario Health and CMS price transparency are link-only notes; no scraping or price files are fetched.",
            ],
            "notes": [
                "Production transport is stdlib urllib only: HTTPS GET, per-request timeout, descriptive User-Agent, urlencode and a 4 MiB response cap.",
                "In-process cache honours cache_ttl_seconds (default 300, 0 disables); NHS trust/specialty directories cache for at least 1 hour when caching is enabled.",
                "No API keys, telemetry, subprocesses or local files; calls contact only data.cms.gov and hospitalwaits.co.uk.",
                "NHS endpoints are third-party and may change; hospital_waits validates response shapes and returns a ToolError when the source is unavailable or not recognized.",
            ],
        }

    # -- public: CMS search / detail -----------------------------------------

    def search(
        self,
        query: Any = None,
        *,
        state: Any = None,
        limit: Any = None,
    ) -> dict[str, Any]:
        text = _clean(query)
        if text and len(text) > MAX_QUERY_CHARS:
            raise HospitalError(
                f"Search query is too long (max {MAX_QUERY_CHARS} characters).",
                reason="invalid_query",
            )
        state_code = _normalize_state(state)
        if not text and not state_code:
            raise HospitalError(
                "Provide a name/city query or a two-letter state code to search "
                "CMS hospitals.",
                reason="invalid_query",
            )
        limit_n = self._limit(limit, DEFAULT_SEARCH_LIMIT, MAX_SEARCH_LIMIT)
        results_by_id: dict[str, dict[str, Any]] = {}
        errors: list[HospitalError] = []
        total_matches: int | None = None

        if not text:
            rows, count = self._cms_query(
                [("state", "=", state_code)], limit_n  # type: ignore[list-item]
            )
            total_matches = count
            for row in rows:
                normalized = normalize_cms_search(row)
                if normalized is not None:
                    results_by_id[normalized["provider_id"]] = normalized
        else:
            base: list[tuple[str, str, str]] = (
                [("state", "=", state_code)] if state_code else []
            )
            queries = [
                base + [("facility_name", "contains", text)],
                base + [("citytown", "contains", text)],
            ]
            for conditions in queries:
                try:
                    rows, _count = self._cms_query(conditions, limit_n)
                except HospitalError as exc:
                    errors.append(exc)
                    continue
                for row in rows:
                    normalized = normalize_cms_search(row)
                    if (
                        normalized is not None
                        and normalized["provider_id"] not in results_by_id
                    ):
                        results_by_id[normalized["provider_id"]] = normalized
            if not results_by_id and len(errors) == len(queries):
                raise errors[0]

        results = list(results_by_id.values())
        results.sort(
            key=lambda row: (
                (row.get("name") or "").casefold(),
                row.get("provider_id") or "",
            )
        )
        results = results[:limit_n]
        return {
            "ok": True,
            "query": text,
            "state": state_code,
            "limit": limit_n,
            "count": len(results),
            "total_matches": total_matches,
            "results": results,
            "partial": bool(errors),
            "errors": [str(exc) for exc in errors],
            "source": "cms",
            "dataset": _cms_dataset(),
            "attribution": CMS_ATTRIBUTION,
            "disclaimers": [
                "Not medical advice. In an emergency call 911 (US) or 999 (UK).",
                CMS_DISCLAIMER,
            ],
            "retrieved_at": iso_utc(self._clock()),
        }

    def detail(self, provider_id: Any) -> dict[str, Any]:
        pid = _normalize_provider_id(provider_id)
        rows, _count = self._cms_query([("facility_id", "=", pid)], 1)
        if not rows:
            raise HospitalError(
                f"CMS hospital {pid} was not found in {CMS_DATASET_NAME}.",
                reason="not_found",
            )
        row = rows[0]
        returned_id = _clean(row.get("facility_id"))
        if returned_id != pid:
            raise HospitalError(
                f"cms hospital detail returned facility_id {returned_id!r} for "
                f"requested {pid!r} — response rejected.",
                reason="bad_upstream_response",
            )
        normalized = normalize_cms_detail(row)
        if normalized is None:
            raise HospitalError(
                "cms hospital detail: response was missing hospital data.",
                reason="bad_upstream_response",
            )
        return normalized

    # -- public: NHS waits ----------------------------------------------------

    def _directory_row(self, trust: dict[str, Any]) -> dict[str, Any]:
        return {
            "trust": trust["name"],
            "specialty": None,
            "wait_weeks": None,
            "patients_waiting": None,
            "period": None,
            "source": "HospitalWaits trust directory (no wait data; specialty omitted)",
        }

    def waits(
        self,
        trust: Any = None,
        *,
        query: Any = None,
        specialty: Any = None,
        limit: Any = None,
    ) -> dict[str, Any]:
        if not self._nhs_enabled():
            raise HospitalError(
                "NHS waiting-time source is disabled (nhs_enabled=false); no "
                "HospitalWaits request was made.",
                reason="nhs_disabled",
            )
        trust_text = _clean(trust)
        query_text = _clean(query)
        specialty_text = _clean(specialty)
        if trust_text and query_text:
            raise HospitalError(
                "Use trust or query, not both.",
                reason="invalid_arguments",
            )
        if query_text and len(query_text) > MAX_QUERY_CHARS:
            raise HospitalError(
                f"Trust query is too long (max {MAX_QUERY_CHARS} characters).",
                reason="invalid_query",
            )
        limit_n = self._limit(limit, MAX_WAITS_LIMIT, MAX_WAITS_LIMIT)

        if not specialty_text:
            directory_meta: dict[str, Any] = {}
            if not trust_text and not query_text:
                raise HospitalError(
                    "Provide a specialty (RTT waits) or a trust/query (trust "
                    "directory lookup without wait data).",
                    reason="invalid_query",
                )
            if trust_text:
                directory, directory_meta = self.nhs_trusts()
                trust_row = self._resolve_trust(trust_text, directory)
                rows = [self._directory_row(trust_row)]
                mode = "directory"
            else:
                directory, directory_meta = self.nhs_trusts()
                matches = self._match_trusts(query_text or "", directory, limit_n)
                if not matches:
                    raise HospitalError(
                        f"No NHS trust matched {query_text!r}.",
                        reason="not_found",
                    )
                rows = [self._directory_row(item) for item in matches]
                mode = "directory"
            return {
                "ok": True,
                "mode": mode,
                "specialty": None,
                "limit": limit_n,
                "count": len(rows),
                "results": rows,
                "partial": False,
                "errors": [],
                "source": "nhs_waits_directory",
                "attribution": NHS_ATTRIBUTION,
                "license": dict(NHS_LICENSE),
                "last_updated": directory_meta.get("last_updated"),
                "disclaimers": list(NHS_DISCLAIMERS),
                "note": (
                    "specialty omitted — these are trust-directory matches only; "
                    "no wait data was returned."
                ),
                "retrieved_at": iso_utc(self._clock()),
            }

        spec = self._resolve_specialty(specialty_text)
        spec_info = {
            "code": spec.get("code"),
            "slug": spec.get("slug"),
            "name": spec.get("name"),
        }

        if trust_text:
            trust_row = self._resolve_trust(trust_text)
            row, payload = self.nhs_wait(trust_row["slug"], spec["slug"])
            last_updated = _clean(payload.get("lastUpdated"))
            return {
                "ok": True,
                "mode": "trust",
                "specialty": spec_info,
                "trust": {
                    "slug": trust_row["slug"],
                    "name": trust_row["name"],
                    "ods_code": trust_row.get("ods_code"),
                },
                "limit": limit_n,
                "count": 1,
                "results": [row],
                "partial": False,
                "errors": [],
                "source": "nhs_waits",
                "attribution": NHS_ATTRIBUTION,
                "license": dict(NHS_LICENSE),
                "last_updated": last_updated,
                "data_note": _nhs_dataset_note(last_updated),
                "disclaimers": list(NHS_DISCLAIMERS),
                "retrieved_at": iso_utc(self._clock()),
            }

        if query_text:
            directory, _meta = self.nhs_trusts()
            matches = self._match_trusts(query_text, directory, limit_n)
            if not matches:
                raise HospitalError(
                    f"No NHS trust matched {query_text!r}.",
                    reason="not_found",
                )
            rows: list[dict[str, Any]] = []
            errors: list[str] = []
            hard_error: HospitalError | None = None
            last_updated = None
            for item in matches:
                try:
                    row, payload = self.nhs_wait(item["slug"], spec["slug"])
                except HospitalError as exc:
                    errors.append(f"{item['slug']}: {exc}")
                    if exc.reason == "source_unavailable":
                        hard_error = exc
                    continue
                rows.append(row)
                last_updated = _clean(payload.get("lastUpdated")) or last_updated
            if not rows:
                if hard_error is not None:
                    raise hard_error
                raise HospitalError(
                    f"No RTT wait data published for trusts matching {query_text!r} "
                    f"in {spec['slug']}.",
                    reason="not_found",
                    details={"errors": errors},
                )
            rows.sort(
                key=lambda row: (
                    row["wait_weeks"] is None,
                    float(row["wait_weeks"]) if row["wait_weeks"] is not None else 0,
                    row["trust"].casefold(),
                )
            )
            rows = rows[:limit_n]
            return {
                "ok": True,
                "mode": "query",
                "specialty": spec_info,
                "limit": limit_n,
                "count": len(rows),
                "results": rows,
                "partial": bool(errors),
                "errors": errors,
                "source": "nhs_waits",
                "attribution": NHS_ATTRIBUTION,
                "license": dict(NHS_LICENSE),
                "last_updated": last_updated,
                "data_note": _nhs_dataset_note(last_updated),
                "disclaimers": list(NHS_DISCLAIMERS),
                "retrieved_at": iso_utc(self._clock()),
            }

        rows, meta = self.nhs_national(spec, limit_n)
        spec_info = meta.get("specialty_info") or spec_info
        last_updated = meta.get("last_updated")
        result: dict[str, Any] = {
            "ok": True,
            "mode": "national",
            "specialty": spec_info,
            "limit": limit_n,
            "count": len(rows),
            "results": rows,
            "partial": False,
            "errors": [],
            "source": "nhs_waits",
            "attribution": NHS_ATTRIBUTION,
            "license": dict(NHS_LICENSE),
            "last_updated": last_updated,
            "data_note": _nhs_dataset_note(last_updated),
            "disclaimers": list(NHS_DISCLAIMERS),
            "retrieved_at": iso_utc(self._clock()),
        }
        if meta.get("stats") is not None:
            result["stats"] = meta["stats"]
        if meta.get("methodology_note"):
            result["methodology_note"] = meta["methodology_note"]
        if not rows:
            result["note"] = (
                "The source returned no ranked trusts for this specialty."
            )
        return result
