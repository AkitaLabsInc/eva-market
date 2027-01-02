"""Global news discovery through the keyless GDELT DOC 2.0 API (gdelt-desk plugin).

Endpoint live-verified on 2027-01-02:

- ``https://api.gdeltproject.org/api/v2/doc/doc`` with
  ``query=&mode=artlist&format=json&maxrecords=&timespan=&sort=hybridrel`` returned
  ``{"articles": [{url, url_mobile, title, seendate, socialimage, domain, language,
  sourcecountry}, ...]}``.

GDELT asks for at most one request every 5 seconds and answers HTTP 429 with a
"Please limit requests to one every 5 seconds" message when called faster; that is
surfaced as a ``rate_limited`` ToolError. The GEO 2.0 endpoint
(``https://api.gdeltproject.org/api/v2/geo/geo``) returned HTTP 404 on 2027-01-02 and
is intentionally not implemented.

Queries are read-only HTTPS GETs with stdlib ``urllib``, timeouts, ``urlencode`` and a
descriptive User-Agent. Tool arguments never carry URLs or credentials. No API key,
cache, database, telemetry or subprocesses.
"""
from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "EvaGdeltDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 4 * 1024 * 1024
VERIFIED_AT = "2027-01-02"
DOC_ENDPOINT = "https://api.gdeltproject.org/api/v2/doc/doc"
GEO_ENDPOINT = "https://api.gdeltproject.org/api/v2/geo/geo"
DEFAULT_TIMESPAN = "24h"
ALLOWED_TIMESPANS = ("15min", "1h", "24h", "7d")
DEFAULT_SORT = "hybridrel"
ALLOWED_SORTS = ("hybridrel", "datedesc")
DEFAULT_MAXRECORDS = 20
MAX_MAXRECORDS = 50
MAX_QUERY_LENGTH = 1000
MAX_TITLE_LENGTH = 300

DEFAULTS: dict[str, Any] = {"request_timeout_seconds": 15}

CAVEATS = [
    "GDELT is a public news index, not a fact-checker: titles, outlet country, language and theme metadata are GDELT's own classifications — verify claims against the linked article and independent sources.",
    "Duplicates, syndicated copies, paywalls, machine translations and sensational coverage are possible; links may be unreachable or change after indexing.",
    "seendate is GDELT's first-seen UTC timestamp, not necessarily the article's publication time.",
    "Results are capped by maxrecords and ordered by the selected sort (hybridrel is GDELT's relevance/popularity blend; datedesc is newest first); many matching articles are omitted.",
    "GDELT asks for at most one request every 5 seconds; faster calls get HTTP 429, surfaced as a ToolError with reason rate_limited. Wait at least 5 seconds before retrying.",
    "No cache or background polling: each search is a live GDELT query and availability depends on the upstream service.",
]

QUERY_SYNTAX: dict[str, str] = {
    "phrase": '"climate change" — wrap an exact phrase in double quotes.',
    "or_block": "(earthquake OR flood) — capitalized OR inside parentheses; OR blocks cannot be nested.",
    "exclude": "-term or -domain:example.com — prefix a term/operator with a minus sign to exclude it.",
    "country": "sourcecountry:CAN — restrict to outlets GDELT associates with a country (a 3-letter code is appended by the plugin's country parameter).",
    "theme": "theme:ENV_CLIMATECHANGE — match a GDELT GKG theme code.",
    "language": "sourcelang:english — restrict to coverage originally published in a language (name or 3-letter code).",
    "domain": "domain:cnn.com — restrict to a domain (domainis:un.org for an exact domain match).",
    "tone": "tone>5 or tone<-5 — filter by GDELT tone score.",
    "operators": "Operators belong inside the query string separated by spaces, not as separate URL parameters.",
    "example": '"climate change" sourcecountry:CAN theme:ENV_CLIMATECHANGE',
}

Fetcher = Callable[[str, dict[str, str]], Any]


class GdeltError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _clean_title(value: Any, *, max_length: int = MAX_TITLE_LENGTH) -> str | None:
    """Strip HTML tags/entities, collapse whitespace and cap the title length."""
    if value is None:
        return None
    text = re.sub(r"<[^>]*>", " ", str(value))
    text = html.unescape(text)
    text = " ".join(text.split())
    if not text:
        return None
    if len(text) > max_length:
        text = text[: max_length - 1].rstrip() + "…"
    return text


def _valid_http_url(value: Any) -> str | None:
    text = _clean(value)
    if not text or any(ord(ch) <= 32 for ch in text):
        return None
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    return text


def _normalize_seendate(value: Any) -> str | None:
    """Normalize GDELT's compact UTC stamp (20270102T080000Z) to ISO 8601."""
    text = _clean(value)
    if not text:
        return None
    compact = text.upper()
    if len(compact) == 16 and compact.endswith("Z"):
        try:
            parsed = datetime.strptime(compact, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
            return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
    return text


def _normalize_article(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    url = _valid_http_url(raw.get("url"))
    if not url:
        return None
    domain = _clean(raw.get("domain"))
    if domain:
        domain = domain.lower()
    else:
        domain = (urllib.parse.urlsplit(url).hostname or "").lower() or None
    item: dict[str, Any] = {
        "title": _clean_title(raw.get("title")) or "(untitled)",
        "url": url,
        "domain": domain,
        "seendate": _normalize_seendate(raw.get("seendate")),
        "language": _clean(raw.get("language")),
        "sourcecountry": _clean(raw.get("sourcecountry")),
    }
    socialimage = _valid_http_url(raw.get("socialimage"))
    if socialimage:
        item["socialimage"] = socialimage
    return item


def _http_error_detail(exc: BaseException) -> str:
    try:
        raw = exc.read(400)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - best-effort error detail
        return ""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    return (_clean_title(raw) or "")[:200]


class GdeltStore:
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
            except Exception:
                continue
            if value is not None:
                out[key] = value
        return out

    def _setting(self, key: str) -> Any:
        return self._settings.get(key, DEFAULTS[key])

    def _timeout(self) -> float:
        value = self._setting("request_timeout_seconds")
        try:
            if isinstance(value, bool):
                raise ValueError
            number = int(value)
        except (TypeError, ValueError):
            number = 15
        return float(max(1, min(number, 120)))

    # -- HTTP -----------------------------------------------------------------

    def _fetch_json(self, source: str, url: str, *, allow_empty: bool = False) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, headers)
            except GdeltError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise GdeltError(
                    f"{source}: request failed ({type(exc).__name__}).", reason="network"
                ) from exc
            if isinstance(payload, (bytes, bytearray, str)):
                text = (
                    payload.decode("utf-8", "replace")
                    if isinstance(payload, (bytes, bytearray))
                    else payload
                )
                if not text.strip():
                    if allow_empty:
                        return None
                    raise GdeltError(f"{source}: empty response.", reason="bad_upstream_response")
                try:
                    return json.loads(text)
                except (ValueError, TypeError) as exc:
                    raise GdeltError(
                        f"{source}: response was not valid JSON.", reason="bad_upstream_response"
                    ) from exc
            return payload
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise GdeltError(f"{source}: response too large.", reason="too_large")
                text = body.decode("utf-8", "replace")
                if not text.strip():
                    if allow_empty:
                        return None
                    raise GdeltError(f"{source}: empty response.", reason="bad_upstream_response")
                return json.loads(text)
        except GdeltError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(getattr(exc, "code", 0) or 0)
            if code == 429:
                raise GdeltError(
                    "GDELT DOC API: rate limited (HTTP 429) — GDELT asks for at most one "
                    "request every 5 seconds; wait at least 5 seconds before retrying.",
                    reason="rate_limited",
                ) from exc
            detail = _http_error_detail(exc)
            message = f"{source}: HTTP {code}."
            if detail:
                message += f" {detail}"
            raise GdeltError(message, reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise GdeltError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise GdeltError(
                f"{source}: response was not valid JSON.", reason="bad_upstream_response"
            ) from exc

    # -- search ---------------------------------------------------------------

    def _validate_query(self, query: Any) -> str:
        if query is None:
            raise GdeltError("query is required.", reason="invalid_query")
        text = str(query).strip()
        if not text:
            raise GdeltError("query is required and must not be blank.", reason="invalid_query")
        if len(text) > MAX_QUERY_LENGTH:
            raise GdeltError(
                f"query must be at most {MAX_QUERY_LENGTH} characters.", reason="invalid_query"
            )
        if any(ord(ch) < 32 for ch in text):
            raise GdeltError("query must not contain control characters.", reason="invalid_query")
        return text

    def _validate_timespan(self, value: Any) -> str:
        text = str(value if value is not None else DEFAULT_TIMESPAN).strip().lower()
        if not text:
            text = DEFAULT_TIMESPAN
        if text not in ALLOWED_TIMESPANS:
            raise GdeltError(
                f"timespan must be one of: {', '.join(ALLOWED_TIMESPANS)}.", reason="invalid_timespan"
            )
        return text

    def _validate_sort(self, value: Any) -> str:
        text = str(value if value is not None else DEFAULT_SORT).strip().lower()
        if not text:
            text = DEFAULT_SORT
        if text not in ALLOWED_SORTS:
            raise GdeltError(
                f"sort must be one of: {', '.join(ALLOWED_SORTS)}.", reason="invalid_sort"
            )
        return text

    def _validate_maxrecords(self, value: Any) -> int:
        if value is None or value == "":
            return DEFAULT_MAXRECORDS
        if isinstance(value, bool):
            raise GdeltError("maxrecords must be an integer.", reason="invalid_maxrecords")
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise GdeltError("maxrecords must be an integer.", reason="invalid_maxrecords") from exc
        # Local cap: never request more than 50 records even if a caller skips the schema.
        return max(1, min(number, MAX_MAXRECORDS))

    def _validate_country(self, value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        if not re.fullmatch(r"[A-Za-z]{3}", text):
            raise GdeltError(
                "country must be a 3-letter sourcecountry code such as CAN.", reason="invalid_country"
            )
        return text.upper()

    def search(
        self,
        query: Any,
        *,
        timespan: Any = DEFAULT_TIMESPAN,
        maxrecords: Any = DEFAULT_MAXRECORDS,
        sort: Any = DEFAULT_SORT,
        country: Any = None,
    ) -> dict[str, Any]:
        text = self._validate_query(query)
        span = self._validate_timespan(timespan)
        order = self._validate_sort(sort)
        limit = self._validate_maxrecords(maxrecords)
        code = self._validate_country(country)
        effective_query = f"{text} sourcecountry:{code}" if code else text
        params = {
            "query": effective_query,
            "mode": "artlist",
            "format": "json",
            "maxrecords": str(limit),
            "timespan": span,
            "sort": order,
        }
        url = f"{DOC_ENDPOINT}?{urllib.parse.urlencode(params)}"
        source = "GDELT DOC API"
        payload = self._fetch_json(source, url, allow_empty=True)

        empty_body = False
        if payload is None:
            raw_articles: list[Any] = []
            empty_body = True
        elif isinstance(payload, dict):
            if isinstance(payload.get("articles"), list):
                raw_articles = payload["articles"]
            elif payload.get("error") or payload.get("message"):
                message = _clean_title(payload.get("error") or payload.get("message")) or "upstream error"
                raise GdeltError(f"{source}: {message}.", reason="upstream_error")
            else:
                raise GdeltError(
                    f"{source}: unexpected response (missing articles list).",
                    reason="bad_upstream_response",
                )
        else:
            raise GdeltError(
                f"{source}: unexpected response (expected a JSON object).",
                reason="bad_upstream_response",
            )

        articles: list[dict[str, Any]] = []
        seen: set[str] = set()
        skipped = 0
        duplicates = 0
        for raw in raw_articles:
            item = _normalize_article(raw)
            if item is None:
                skipped += 1
                continue
            if item["url"] in seen:
                duplicates += 1
                continue
            seen.add(item["url"])
            articles.append(item)
        articles = articles[:limit]

        now_ts = float(self._clock())
        if articles:
            note = (
                "GDELT DOC 2.0 artlist results, normalized and deduplicated by URL. "
                "Titles have HTML stripped and are capped at 300 characters; seendate is "
                "normalized to ISO 8601 UTC when parseable. Public news index — not "
                "fact-checked."
            )
        elif empty_body:
            note = (
                "GDELT returned an empty response body, treated as no matching articles for "
                "this query/window. Public news index — not fact-checked."
            )
        else:
            note = (
                "No matching articles returned for this query/window. An empty result is "
                "not evidence that no coverage exists. Public news index — not fact-checked."
            )
        return {
            "ok": True,
            "fetched_at": iso_utc(now_ts),
            "source": "GDELT DOC 2.0 API",
            "query": text,
            "effective_query": effective_query,
            "country": code,
            "timespan": span,
            "maxrecords": limit,
            "sort": order,
            "retrieved": len(raw_articles),
            "skipped": skipped,
            "duplicates": duplicates,
            "count": len(articles),
            "articles": articles,
            "source_url": url,
            "note": note,
            "caveats": list(CAVEATS),
            "empty_body": empty_body,
        }

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "gdelt-desk",
            "version": VERSION,
            "checked_at": iso_utc(self._clock()),
            "source": "GDELT DOC 2.0 API",
            "verified": True,
            "verified_at": VERIFIED_AT,
            "endpoint": DOC_ENDPOINT,
            "verification": (
                "GET https://api.gdeltproject.org/api/v2/doc/doc?query=earthquake&mode=artlist"
                "&format=json&maxrecords=3&timespan=24H&sort=hybridrel returned HTTP 200 JSON "
                "on 2027-01-02 with {\"articles\": [{url, url_mobile, title, seendate, "
                "socialimage, domain, language, sourcecountry}, ...]}. Subsequent rapid calls "
                "returned HTTP 429 ('Please limit requests to one every 5 seconds'). A filtered "
                "country/timespan probe could not be completed on 2027-01-02 because of that "
                "rate limit; operator syntax follows GDELT's published documentation."
            ),
            "query_syntax": dict(QUERY_SYNTAX),
            "timespans": list(ALLOWED_TIMESPANS),
            "default_timespan": DEFAULT_TIMESPAN,
            "sorts": list(ALLOWED_SORTS),
            "default_sort": DEFAULT_SORT,
            "maxrecords": {"default": DEFAULT_MAXRECORDS, "max": MAX_MAXRECORDS},
            "country_param": (
                "Optional 3-letter code; appended to the query as ' sourcecountry:CODE' "
                "(e.g. CAN). Not validated against GDELT's country list."
            ),
            "rate_limit": (
                "GDELT asks for at most one request every 5 seconds. HTTP 429 is returned as "
                "a ToolError with reason rate_limited; wait at least 5 seconds and retry."
            ),
            "geo_api": {
                "available": False,
                "endpoint": GEO_ENDPOINT,
                "note": (
                    "GET https://api.gdeltproject.org/api/v2/geo/geo returned HTTP 404 on "
                    "2027-01-02, so gdelt_geo is intentionally omitted; only DOC 2.0 search "
                    "is implemented."
                ),
            },
            "timeout_seconds": self._timeout(),
            "settings": {"request_timeout_seconds": self._timeout()},
            "settings_errors": [],
            "caveats": list(CAVEATS),
            "notes": [
                "No network request is made by gdelt_status; gdelt_search fetches live from the GDELT DOC 2.0 endpoint only.",
                "Read-only HTTPS GET with stdlib urllib, timeout, urlencode and a descriptive User-Agent. No API keys, cache, database, telemetry, subprocesses or background polling.",
                "Always passes mode=artlist, format=json, timespan (default 24h), sort (default hybridrel) and maxrecords (default 20, capped at 50) explicitly.",
            ],
        }
