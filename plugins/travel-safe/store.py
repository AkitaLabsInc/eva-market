"""UK FCDO travel advice via the keyless GOV.UK Content API.

Source (verified live 2027-01-02)
----------------------------------
- Index: ``GET https://www.gov.uk/api/content/foreign-travel-advice`` returns HTTP
  200 JSON whose ``links.children`` is a list of country pages (226 when verified
  2027-01-02). Each child carries ``base_path`` (``/foreign-travel-advice/<slug>``),
  ``title`` (``"<Country> travel advice"``), ``web_url``, ``public_updated_at`` and
  ``details.country {name, slug, synonyms}``.
- Country: ``GET https://www.gov.uk/api/content/foreign-travel-advice/<slug>``
  returns HTTP 200 JSON with ``details.parts[] {slug, title, body}`` where ``body``
  is HTML. Live parts for France were ``warnings-and-insurance`` ("Warnings and
  insurance"), ``entry-requirements``, ``safety-and-security``, ``health`` and
  ``getting-help`` (some countries also have ``regional-risks``); the older
  "Summary" slug is handled too if it appears. ``details.alert_status`` is the
  official structured FCDO alert flag list (e.g. Russia returned
  ``["avoid_all_travel_to_whole_country"]``; France returned ``[]``).
  ``details.updated_at`` / ``details.reviewed_at`` and top-level
  ``public_updated_at`` give timestamps. Unknown slugs return HTTP 404.
- Responses carried ``cache-control: max-age=10, public`` and no RateLimit headers;
  the Content API is public and read-only and needs no API key (docs:
  https://content-api.publishing.service.gov.uk/).

Other governments (link-only here, verified 2027-01-02)
---------------------------------------------------------
- US State Department: a clean keyless RSS feed exists at
  ``https://travel.state.gov/_res/rss/TAsTWs.xml`` (HTTP 200, text/xml, about
  561 KB, 218 items, newest pubDate 2027-01-01); the advisories HTML page returned
  HTTP 403 to a non-browser client. It is US-specific and not integrated into this
  plugin (which is UK FCDO only); link/RSS in ``travel_status``.
- Canada: ``https://travel.gc.ca/travelling/advisories`` resolved DNS but the
  HTTPS connection timed out from this host when verified 2027-01-02; no keyless
  JSON/RSS API was verified. Link-only in ``travel_status``.

Transport: Python standard library only (``urllib`` over HTTPS with timeouts,
urlencode where needed and a descriptive User-Agent; ``html.parser.HTMLParser``
to convert section HTML to plain text with entities decoded). The store accepts
an injected ``fetcher(url, headers)`` returning decoded JSON so offline tests
never touch the network. No files, cache, telemetry, subprocesses or extra
dependencies.
"""
from __future__ import annotations

import html as html_lib
import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any, Callable

PLUGIN_NAME = "travel-safe"
PLUGIN_VERSION = "0.1.0"
TOOLSET = "travel-safe"
VERIFIED_ON = "2027-01-02"
USER_AGENT = (
    "EvaTravelSafe/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
)

CONTENT_API_BASE = "https://www.gov.uk/api/content"
INDEX_URL = f"{CONTENT_API_BASE}/foreign-travel-advice"
COUNTRY_API_BASE = f"{CONTENT_API_BASE}/foreign-travel-advice"
WEB_BASE = "https://www.gov.uk/foreign-travel-advice"
CONTENT_API_DOCS_URL = "https://content-api.publishing.service.gov.uk/"
US_STATE_ADVISORIES_URL = (
    "https://travel.state.gov/content/travel/en/traveladvisories/traveladvisories.html"
)
US_STATE_RSS_URL = "https://travel.state.gov/_res/rss/TAsTWs.xml"
CANADA_ADVISORIES_URL = "https://travel.gc.ca/travelling/advisories"

MAX_BODY_BYTES = 8 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 60
DEFAULT_COUNTRIES_LIMIT = 50
MAX_COUNTRIES_LIMIT = 200
MAX_QUERY_CHARS = 80
MAX_COUNTRY_CHARS = 80
SECTION_CHARS = 2000
SUMMARY_CHARS = 500
EXCERPT_CHARS = 600
MAX_EXCERPTS = 12

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
}

ADVICE_NOTE = (
    "FCDO travel advice is written for UK nationals travelling from the UK and is "
    "not legal, medical or insurance advice. Advice changes frequently; the official "
    "page at source_url prevails. Section text is plain-text converted from HTML and "
    "capped at 2000 characters per section (see text_truncated/text_length and "
    "section.url). warnings_hint quotes 'advise against' wording from the summary "
    "section only; alert_status is FCDO's official structured metadata."
)
WARNINGS_NOTE = (
    "Excerpts are exact quotes from the FCDO 'Warnings and insurance' (or 'Summary') "
    "and 'Safety and security' sections. kind 'advisory' marks 'advise against' "
    "wording; kind 'warning' marks any mention of 'warning' (including generic "
    "phrases such as 'without warning') and is context, not an advisory. alert_status "
    "lists FCDO's official structured alert flags; this plugin invents no risk score "
    "or classification."
)
ALERT_STATUS_NOTE = (
    "alert_status contains FCDO's official structured alert flags from GOV.UK Content "
    "API metadata (for example avoid_all_travel_to_whole_country); an empty list means "
    "no official flag was set, not that travel is risk-free."
)
SECTION_CAP_NOTE = (
    "One or more sections were capped at 2000 characters; see text_length, "
    "text_truncated and section.url for the full official text."
)
COUNTRIES_NOTE = (
    "Country pages listed by the UK FCDO foreign travel advice index (GOV.UK Content "
    "API). query matches names, slugs and FCDO synonyms (e.g. 'america' -> USA, "
    "'dubai' -> united-arab-emirates); results are alphabetical by name."
)

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
_PATH_RE = re.compile(r"^/api/content/foreign-travel-advice(?:/[a-z0-9][a-z0-9-]{0,79})?$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_ADVISORY_RE = re.compile(r"\b(?:advises?|advised|advising)\s+against\b", re.IGNORECASE)
_WARNING_RE = re.compile(r"\bwarnings?\b", re.IGNORECASE)

_SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "svg"})
_BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
        "ul",
    }
)
_WARNING_SECTION_SLUGS = frozenset(
    {"summary", "warnings-and-insurance", "safety-and-security"}
)
_WARNING_SECTION_TITLES = frozenset(
    {"summary", "warnings and insurance", "safety and security"}
)

Fetcher = Callable[[str, dict[str, str]], Any]


class TravelSafeError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self, message: str, *, reason: str = "error", status: int | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# -- small helpers ------------------------------------------------------------


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _iso_from_ts(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_iso(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fold(value: Any) -> str:
    """Casefold, strip accents and normalise dashes/underscores to spaces."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.casefold()
    text = re.sub(r"[-_]+", " ", text)
    return " ".join(text.split())


def _slugify(value: str) -> str:
    text = unicodedata.normalize("NFKD", value)
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).casefold()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text[:MAX_COUNTRY_CHARS].strip("-")


def _title_country(value: Any) -> str | None:
    text = _clean(value)
    if text is None:
        return None
    if text.casefold().endswith(" travel advice"):
        text = text[: -len(" travel advice")].strip()
    return text or None


def _shorten(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[: max(0, limit - 1)]
    space = cut.rfind(" ")
    if space > limit * 0.6:
        cut = cut[:space]
    return cut.rstrip(" ,;:\n") + "…"


# -- HTML to plain text -------------------------------------------------------


class _ParagraphParser(HTMLParser):
    """Collect text paragraphs from HTML; decode entities; drop scripts/styles."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._buffer: list[str] = []
        self._paragraphs: list[str] = []

    def _flush(self) -> None:
        if not self._buffer:
            return
        text = " ".join("".join(self._buffer).split())
        self._buffer.clear()
        if text:
            self._paragraphs.append(text)

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        name = tag.lower()
        if name in _SKIP_TAGS:
            self._skip_depth += 1
        elif name in _BLOCK_TAGS:
            self._flush()

    def handle_startendtag(self, tag: str, attrs: Any) -> None:
        if tag.lower() in _BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        name = tag.lower()
        if name in _SKIP_TAGS:
            if self._skip_depth:
                self._skip_depth -= 1
        elif name in _BLOCK_TAGS:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._buffer.append(data)

    def result(self) -> list[str]:
        self._flush()
        return list(self._paragraphs)


def html_to_paragraphs(value: Any) -> list[str]:
    """Convert an HTML fragment to a list of cleaned plain-text paragraphs."""
    if not isinstance(value, str) or not value.strip():
        return []
    parser = _ParagraphParser()
    try:
        parser.feed(value)
        parser.close()
    except Exception:  # noqa: BLE001 - HTMLParser is lenient, keep a safe fallback
        text = html_lib.unescape(re.sub(r"<[^>]+>", " ", value))
        text = " ".join(text.split())
        return [text] if text else []
    return parser.result()


# -- warning excerpts ---------------------------------------------------------


def _excerpt_around(paragraph: str, match: re.Match[str], max_chars: int) -> str:
    """Return an exact excerpt of *paragraph* containing *match*, at most ~max_chars."""
    if len(paragraph) <= max_chars:
        return paragraph
    lead = max_chars // 3
    start = max(0, match.start() - lead)
    end = min(len(paragraph), start + max_chars)
    if end - match.end() < max_chars // 4:
        end = min(len(paragraph), match.end() + max_chars // 2)
        start = max(0, end - max_chars)
    if start > 0:
        space = paragraph.find(" ", start, match.start())
        if space != -1:
            start = space + 1
    if end < len(paragraph):
        space = paragraph.rfind(" ", match.end(), end)
        if space != -1:
            end = space
    text = paragraph[start:end].strip()
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(paragraph) else ""
    return f"{prefix}{text}{suffix}"


def _first_advisory_excerpt(text: str) -> str | None:
    for paragraph in text.split("\n\n"):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        match = _ADVISORY_RE.search(paragraph)
        if match:
            return _excerpt_around(paragraph, match, 400)
    return None


def _warning_sections(
    section_texts: list[tuple[dict[str, Any], str]]
) -> list[tuple[dict[str, Any], str]]:
    selected: list[tuple[dict[str, Any], str]] = []
    for section, text in section_texts:
        slug = (section.get("slug") or "").casefold()
        title = _fold(section.get("title") or "")
        if slug in _WARNING_SECTION_SLUGS or title in _WARNING_SECTION_TITLES:
            selected.append((section, text))

    def rank(item: tuple[dict[str, Any], str]) -> int:
        slug = (item[0].get("slug") or "").casefold()
        title = _fold(item[0].get("title") or "")
        if slug == "summary" or title == "summary":
            return 0
        if slug == "warnings-and-insurance" or title == "warnings and insurance":
            return 1
        return 2

    selected.sort(key=rank)
    return selected


# -- index parsing and country matching ---------------------------------------


def _parse_index(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        raise TravelSafeError(
            "GOV.UK travel advice index: unexpected response format",
            reason="bad_upstream_response",
        )
    links = payload.get("links")
    children = links.get("children") if isinstance(links, dict) else None
    if not isinstance(children, list):
        raise TravelSafeError(
            "GOV.UK travel advice index: response missing links.children",
            reason="bad_upstream_response",
        )
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for child in children:
        if not isinstance(child, dict):
            continue
        details = child.get("details") if isinstance(child.get("details"), dict) else {}
        country = (
            details.get("country") if isinstance(details.get("country"), dict) else {}
        )
        base_path = _clean(child.get("base_path")) or ""
        slug = _clean(country.get("slug"))
        if not slug and base_path.startswith("/foreign-travel-advice/"):
            slug = base_path.rsplit("/", 1)[-1]
        if not slug or not _SLUG_RE.fullmatch(slug) or slug in seen:
            continue
        title_country = _title_country(child.get("title"))
        name = _clean(country.get("name")) or title_country or slug
        raw_synonyms = country.get("synonyms")
        synonyms: list[str] = []
        if isinstance(raw_synonyms, list):
            for item in raw_synonyms:
                text = _clean(item)
                if text and text not in synonyms:
                    synonyms.append(text)
        entries.append(
            {
                "slug": slug,
                "name": name,
                "url": f"{WEB_BASE}/{slug}",
                "synonyms": synonyms,
                "title": title_country or name,
                "updated": _normalize_iso(child.get("public_updated_at")),
            }
        )
        seen.add(slug)
    if not entries:
        raise TravelSafeError(
            "GOV.UK travel advice index: no country pages found in response",
            reason="bad_upstream_response",
        )
    entries.sort(key=lambda entry: _fold(entry["name"]))
    return entries


def _entry_matches(entry: dict[str, Any], query_folded: str) -> bool:
    if not query_folded:
        return True
    fields = [entry["name"], entry["slug"], entry["title"], *entry["synonyms"]]
    for field in fields:
        folded = _fold(field)
        if not folded:
            continue
        if query_folded in folded:
            return True
        if len(folded) >= 4 and folded in query_folded:
            return True
    return False


def _match_country(
    entries: list[dict[str, Any]], text: str, slug_guess: str
) -> dict[str, Any] | None:
    query_folded = _fold(text)
    slug_cf = text.strip().casefold()

    def exact_slug(entry: dict[str, Any]) -> bool:
        return entry["slug"] == slug_guess or entry["slug"] == slug_cf

    def exact_name(entry: dict[str, Any]) -> bool:
        return _fold(entry["name"]) == query_folded or _fold(entry["title"]) == query_folded

    def exact_synonym(entry: dict[str, Any]) -> bool:
        return any(_fold(synonym) == query_folded for synonym in entry["synonyms"])

    def folded_slug(entry: dict[str, Any]) -> bool:
        return _fold(entry["slug"]) == query_folded

    def partial(entry: dict[str, Any]) -> bool:
        return _entry_matches(entry, query_folded)

    for test in (exact_slug, exact_name, exact_synonym, folded_slug, partial):
        matches = [entry for entry in entries if test(entry)]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            names = ", ".join(f"{entry['name']} ({entry['slug']})" for entry in matches[:8])
            raise TravelSafeError(
                f"Country '{text}' is ambiguous: {names}. Use a slug or a fuller name.",
                reason="ambiguous",
            )
    return None


# -- country payload parsing --------------------------------------------------


def _build_advice(
    payload: Any,
    *,
    fallback_slug: str,
    fetched_at: str,
    fallback_name: str | None = None,
) -> tuple[dict[str, Any], list[tuple[dict[str, Any], str]], dict[str, Any]]:
    if not isinstance(payload, dict):
        raise TravelSafeError(
            "GOV.UK travel advice: unexpected response format",
            reason="bad_upstream_response",
        )
    details = payload.get("details")
    if not isinstance(details, dict):
        raise TravelSafeError(
            "GOV.UK travel advice: response missing details",
            reason="bad_upstream_response",
        )
    parts_raw = details.get("parts")
    if not isinstance(parts_raw, list):
        raise TravelSafeError(
            "GOV.UK travel advice: response missing details.parts",
            reason="bad_upstream_response",
        )
    country_obj = (
        details.get("country") if isinstance(details.get("country"), dict) else {}
    )
    slug = _clean(country_obj.get("slug"))
    if not slug or not _SLUG_RE.fullmatch(slug):
        slug = fallback_slug
    base_path = _clean(payload.get("base_path")) or ""
    if base_path.startswith("/foreign-travel-advice/"):
        candidate = base_path.rsplit("/", 1)[-1]
        if _SLUG_RE.fullmatch(candidate):
            slug = candidate
    name = (
        _clean(country_obj.get("name"))
        or fallback_name
        or _title_country(payload.get("title"))
        or slug
    )
    source_url = f"{WEB_BASE}/{slug}"
    api_url = f"{COUNTRY_API_BASE}/{slug}"
    title = _clean(payload.get("title")) or f"{name} travel advice"
    updated = (
        _normalize_iso(details.get("updated_at"))
        or _normalize_iso(payload.get("public_updated_at"))
        or _normalize_iso(payload.get("updated_at"))
    )
    reviewed_at = _normalize_iso(details.get("reviewed_at"))
    change_description = _clean(details.get("change_description"))
    alert_status: list[str] = []
    raw_alert = details.get("alert_status")
    if isinstance(raw_alert, list):
        for item in raw_alert:
            text = _clean(item)
            if text and text not in alert_status:
                alert_status.append(text)

    sections: list[dict[str, Any]] = []
    section_texts: list[tuple[dict[str, Any], str]] = []
    for index, raw_part in enumerate(parts_raw):
        if not isinstance(raw_part, dict):
            continue
        part_slug = _clean(raw_part.get("slug"))
        if part_slug and not _SLUG_RE.fullmatch(part_slug):
            part_slug = None
        part_title = _clean(raw_part.get("title"))
        if part_title is None:
            part_title = (
                part_slug.replace("-", " ").title()
                if part_slug
                else f"Section {index + 1}"
            )
        paragraphs = html_to_paragraphs(raw_part.get("body"))
        full_text = "\n\n".join(paragraphs)
        short = _shorten(full_text, SECTION_CHARS)
        part_url = f"{source_url}/{part_slug}" if part_slug else source_url
        section = {
            "title": part_title,
            "slug": part_slug,
            "text_short": short,
            "text_length": len(full_text),
            "text_truncated": len(full_text) > SECTION_CHARS,
            "url": part_url,
        }
        sections.append(section)
        section_texts.append((section, full_text))

    summary_pair: tuple[dict[str, Any], str] | None = None
    for preferred in ("summary", "warnings-and-insurance"):
        for pair in section_texts:
            if (pair[0].get("slug") or "").casefold() == preferred:
                summary_pair = pair
                break
        if summary_pair is not None:
            break
    if summary_pair is None and section_texts:
        summary_pair = section_texts[0]
    summary_text = summary_pair[1] if summary_pair is not None else ""
    summary_short = _shorten(summary_text, SUMMARY_CHARS) or None
    warnings_hint = _first_advisory_excerpt(summary_text)

    notes = [ADVICE_NOTE]
    if any(section["text_truncated"] for section in sections):
        notes.append(SECTION_CAP_NOTE)
    if alert_status:
        notes.append(ALERT_STATUS_NOTE)
    advice: dict[str, Any] = {
        "ok": True,
        "source": "gov.uk-content-api",
        "country": name,
        "country_slug": slug,
        "title": title,
        "updated": updated,
        "reviewed_at": reviewed_at,
        "change_description": change_description,
        "alert_status": alert_status,
        "warnings_hint": warnings_hint,
        "summary_short": summary_short,
        "section_count": len(sections),
        "sections": sections,
        "source_url": source_url,
        "api_url": api_url,
        "fetched_at": fetched_at,
        "note": ADVICE_NOTE,
        "notes": notes,
    }
    meta = {
        "country": name,
        "slug": slug,
        "source_url": source_url,
        "updated": updated,
        "alert_status": alert_status,
    }
    return advice, section_texts, meta


# -- store --------------------------------------------------------------------


class TravelSafeStore:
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

    # -- settings ------------------------------------------------------------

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
        raw_value = self._settings.get(key, DEFAULTS[key])
        raw = _num(raw_value)
        if raw is None or isinstance(raw_value, bool) or not float(raw).is_integer():
            value = default
        else:
            value = int(raw)
        return max(low, min(high, value))

    def _timeout_seconds(self) -> float:
        return float(
            self._int_setting(
                "request_timeout_seconds",
                DEFAULT_TIMEOUT_SECONDS,
                MIN_TIMEOUT_SECONDS,
                MAX_TIMEOUT_SECONDS,
            )
        )

    # -- HTTP ----------------------------------------------------------------

    @staticmethod
    def _check_url(url: str) -> None:
        try:
            parsed = urllib.parse.urlsplit(url)
            port = parsed.port
        except ValueError as exc:
            raise TravelSafeError(
                "refusing request to an unexpected URL", reason="invalid_arguments"
            ) from exc
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.hostname.lower() != "www.gov.uk"
            or parsed.username is not None
            or parsed.password is not None
            or port not in (None, 443)
            or parsed.query
            or parsed.fragment
            or not _PATH_RE.fullmatch(parsed.path or "")
        ):
            raise TravelSafeError(
                "refusing request to an unexpected URL", reason="invalid_arguments"
            )

    @staticmethod
    def _http_detail(exc: urllib.error.HTTPError) -> str | None:
        try:
            raw = exc.read(4096)
        except Exception:
            return None
        if not raw:
            return None
        try:
            payload = json.loads(raw.decode("utf-8", "replace"))
        except (ValueError, TypeError):
            return None
        if isinstance(payload, dict):
            for key in ("error", "message", "detail"):
                value = payload.get(key)
                if isinstance(value, str) and value.strip():
                    return " ".join(value.split())[:200]
        return None

    def _fetch_json(self, source: str, url: str) -> Any:
        self._check_url(url)
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                return self._fetcher(url, headers)
            except TravelSafeError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise TravelSafeError(
                    f"{source}: request failed ({type(exc).__name__})",
                    reason="network",
                ) from exc

        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(
                request, timeout=self._timeout_seconds()
            ) as response:
                body = response.read(MAX_BODY_BYTES + 1)
        except TravelSafeError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            detail = self._http_detail(exc)
            message = f"{source}: HTTP {code}"
            if detail:
                message += f" ({detail})"
            if code == 429:
                message += " — rate limited, wait before retrying"
                reason = "rate_limited"
            elif code == 404:
                message += " — not found"
                reason = "not_found"
            elif code in (401, 403):
                message += " — access denied"
                reason = "http"
            elif code >= 500:
                message += " — upstream server error"
                reason = "http"
            else:
                reason = "http"
            raise TravelSafeError(message, reason=reason, status=code) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise TravelSafeError(
                f"{source}: network error ({type(exc).__name__})",
                reason="network",
            ) from exc
        if len(body) > MAX_BODY_BYTES:
            raise TravelSafeError(f"{source}: response too large", reason="too_large")
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise TravelSafeError(
                f"{source}: response was not valid JSON",
                reason="bad_upstream_response",
            ) from exc

    # -- validation ----------------------------------------------------------

    @staticmethod
    def _query_text(value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise TravelSafeError("query must be text", reason="invalid_arguments")
        if _CONTROL_RE.search(value):
            raise TravelSafeError(
                "query must not contain control characters",
                reason="invalid_arguments",
            )
        text = " ".join(value.split())
        if not text:
            return None
        if len(text) > MAX_QUERY_CHARS:
            raise TravelSafeError(
                f"query must be at most {MAX_QUERY_CHARS} characters.",
                reason="invalid_arguments",
            )
        return text

    @staticmethod
    def _country_text(value: Any) -> str:
        if value is None:
            raise TravelSafeError("country is required", reason="invalid_arguments")
        if not isinstance(value, str):
            raise TravelSafeError(
                "country must be a country slug or name", reason="invalid_arguments"
            )
        if _CONTROL_RE.search(value):
            raise TravelSafeError(
                "country must not contain control characters",
                reason="invalid_arguments",
            )
        text = " ".join(value.split())
        if not text:
            raise TravelSafeError("country is required", reason="invalid_arguments")
        if len(text) > MAX_COUNTRY_CHARS:
            raise TravelSafeError(
                f"country must be at most {MAX_COUNTRY_CHARS} characters.",
                reason="invalid_arguments",
            )
        return text

    @staticmethod
    def _limit_value(value: Any, *, default: int, maximum: int) -> int:
        if value is None:
            return default
        number = _num(value)
        if (
            number is None
            or isinstance(value, bool)
            or not float(number).is_integer()
        ):
            raise TravelSafeError(
                f"limit must be an integer between 1 and {maximum}.",
                reason="invalid_arguments",
            )
        limit = int(number)
        if limit < 1 or limit > maximum:
            raise TravelSafeError(
                f"limit must be between 1 and {maximum}.",
                reason="invalid_arguments",
            )
        return limit

    # -- countries -----------------------------------------------------------

    def countries(self, *, query: Any = None, limit: Any = None) -> dict[str, Any]:
        q_text = self._query_text(query)
        count = self._limit_value(
            limit, default=DEFAULT_COUNTRIES_LIMIT, maximum=MAX_COUNTRIES_LIMIT
        )
        payload = self._fetch_json("GOV.UK travel advice index", INDEX_URL)
        entries = _parse_index(payload)
        folded_q = _fold(q_text) if q_text else ""
        matched = (
            [entry for entry in entries if _entry_matches(entry, folded_q)]
            if folded_q
            else list(entries)
        )
        results = [
            {"slug": entry["slug"], "name": entry["name"], "url": entry["url"]}
            for entry in matched[:count]
        ]
        truncated = len(matched) > len(results)
        notes = [COUNTRIES_NOTE]
        if truncated:
            notes.append(
                f"Showing {len(results)} of {len(matched)} matching countries; narrow "
                f"with query or raise limit (max {MAX_COUNTRIES_LIMIT})."
            )
        return {
            "ok": True,
            "source": "gov.uk-content-api",
            "query": q_text,
            "limit": count,
            "count": len(results),
            "matched": len(matched),
            "total": len(entries),
            "truncated": truncated,
            "results": results,
            "fetched_at": _iso_from_ts(self._clock()),
            "source_url": INDEX_URL,
            "note": COUNTRIES_NOTE,
            "notes": notes,
        }

    # -- advice / warnings ---------------------------------------------------

    def _load_country(
        self, country: Any
    ) -> tuple[dict[str, Any], list[tuple[dict[str, Any], str]], dict[str, Any]]:
        text = self._country_text(country)
        slug_guess = _slugify(text)
        if slug_guess and _SLUG_RE.fullmatch(slug_guess):
            try:
                payload = self._fetch_json(
                    "GOV.UK travel advice", f"{COUNTRY_API_BASE}/{slug_guess}"
                )
            except TravelSafeError as exc:
                if exc.reason != "not_found":
                    raise
                payload = None
            if payload is not None:
                return _build_advice(
                    payload,
                    fallback_slug=slug_guess,
                    fetched_at=_iso_from_ts(self._clock()),
                )
        index_payload = self._fetch_json("GOV.UK travel advice index", INDEX_URL)
        entries = _parse_index(index_payload)
        entry = _match_country(entries, text, slug_guess)
        if entry is None:
            raise TravelSafeError(
                f"No UK FCDO travel advice page matches '{text}'. Use travel_countries "
                "to find a country slug or name.",
                reason="not_found",
            )
        payload = self._fetch_json(
            "GOV.UK travel advice", f"{COUNTRY_API_BASE}/{entry['slug']}"
        )
        return _build_advice(
            payload,
            fallback_slug=entry["slug"],
            fallback_name=entry["name"],
            fetched_at=_iso_from_ts(self._clock()),
        )

    def advice(self, *, country: Any) -> dict[str, Any]:
        advice, _section_texts, _meta = self._load_country(country)
        return advice

    def warnings(self, *, country: Any) -> dict[str, Any]:
        _advice, section_texts, meta = self._load_country(country)
        chosen = _warning_sections(section_texts)
        collected: list[dict[str, Any]] = []
        for section, full_text in chosen:
            for paragraph in full_text.split("\n\n"):
                paragraph = paragraph.strip()
                if not paragraph:
                    continue
                advisory = list(_ADVISORY_RE.finditer(paragraph))
                warning = list(_WARNING_RE.finditer(paragraph))
                if not advisory and not warning:
                    continue
                terms: list[str] = []
                if advisory:
                    terms.append("advise against")
                if warning:
                    terms.append("warning")
                collected.append(
                    {
                        "section": section["title"],
                        "section_slug": section.get("slug"),
                        "url": section["url"],
                        "kind": "advisory" if advisory else "warning",
                        "matched_terms": terms,
                        "text": _excerpt_around(
                            paragraph,
                            advisory[0] if advisory else warning[0],
                            EXCERPT_CHARS,
                        ),
                    }
                )
        advisory_count = sum(1 for item in collected if item["kind"] == "advisory")
        warning_count = sum(1 for item in collected if item["kind"] == "warning")
        collected.sort(key=lambda item: 0 if item["kind"] == "advisory" else 1)
        excerpts = collected[:MAX_EXCERPTS]
        truncated = len(collected) > len(excerpts)
        alert_status = meta["alert_status"]
        if not alert_status and not excerpts:
            raise TravelSafeError(
                f"No 'advise against' or 'warning' wording found in the FCDO "
                f"summary/warnings or safety sections for {meta['country']} "
                f"({meta['slug']}), and no official alert_status flags are set. "
                f"Check the official page: {meta['source_url']}",
                reason="no_warnings",
            )
        notes = [WARNINGS_NOTE]
        if truncated:
            notes.append(
                f"Only the first {MAX_EXCERPTS} excerpts are shown; {len(collected)} "
                "matched in total; advisories are listed before generic warning mentions."
            )
        return {
            "ok": True,
            "source": "gov.uk-content-api",
            "country": meta["country"],
            "country_slug": meta["slug"],
            "updated": meta["updated"],
            "source_url": meta["source_url"],
            "alert_status": alert_status,
            "official_alert": bool(alert_status),
            "count": len(excerpts),
            "advisory_count": advisory_count,
            "warning_count": warning_count,
            "excerpts_truncated": truncated,
            "excerpts": excerpts,
            "fetched_at": _iso_from_ts(self._clock()),
            "note": WARNINGS_NOTE,
            "notes": notes,
        }

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        timeout = self._int_setting(
            "request_timeout_seconds",
            DEFAULT_TIMEOUT_SECONDS,
            MIN_TIMEOUT_SECONDS,
            MAX_TIMEOUT_SECONDS,
        )
        endpoints = {
            "index": INDEX_URL,
            "country": f"{COUNTRY_API_BASE}/{{slug}}",
            "official_page": f"{WEB_BASE}/{{slug}}",
            "official_section": f"{WEB_BASE}/{{slug}}/{{section_slug}}",
        }
        sources = {
            "uk_fcdo": {
                "name": "UK FCDO foreign travel advice (GOV.UK Content API)",
                "publisher": "Foreign, Commonwealth & Development Office (FCDO) via GOV.UK",
                "role": "primary and only integrated live source",
                "base_url": CONTENT_API_BASE,
                "protocol": "https",
                "keyless": True,
                "api_key_required": False,
                "verified": True,
                "verified_on": VERIFIED_ON,
                "coverage": (
                    "226 country/territory travel advice pages in links.children when "
                    "verified 2027-01-02 (the count changes as FCDO adds/removes pages); "
                    "advice is written for UK nationals."
                ),
                "fields": {
                    "index": "links.children[] {base_path, title, web_url, "
                    "public_updated_at, details.country {name, slug, synonyms}}",
                    "country": "details.parts[] {slug, title, body(HTML)}; "
                    "details.alert_status[]; details.updated_at; details.reviewed_at; "
                    "details.change_description; public_updated_at; details.country",
                },
                "rate_limit": {
                    "documented_numeric_limit": None,
                    "headers_seen": "cache-control: max-age=10, public; no RateLimit headers",
                    "note": (
                        "No API key and no published numeric rate limit were found; "
                        "requests are made per tool call with no cache, so keep volume "
                        "modest (a handful of requests per question)."
                    ),
                },
                "live_verification": (
                    "Verified live 2027-01-02: GET index returned HTTP 200 JSON (~302 KB) "
                    "with links.children = 226 country pages. GET .../france returned "
                    "HTTP 200 with details.parts (warnings-and-insurance, "
                    "entry-requirements, safety-and-security, health, getting-help), "
                    "details.alert_status = [], details.updated_at = "
                    "2026-12-18T16:35:32Z. GET .../russia returned alert_status = "
                    "['avoid_all_travel_to_whole_country']; GET .../ukraine returned "
                    "['avoid_all_travel_to_parts', "
                    "'avoid_all_but_essential_travel_to_parts']. An unknown slug returned "
                    "HTTP 404. The live first part is 'Warnings and insurance' (not the "
                    "older 'Summary' slug); both are handled."
                ),
            },
            "other_governments": {
                "us_state_dept": {
                    "name": "US Department of State Travel Advisories",
                    "url": US_STATE_ADVISORIES_URL,
                    "role": "link-only (not integrated; advisory is US-specific)",
                    "rss_url": US_STATE_RSS_URL,
                    "api_status": "clean keyless RSS feed verified; no JSON API verified",
                    "verified": True,
                    "verified_on": VERIFIED_ON,
                    "note": (
                        "Verified 2027-01-02: the RSS feed returned HTTP 200 text/xml "
                        "(~561 KB, 218 items, newest pubDate 2027-01-01); the advisories "
                        "HTML page returned HTTP 403 to a non-browser client. US "
                        "citizens should consult this feed/page directly."
                    ),
                },
                "canada": {
                    "name": "Global Affairs Canada Travel Advice and Advisories",
                    "url": CANADA_ADVISORIES_URL,
                    "role": "link-only (not integrated)",
                    "api_status": "no keyless API verified",
                    "verified": False,
                    "verified_on": VERIFIED_ON,
                    "note": (
                        "Verified 2027-01-02: travel.gc.ca resolved in DNS but the HTTPS "
                        "connection timed out from this host; no keyless JSON/RSS API "
                        "was verified. Canadian citizens should use the official page."
                    ),
                },
            },
        }
        caveats = [
            "UK FCDO travel advice is written for UK nationals (British citizens) "
            "travelling from the UK; other nationalities must check their own "
            "government's advice (see sources.other_governments for links).",
            "Travel advice changes frequently and can be updated at any time; check "
            "updated/reviewed_at and treat the official GOV.UK page (source_url) as "
            "authoritative. This plugin makes a live request per call and keeps no cache.",
            "Not legal, medical or insurance advice. No risk score or classification is "
            "invented: alert_status is FCDO's official structured flag from Content API "
            "metadata; warnings_hint and travel_warnings excerpts are quoted wording "
            "only, and generic 'warning' mentions (e.g. 'without warning') are not "
            "advisories.",
            "Section HTML bodies are converted to plain text with html.parser; entities "
            "are decoded and scripts/styles dropped, while links, formatting and "
            "attached documents are omitted.",
            "Each section's text_short is capped at 2000 characters (text_truncated and "
            "text_length are reported); open section.url for the full official text.",
            "Country lookup tries a direct slug fetch first (e.g. france, usa) and "
            "otherwise resolves names, titles and FCDO synonyms against the index "
            "(e.g. United States -> usa, UAE -> united-arab-emirates, Dubai -> "
            "united-arab-emirates); ambiguous names return an 'ambiguous' ToolError "
            "listing candidates.",
        ]
        notes = [
            f"Verified live {VERIFIED_ON}: GOV.UK Content API returned HTTP 200 JSON for "
            "the travel advice index (links.children = 226 pages) and for country pages "
            "(details.parts with HTML bodies, details.alert_status, details.updated_at, "
            "details.reviewed_at). Unknown slugs returned HTTP 404. Responses carried "
            "cache-control: max-age=10, public and no RateLimit headers.",
            f"Verified live {VERIFIED_ON}: US State Department RSS "
            f"({US_STATE_RSS_URL}) returned HTTP 200 text/xml with 218 items (newest "
            "pubDate 2027-01-01); the advisories HTML page returned HTTP 403 to a "
            "non-browser client. A clean keyless RSS feed exists but is not integrated "
            "here (UK FCDO only).",
            f"Verified live {VERIFIED_ON}: {CANADA_ADVISORIES_URL} resolved in DNS but "
            "the HTTPS connection timed out from this host; no keyless API verified, so "
            "it is link-only.",
            "No API key, telemetry, subprocesses, cache or extra dependencies; requests "
            "use the Python standard library urllib only. The Content API is public and "
            "read-only; no published numeric rate limit was found, so keep request "
            "volume modest.",
        ]
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": PLUGIN_VERSION,
            "toolset": TOOLSET,
            "tools": [
                "travel_advice",
                "travel_countries",
                "travel_status",
                "travel_warnings",
            ],
            "verified_on": VERIFIED_ON,
            "timeout_seconds": timeout,
            "settings": {"request_timeout_seconds": timeout},
            "endpoints": endpoints,
            "sources": sources,
            "limits": {
                "countries_limit_default": DEFAULT_COUNTRIES_LIMIT,
                "countries_limit_max": MAX_COUNTRIES_LIMIT,
                "query_max_chars": MAX_QUERY_CHARS,
                "country_max_chars": MAX_COUNTRY_CHARS,
                "section_chars": SECTION_CHARS,
                "summary_short_chars": SUMMARY_CHARS,
                "excerpt_chars": EXCERPT_CHARS,
                "excerpts_max": MAX_EXCERPTS,
                "timeout_seconds_min": MIN_TIMEOUT_SECONDS,
                "timeout_seconds_max": MAX_TIMEOUT_SECONDS,
                "max_body_bytes": MAX_BODY_BYTES,
            },
            "docs_url": CONTENT_API_DOCS_URL,
            "caveats": caveats,
            "notes": notes,
        }
