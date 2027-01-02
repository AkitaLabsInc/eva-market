"""Core service for the wiki-desk plugin.

Wikipedia/Wikimedia public knowledge over fixed HTTPS endpoints using only the
Python standard library: article summaries, search, on-this-day events and random
page summaries. Keyless and read-only, with a descriptive User-Agent, a
per-request timeout and a response size cap. Text is CC BY-SA 4.0 — quote the
source URL; Wikipedia is a tertiary source.
"""

from __future__ import annotations

import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from datetime import date, datetime, timezone
from typing import Any

from hermes_sdk import Services

DEFAULT_LANGUAGE = "en"
DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 4 * 1024 * 1024
USER_AGENT = "EvaWikiDesk/0.1 (contact@example.invalid)"

MAX_TITLE_CHARS = 300
MAX_QUERY_CHARS = 300
DEFAULT_SEARCH_LIMIT = 10
MIN_SEARCH_LIMIT = 1
MAX_SEARCH_LIMIT = 20

COMMON_LANGUAGES = ("en", "fr", "es", "de", "pt", "nl", "ht")
LANGUAGE_PATTERN = r"^[a-z-]{2,12}$"

WIKIPEDIA_SUFFIX = ".wikipedia.org"
WIKIMEDIA_API_HOST = "api.wikimedia.org"

SUMMARY_URL = "https://{lang}.wikipedia.org/api/rest_v1/page/summary/{title}"
SEARCH_REST_URL = "https://{lang}.wikipedia.org/w/rest.php/v1/search/page?{query}"
SEARCH_MEDIAWIKI_URL = "https://{lang}.wikipedia.org/w/api.php?{query}"
ONTHISDAY_PRIMARY_URL = (
    "https://api.wikimedia.org/feed/v1/wikipedia/{lang}/onthisday/events/{mm}/{dd}"
)
ONTHISDAY_FALLBACK_URL = (
    "https://{lang}.wikipedia.org/api/rest_v1/feed/onthisday/events/{mm}/{dd}"
)
RANDOM_URL = "https://{lang}.wikipedia.org/api/rest_v1/page/random/summary"

_LANG_RE = re.compile(LANGUAGE_PATTERN)
_TAG_RE = re.compile(r"<[^>]+>")
_DAYS_IN_MONTH = (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)

LICENSE = "CC BY-SA 4.0"
LICENSE_URL = "https://creativecommons.org/licenses/by-sa/4.0/"
ATTRIBUTION_NOTE = (
    "Wikipedia text is available under CC BY-SA 4.0; quote the source URL when "
    "reusing it. Wikipedia is a tertiary source — verify important claims against "
    "primary sources."
)
DISAMBIGUATION_NOTE = (
    "Disambiguation page: this title refers to several topics. Use wiki_search to "
    "choose a specific article before relying on the extract."
)
VERIFIED_ON = "2027-01-02"


class WikiError(RuntimeError):
    """One Wikipedia/Wikimedia request that could not be answered."""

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


def _setting_str(services: Services, key: str, default: str = "") -> str:
    value = _setting(services, key, default)
    return str(value).strip() if value is not None else str(default).strip()


def _timeout(services: Services) -> int:
    raw = _setting(services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_SECONDS
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value))


# ── helpers ───────────────────────────────────────────────────────────────────


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _strip_html(value: Any) -> str:
    return _clean_text(html.unescape(_TAG_RE.sub("", str(value or ""))))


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


def _safe_https_url(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text or len(text) > 1200:
        return None
    if not text.lower().startswith("https://"):
        return None
    return text


def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


def _quote_title(title: str) -> str:
    return urllib.parse.quote(title.replace(" ", "_"), safe="")


def _wiki_url(lang: str, title: str) -> str:
    return f"https://{lang}.wikipedia.org/wiki/{_quote_title(title)}"


def _attribution(source_url: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "license": LICENSE,
        "license_url": LICENSE_URL,
        "note": ATTRIBUTION_NOTE,
    }
    if source_url:
        data["source_url"] = source_url
    return data


def _error_message(raw: bytes) -> str:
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
        for key in ("detail", "message", "info", "error"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value, 300)
            if isinstance(value, Mapping):
                for inner in ("info", "message", "detail", "code"):
                    if value.get(inner):
                        return _clip(value[inner], 300)
        translations = data.get("messageTranslations")
        if isinstance(translations, Mapping):
            english = translations.get("en")
            if isinstance(english, str) and english.strip():
                return _clip(english, 300)
        for key in ("title", "type", "errorKey"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value, 300)
    return _clip(text, 300)


# ── validation ────────────────────────────────────────────────────────────────


def _validate_language(raw: Any) -> str:
    text = str(raw).strip() if raw is not None else ""
    if (
        not text
        or not _LANG_RE.fullmatch(text)
        or text.startswith("-")
        or text.endswith("-")
        or "--" in text
    ):
        raise WikiError(
            f"Invalid language code {text!r}; use 2-12 lowercase letters or hyphens "
            "(e.g. en, fr, es, de, pt, nl, ht).",
            reason="invalid_language",
        )
    return text


def _resolve_lang(services: Services, lang: Any) -> str:
    if lang is None:
        raw = _setting_str(services, "default_language", DEFAULT_LANGUAGE) or DEFAULT_LANGUAGE
    else:
        raw = lang
    return _validate_language(raw)


def _validate_title(title: Any) -> str:
    if not isinstance(title, str):
        raise WikiError("title must be a string.", reason="invalid_title")
    text = " ".join(title.split())
    if not text:
        raise WikiError("title must not be empty.", reason="invalid_title")
    if len(text) > MAX_TITLE_CHARS:
        raise WikiError(
            f"title must be at most {MAX_TITLE_CHARS} characters.",
            reason="invalid_title",
        )
    if any(ord(ch) < 32 for ch in text):
        raise WikiError("title contains control characters.", reason="invalid_title")
    return text


def _validate_query(query: Any) -> str:
    if not isinstance(query, str):
        raise WikiError("query must be a string.", reason="invalid_query")
    text = " ".join(query.split())
    if not text:
        raise WikiError("query must not be empty.", reason="invalid_query")
    if len(text) > MAX_QUERY_CHARS:
        raise WikiError(
            f"query must be at most {MAX_QUERY_CHARS} characters.",
            reason="invalid_query",
        )
    if any(ord(ch) < 32 for ch in text):
        raise WikiError("query contains control characters.", reason="invalid_query")
    return text


def _validate_limit(limit: Any) -> int:
    if isinstance(limit, bool):
        raise WikiError(
            f"limit must be between {MIN_SEARCH_LIMIT} and {MAX_SEARCH_LIMIT}.",
            reason="invalid_limit",
        )
    if isinstance(limit, float) and not limit.is_integer():
        raise WikiError(
            f"limit must be between {MIN_SEARCH_LIMIT} and {MAX_SEARCH_LIMIT}.",
            reason="invalid_limit",
        )
    try:
        value = int(limit)
    except (TypeError, ValueError) as exc:
        raise WikiError(
            f"limit must be between {MIN_SEARCH_LIMIT} and {MAX_SEARCH_LIMIT}.",
            reason="invalid_limit",
        ) from exc
    if value < MIN_SEARCH_LIMIT or value > MAX_SEARCH_LIMIT:
        raise WikiError(
            f"limit must be between {MIN_SEARCH_LIMIT} and {MAX_SEARCH_LIMIT}.",
            reason="invalid_limit",
        )
    return value


def _resolve_month_day(month: Any, day: Any) -> tuple[int, int, bool]:
    if month is None and day is None:
        today = _utc_today()
        return today.month, today.day, True
    if month is None or day is None:
        raise WikiError(
            "Provide both month and day, or omit both to use today's date (UTC).",
            reason="invalid_date",
        )
    for label, raw in (("month", month), ("day", day)):
        if isinstance(raw, bool):
            raise WikiError(f"{label} must be an integer.", reason="invalid_date")
        if isinstance(raw, float) and not raw.is_integer():
            raise WikiError(f"{label} must be an integer.", reason="invalid_date")
    try:
        m = int(month)
        d = int(day)
    except (TypeError, ValueError) as exc:
        raise WikiError(
            "month and day must be integers.", reason="invalid_date"
        ) from exc
    if m < 1 or m > 12:
        raise WikiError("month must be between 1 and 12.", reason="invalid_date")
    max_day = _DAYS_IN_MONTH[m - 1]
    if d < 1 or d > max_day:
        raise WikiError(
            f"day must be between 1 and {max_day} for month {m}.",
            reason="invalid_date",
        )
    return m, d, False


# ── HTTP ──────────────────────────────────────────────────────────────────────


def fetch_json(url: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> Any:
    """Send one HTTPS GET to Wikipedia/Wikimedia and return parsed JSON.

    Refuses non-HTTPS URLs and hosts outside wikipedia.org/api.wikimedia.org.
    Raises :class:`WikiError` for HTTP, network, size-cap and JSON failures.
    """
    parsed = urllib.parse.urlsplit(str(url or ""))
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username
        or parsed.password
        or not (host == WIKIMEDIA_API_HOST or host.endswith(WIKIPEDIA_SUFFIX))
    ):
        raise WikiError(
            "Refusing a request that is not HTTPS to Wikipedia/Wikimedia.",
            reason="invalid_url",
        )
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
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
        raise WikiError(
            f"Wikipedia request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise WikiError(
            f"Wikipedia request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise WikiError(
            "Wikipedia response exceeded the size cap.",
            reason="response_too_large",
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WikiError(
            "Wikipedia returned invalid JSON.", reason="invalid_response"
        ) from exc


# ── summary ───────────────────────────────────────────────────────────────────


def _summary_page_url(data: Mapping[str, Any], lang: str, title: str) -> str:
    content_urls = data.get("content_urls")
    if isinstance(content_urls, Mapping):
        desktop = content_urls.get("desktop")
        if isinstance(desktop, Mapping):
            page = _safe_https_url(desktop.get("page"))
            if page:
                host = (urllib.parse.urlsplit(page).hostname or "").lower()
                if host == f"{lang}.wikipedia.org":
                    return page
    return _wiki_url(lang, title)


def _normalize_thumbnail(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    source = _safe_https_url(value.get("source"))
    if not source:
        return None
    return {
        "source": source,
        "width": _as_int(value.get("width")),
        "height": _as_int(value.get("height")),
    }


def _normalize_summary(
    data: Mapping[str, Any], lang: str, *, include_html: bool = False
) -> dict[str, Any]:
    title = _clean_text(data.get("title"))
    if not title:
        raise WikiError(
            "Wikipedia returned a summary without a title.",
            reason="invalid_response",
        )
    page_type = _clean_text(data.get("type")) or "standard"
    url = _summary_page_url(data, lang, title)
    result: dict[str, Any] = {
        "ok": True,
        "service": "summary",
        "title": title,
        "description": _clean_text(data.get("description")) or None,
        "extract": _clean_text(data.get("extract")),
        "url": url,
        "lang": lang,
        "type": page_type,
        "pageid": _as_int(data.get("pageid")),
        "thumbnail": _normalize_thumbnail(data.get("thumbnail")),
        "attribution": _attribution(url),
    }
    if include_html:
        raw_html = data.get("extract_html")
        result["extract_html"] = raw_html if isinstance(raw_html, str) else None
    if page_type == "disambiguation":
        result["note"] = DISAMBIGUATION_NOTE
    return result


def _fetch_summary(lang: str, title: str, timeout: float) -> Mapping[str, Any]:
    url = SUMMARY_URL.format(lang=lang, title=_quote_title(title))
    try:
        data = fetch_json(url, timeout)
    except WikiError as exc:
        if exc.reason == "not_found":
            raise WikiError(
                f"Wikipedia page not found: {title!r} ({lang}).",
                reason="not_found",
                status=exc.status or 404,
            ) from exc
        raise
    if not isinstance(data, Mapping):
        raise WikiError(
            "Wikipedia returned an unexpected summary payload.",
            reason="invalid_response",
        )
    return data


def summary(
    services: Services,
    title: Any,
    lang: Any = None,
    resolve: bool = True,
    include_html: bool = False,
) -> dict[str, Any]:
    """Fetch a Wikipedia page summary, optionally resolving a missing title via search."""
    lang_code = _resolve_lang(services, lang)
    query_title = _validate_title(title)
    timeout = _timeout(services)
    resolved_from: str | None = None
    try:
        data = _fetch_summary(lang_code, query_title, timeout)
    except WikiError as exc:
        if exc.reason != "not_found" or not resolve:
            raise
        found = search(services, query_title, lang=lang_code, limit=1)
        matches = found.get("results") or []
        if not matches:
            raise WikiError(
                f"No Wikipedia page found for {query_title!r} in {lang_code} "
                "(searched for a close match).",
                reason="not_found",
                status=404,
            ) from exc
        match_title = str(matches[0]["title"])
        resolved_from = query_title
        data = _fetch_summary(lang_code, match_title, timeout)
    result = _normalize_summary(data, lang_code, include_html=include_html)
    if resolved_from is not None:
        result["resolved_from"] = resolved_from
    return result


# ── search ────────────────────────────────────────────────────────────────────


def _fetch_search_rest(
    lang: str, query: str, limit: int, timeout: float
) -> tuple[Mapping[str, Any], str]:
    params = urllib.parse.urlencode({"q": query, "limit": limit})
    url = SEARCH_REST_URL.format(lang=lang, query=params)
    data = fetch_json(url, timeout)
    if not isinstance(data, Mapping) or not isinstance(data.get("pages"), list):
        raise WikiError(
            "Wikipedia search returned an unexpected payload.",
            reason="invalid_response",
        )
    return data, url


def _fetch_search_mediawiki(
    lang: str, query: str, limit: int, timeout: float
) -> tuple[Mapping[str, Any], str]:
    params = urllib.parse.urlencode(
        {
            "action": "query",
            "list": "search",
            "srsearch": query,
            "format": "json",
            "srlimit": limit,
            "utf8": 1,
        }
    )
    url = SEARCH_MEDIAWIKI_URL.format(lang=lang, query=params)
    data = fetch_json(url, timeout)
    if not isinstance(data, Mapping):
        raise WikiError(
            "Wikipedia search returned an unexpected payload.",
            reason="invalid_response",
        )
    error = data.get("error")
    if isinstance(error, Mapping):
        info = _clean_text(error.get("info") or error.get("code")) or "search error"
        raise WikiError(f"Wikipedia search failed: {info}", reason="provider_error")
    query_block = data.get("query")
    if not isinstance(query_block, Mapping) or not isinstance(
        query_block.get("search"), list
    ):
        raise WikiError(
            "Wikipedia search returned an unexpected payload.",
            reason="invalid_response",
        )
    return data, url


def _normalize_search_item(
    item: Any, lang: str, *, mediawiki: bool
) -> dict[str, Any] | None:
    if not isinstance(item, Mapping):
        return None
    title = _clean_text(item.get("title"))
    if not title:
        return None
    description = _clean_text(item.get("description")) or None
    excerpt = _strip_html(item.get("snippet") if mediawiki else item.get("excerpt"))
    pageid = _as_int(item.get("pageid") if mediawiki else item.get("id"))
    normalized: dict[str, Any] = {
        "title": title,
        "description": description,
        "excerpt": excerpt,
        "url": _wiki_url(lang, title),
    }
    if pageid is not None:
        normalized["pageid"] = pageid
    return normalized


def search(
    services: Services,
    query: Any,
    lang: Any = None,
    limit: Any = DEFAULT_SEARCH_LIMIT,
) -> dict[str, Any]:
    """Search Wikipedia articles; REST search with a MediaWiki api.php fallback."""
    lang_code = _resolve_lang(services, lang)
    text = _validate_query(query)
    capped = _validate_limit(limit)
    timeout = _timeout(services)
    source = "wikipedia-rest-search"
    primary_error: WikiError | None = None
    try:
        data, url = _fetch_search_rest(lang_code, text, capped, timeout)
    except WikiError as exc:
        if exc.reason == "network_error":
            raise
        primary_error = exc
        try:
            data, url = _fetch_search_mediawiki(lang_code, text, capped, timeout)
        except WikiError:
            raise primary_error from exc
        source = "mediawiki-api"
    mediawiki = source == "mediawiki-api"
    if mediawiki:
        query_block = data["query"]
        rows = query_block["search"]
        searchinfo = query_block.get("searchinfo")
        total_hits = (
            _as_int(searchinfo.get("totalhits"))
            if isinstance(searchinfo, Mapping)
            else None
        )
    else:
        rows = data["pages"]
        total_hits = None
    results: list[dict[str, Any]] = []
    for item in rows:
        if len(results) >= capped:
            break
        normalized = _normalize_search_item(item, lang_code, mediawiki=mediawiki)
        if normalized is not None:
            results.append(normalized)
    result: dict[str, Any] = {
        "ok": True,
        "service": "search",
        "lang": lang_code,
        "query": text,
        "limit": capped,
        "count": len(results),
        "total_hits": total_hits,
        "results": results,
        "source": source,
        "request_url": url,
        "attribution": _attribution(),
    }
    if not results:
        result["note"] = "No Wikipedia search results matched this query."
    return result


# ── on this day ───────────────────────────────────────────────────────────────


def _onthisday_page_title(page: Any) -> str:
    if not isinstance(page, Mapping):
        return ""
    raw = ""
    titles = page.get("titles")
    if isinstance(titles, Mapping):
        raw = str(titles.get("normalized") or "")
    if not raw:
        raw = str(page.get("title") or "")
    return _clean_text(raw.replace("_", " "))


def _normalize_events(events: Any, lang: str) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    if not isinstance(events, list):
        return normalized
    for item in events:
        if not isinstance(item, Mapping):
            continue
        text = _clean_text(item.get("text"))
        if not text:
            continue
        pages: list[dict[str, Any]] = []
        seen: set[str] = set()
        raw_pages = item.get("pages")
        if isinstance(raw_pages, list):
            for page in raw_pages:
                title = _onthisday_page_title(page)
                if not title or title in seen:
                    continue
                seen.add(title)
                pages.append({"title": title, "url": _wiki_url(lang, title)})
        normalized.append(
            {"year": _as_int(item.get("year")), "text": text, "pages": pages}
        )
    return normalized


def _fetch_onthisday(
    lang: str, month: int, day: int, timeout: float
) -> tuple[Mapping[str, Any], str, str]:
    mm, dd = f"{month:02d}", f"{day:02d}"
    primary_url = ONTHISDAY_PRIMARY_URL.format(lang=lang, mm=mm, dd=dd)
    fallback_url = ONTHISDAY_FALLBACK_URL.format(lang=lang, mm=mm, dd=dd)
    primary_error: WikiError | None = None
    try:
        data = fetch_json(primary_url, timeout)
        if not isinstance(data, Mapping) or not isinstance(data.get("events"), list):
            raise WikiError(
                "Wikimedia on-this-day returned an unexpected payload.",
                reason="invalid_response",
            )
        return data, primary_url, "wikimedia-feed"
    except WikiError as exc:
        primary_error = exc
    try:
        data = fetch_json(fallback_url, timeout)
        if not isinstance(data, Mapping) or not isinstance(data.get("events"), list):
            raise WikiError(
                "Wikimedia on-this-day returned an unexpected payload.",
                reason="invalid_response",
            )
        return data, fallback_url, "wikipedia-rest-feed"
    except WikiError:
        assert primary_error is not None
        raise primary_error


def on_this_day(
    services: Services,
    month: Any = None,
    day: Any = None,
    lang: Any = None,
) -> dict[str, Any]:
    """Fetch on-this-day events for a month/day (default today, UTC) and language."""
    lang_code = _resolve_lang(services, lang)
    m, d, defaulted = _resolve_month_day(month, day)
    timeout = _timeout(services)
    data, url, source = _fetch_onthisday(lang_code, m, d, timeout)
    events = _normalize_events(data.get("events"), lang_code)
    result: dict[str, Any] = {
        "ok": True,
        "service": "on_this_day",
        "lang": lang_code,
        "month": m,
        "day": d,
        "date": f"{m:02d}-{d:02d}",
        "defaulted_to_today": defaulted,
        "count": len(events),
        "events": events,
        "source": source,
        "request_url": url,
        "attribution": _attribution(url),
    }
    if not events:
        result["note"] = (
            "No on-this-day events were published for this date and language."
        )
    return result


# ── random ────────────────────────────────────────────────────────────────────


def random_page(services: Services, lang: Any = None) -> dict[str, Any]:
    """Fetch a random Wikipedia page summary."""
    lang_code = _resolve_lang(services, lang)
    timeout = _timeout(services)
    url = RANDOM_URL.format(lang=lang_code)
    data = fetch_json(url, timeout)
    if not isinstance(data, Mapping):
        raise WikiError(
            "Wikipedia returned an unexpected random summary payload.",
            reason="invalid_response",
        )
    result = _normalize_summary(data, lang_code)
    result["service"] = "random"
    return result


# ── status ────────────────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    """Report endpoints, languages, timeout and attribution notes (no network)."""
    lang_code = _resolve_lang(services, None)
    return {
        "ok": True,
        "plugin": "wiki-desk",
        "keyless": True,
        "default_language": lang_code,
        "languages": list(COMMON_LANGUAGES),
        "language_pattern": LANGUAGE_PATTERN,
        "timeout_seconds": _timeout(services),
        "sources": {
            "summary": SUMMARY_URL,
            "search": SEARCH_REST_URL,
            "search_fallback": SEARCH_MEDIAWIKI_URL,
            "on_this_day": ONTHISDAY_PRIMARY_URL,
            "on_this_day_fallback": ONTHISDAY_FALLBACK_URL,
            "random": RANDOM_URL,
        },
        "attribution": {
            "license": LICENSE,
            "license_url": LICENSE_URL,
            "note": ATTRIBUTION_NOTE,
        },
        "verified": VERIFIED_ON,
        "verified_notes": [
            "Summary REST endpoint answered 200 for en, fr, es, de, pt, nl and ht.",
            "On-this-day feed answered 200 for en, fr, de, es, pt, it, zh and ru; "
            "nl, ht and ja returned 404 (language not yet supported).",
            "api.wikimedia.org/core/v1/wikipedia/{lang}/page/{title}/summary does not "
            "exist (404); summaries use the Wikipedia REST endpoint.",
            "Search REST /w/rest.php/v1/search/page and MediaWiki api.php list=search "
            "both answered 200; REST search can transiently return HTTP 500 "
            "'Search is currently too busy' and falls back to api.php.",
        ],
        "notes": [
            "Read-only HTTPS GET requests to Wikipedia/Wikimedia with a descriptive "
            "User-Agent, per-request timeout and response size cap; no API keys, "
            "telemetry, subprocesses or disk writes.",
            "Wikipedia text is CC BY-SA 4.0: quote the source URL when reusing it. "
            "Wikipedia is a tertiary source, so verify important claims against "
            "primary sources.",
            "Language codes are validated against ^[a-z-]{2,12}$; any matching "
            "Wikipedia language subdomain is accepted, though on-this-day "
            "availability varies by language.",
            "wiki_summary resolves a missing exact title through search by default "
            "(resolve=true); disambiguation pages return type=disambiguation with "
            "a note.",
        ],
    }
