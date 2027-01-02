"""IPSC practical shooting info for the ipsc-desk plugin.

Sources (keyless public pages/APIs, verified live 2027-01-02)
-------------------------------------------------------------
- ipsc.org WordPress REST API (JSON):
  - ``GET https://ipsc.org/wp-json/wp/v2/posts?per_page=&_fields=...`` (news)
  - ``GET https://ipsc.org/wp-json/wp/v2/pages?search=&_fields=...`` (editorial pages)
- Official match results listing embedded on ``https://www.ipsc.org/ipsc-match-results/``:
  the page contains an iframe to ``https://legacy.ipscadmin.org/results/indexnew.php``
  whose ``?year=YYYY`` view is a server-rendered HTML table of Level III+ results
  (date, level, match name, ``matchResult.php?ref=...`` link).
- IPSC Calendar: ``GET https://ipsc-calendar.com/matches`` (server-rendered HTML match
  cards; filters q, country, page; independent aggregator, not ipsc.org).

Deliberately NOT used
---------------------
- PractiScore: no documented public API; not scraped.
- scoring.services (https://scoring.services/llms.txt): an independent analysis/import
  platform, not an official federation API; link-out only, never called.

Transport
---------
Stdlib only (``urllib`` over fixed HTTPS URLs, timeouts, descriptive User-Agent,
``html.parser``). No telemetry, subprocesses, files or extra dependencies. An injected
``fetcher(url, headers) -> str`` returns response text so offline tests never touch the
network.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from typing import Any, Callable

PLUGIN_NAME = "ipsc-desk"
PLUGIN_VERSION = "0.1.0"
TOOLSET = "ipsc-desk"
USER_AGENT = "EvaIpscDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
VERIFIED_ON = "2027-01-02"

IPSC_BASE = "https://ipsc.org"
IPSC_RESULTS_PAGE = "https://www.ipsc.org/ipsc-match-results/"
WP_API_BASE = "https://ipsc.org/wp-json/wp/v2"
WP_POSTS_URL = f"{WP_API_BASE}/posts"
WP_PAGES_URL = f"{WP_API_BASE}/pages"
LEGACY_RESULTS_BASE = "https://legacy.ipscadmin.org/results/"
LEGACY_RESULTS_URL = f"{LEGACY_RESULTS_BASE}indexnew.php"
LEGACY_ROBOTS_URL = "https://legacy.ipscadmin.org/robots.txt"
IPSC_ROBOTS_URL = "https://ipsc.org/robots.txt"
IPSC_ROBOTS_NOTE = (
    "ipsc.org robots.txt verified 2027-01-02: only /wp-admin/ is disallowed; "
    "/wp-json/ and public pages are allowed."
)
LEGACY_ROBOTS_NOTE = (
    "legacy.ipscadmin.org robots.txt verified 2027-01-02: User-agent * Allow: / with "
    "Content-Signal search=yes, ai-train=no, use=reference (reference lookup only)."
)
CALENDAR_BASE = "https://ipsc-calendar.com"
CALENDAR_URL = f"{CALENDAR_BASE}/matches"
CALENDAR_ROBOTS_URL = f"{CALENDAR_BASE}/robots.txt"
CALENDAR_ROBOTS_NOTE = (
    "ipsc-calendar.com robots.txt verified 2027-01-02: Allow: / except /admin, "
    "/preferences/, /unsubscribe/, /subscribe/confirm/, /go/, /export/, /language."
)
SCORING_SERVICES_DOCS = "https://scoring.services/llms.txt"
SCORING_SERVICES_NOTE = (
    "scoring.services is an independent analysis/import platform, not an official IPSC "
    "federation API; it is not called by this plugin (link-out only)."
)
PRACTISCORE_NOTE = (
    "PractiScore has no documented public API and is not scraped by this plugin."
)

MAX_BODY_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 120
DEFAULT_NEWS_LIMIT = 10
MAX_NEWS_LIMIT = 15
DEFAULT_PAGE_LIMIT = 5
MAX_PAGE_LIMIT = 10
MAX_QUERY_LENGTH = 100
DEFAULT_RESULTS_LIMIT = 10
MAX_RESULTS_LIMIT = 15
MIN_RESULTS_YEAR = 2003
DEFAULT_CALENDAR_LIMIT = 10
MAX_CALENDAR_LIMIT = 25
SHORT_TEXT_CHARS = 240

DEFAULTS: dict[str, Any] = {"request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS}

ATTRIBUTION = (
    "IPSC data from the official International Practical Shooting Confederation site "
    "(https://ipsc.org/), its legacy results listing (legacy.ipscadmin.org) and the "
    "independent IPSC Calendar (https://ipsc-calendar.com/). Not affiliated with or "
    "endorsed by IPSC."
)

MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_YEAR_PARAM_RE = re.compile(r"indexnew\.php\?year=(\d{4})")
_MATCH_RESULT_HREF_RE = re.compile(r"matchResult\.php\?ref=([A-Za-z0-9]{1,40})")
_CALENDAR_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,160}$")
_VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}

Fetcher = Callable[[str, dict[str, str]], Any]


class IpscDeskError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# -- small value helpers ------------------------------------------------------


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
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
    return int(number) if number.is_integer() else number


def _int(value: Any) -> int | None:
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    lowered = text.lower()
    if not (lowered.startswith("http://") or lowered.startswith("https://")):
        return None
    if _CONTROL_RE.search(text):
        return None
    return text


def _short_text(value: Any, limit: int = SHORT_TEXT_CHARS) -> str | None:
    text = _clean(value)
    if text is None:
        return None
    if len(text) <= limit:
        return text
    cut = text[:limit].rstrip()
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,.;:") + "…"


def _iso_from_wp_datetime(value: Any) -> str | None:
    text = _clean(value)
    if text is None:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class _HTMLTextExtractor(HTMLParser):
    """Convert rendered HTML fragments to plain text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip += 1
        elif tag in ("br", "p", "div", "li", "tr", "td", "th"):
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript") and self._skip:
            self._skip -= 1
        elif tag in ("p", "div", "li", "tr", "td", "th"):
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def _html_to_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    if not value.strip():
        return None
    parser = _HTMLTextExtractor()
    parser.feed(value)
    parser.close()
    return _clean("".join(parser.parts))


def _rendered_field(raw: Any, key: str) -> str | None:
    if not isinstance(raw, dict):
        return None
    value = raw.get(key)
    if isinstance(value, dict):
        return _html_to_text(value.get("rendered"))
    return _html_to_text(value)


# -- WP normalization ---------------------------------------------------------


def normalize_post(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    post_id = _int(raw.get("id"))
    title = _rendered_field(raw, "title")
    link = _url(raw.get("link"))
    if post_id is None or not title or not link:
        return None
    when = _iso_from_wp_datetime(raw.get("date_gmt")) or _iso_from_wp_datetime(raw.get("date"))
    excerpt = _rendered_field(raw, "excerpt")
    return {
        "id": post_id,
        "title": title,
        "date": when,
        "excerpt_short": _short_text(excerpt),
        "url": link,
    }


def normalize_page(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    title = _rendered_field(raw, "title")
    link = _url(raw.get("link"))
    if not title or not link:
        return None
    excerpt = _rendered_field(raw, "excerpt")
    return {
        "title": title,
        "url": link,
        "excerpt_short": _short_text(excerpt),
    }


# -- HTML parsers -------------------------------------------------------------


class LegacyResultsParser(HTMLParser):
    """Parse the legacy IPSC results listing table and year links."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.table_rows: list[list[dict[str, Any]]] = []
        self.hrefs: list[str] = []
        self.text_parts: list[str] = []
        self._in_table = 0
        self._row: list[dict[str, Any]] | None = None
        self._cell: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "table":
            self._in_table += 1
            return
        if tag == "a":
            href = values.get("href")
            if href:
                self.hrefs.append(href)
            if self._cell is not None and href:
                self._cell["links"].append(href)
            return
        if self._in_table:
            if tag == "tr":
                if self._row is None:
                    self._row = []
            elif tag in ("td", "th"):
                if self._row is not None and self._cell is None:
                    self._cell = {"buf": [], "links": []}

    def handle_endtag(self, tag: str) -> None:
        if tag == "table":
            if self._in_table:
                self._in_table -= 1
            return
        if self._in_table:
            if tag in ("td", "th"):
                if self._cell is not None and self._row is not None:
                    self._row.append(
                        {
                            "text": _clean("".join(self._cell["buf"])) or "",
                            "links": self._cell["links"],
                        }
                    )
                self._cell = None
            elif tag == "tr":
                if self._row is not None:
                    self.table_rows.append(self._row)
                self._row = None
                self._cell = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell["buf"].append(data)
        else:
            self.text_parts.append(data)

    def years(self) -> list[int]:
        found: set[int] = set()
        for href in self.hrefs:
            match = _YEAR_PARAM_RE.search(href)
            if match:
                found.add(int(match.group(1)))
        return sorted(found, reverse=True)

    def no_results(self) -> bool:
        text = " ".join(self.text_parts).lower()
        return "no results have been posted" in text


def _legacy_result_url(href: str) -> str | None:
    text = href.strip()
    if not text or _CONTROL_RE.search(text):
        return None
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if parts.scheme or parts.netloc:
        if parts.scheme != "https" or (parts.hostname or "").lower() != "legacy.ipscadmin.org":
            return None
    path = parts.path
    if path not in ("matchResult.php", "/results/matchResult.php"):
        return None
    match = _MATCH_RESULT_HREF_RE.fullmatch("matchResult.php?" + parts.query)
    if not match:
        return None
    return f"{LEGACY_RESULTS_BASE}matchResult.php?ref={match.group(1)}"


def parse_legacy_results(html_text: str) -> dict[str, Any]:
    parser = LegacyResultsParser()
    parser.feed(html_text)
    parser.close()
    rows: list[dict[str, Any]] = []
    for row in parser.table_rows:
        if len(row) < 3:
            continue
        when = row[0]["text"]
        if not _DATE_RE.fullmatch(when):
            continue
        try:
            date.fromisoformat(when)
        except ValueError:
            continue
        level = row[1]["text"] or None
        title = row[2]["text"] or None
        url = None
        for href in row[2]["links"]:
            url = _legacy_result_url(href)
            if url:
                break
        if not title or not url:
            continue
        rows.append({"title": title, "url": url, "date": when, "level": level})
    return {
        "rows": rows,
        "available_years": parser.years(),
        "no_results": parser.no_results(),
    }


class CalendarParser(HTMLParser):
    """Parse ipsc-calendar.com match cards, result count, page title and pagination."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.cards: list[dict[str, Any]] = []
        self.page_numbers: set[int] = set()
        self.result_counts: list[str] = []
        self.text_parts: list[str] = []
        self._in_title = False
        self._skip = 0
        self._stack: list[tuple[str, Any]] = []
        self._card: dict[str, Any] | None = None
        self._rc_parts: list[str] = []

    def _in_result_count(self) -> bool:
        return any(capture == ("result_count",) for _, capture in self._stack)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        classes = (values.get("class") or "").split()
        if tag == "title":
            self._in_title = True
            return
        if tag in ("script", "style", "noscript"):
            self._skip += 1
            return
        if self._in_result_count():
            if tag not in _VOID:
                self._stack.append((tag, None))
            return
        if "result-count" in classes:
            self._rc_parts = []
            self._stack.append((tag, ("result_count",)))
            return
        if tag == "a":
            href = values.get("href") or ""
            if "match-card" in classes:
                slug = _calendar_slug(href)
                if slug:
                    self._card = {
                        "slug": slug,
                        "day": [],
                        "mon": [],
                        "year": [],
                        "level": [],
                        "disciplines": [],
                        "chips": [],
                        "title": [],
                        "place": [],
                        "meta": [],
                        "deadline": [],
                        "country_code": None,
                    }
                    self._stack.append(("a", ("card",)))
                    return
            page = _page_from_href(href)
            if page is not None:
                self.page_numbers.add(page)
            if tag not in _VOID:
                self._stack.append((tag, None))
            return
        if tag in _VOID:
            return
        capture: Any = None
        if self._card is not None:
            if "flag-svg" in classes and values.get("aria-label"):
                code = _clean(values.get("aria-label"))
                if code:
                    self._card["country_code"] = code
            if "mc-day" in classes:
                capture = ("field", "day")
            elif "mc-mon" in classes:
                capture = ("field", "mon")
            elif "mc-year" in classes:
                capture = ("field", "year")
            elif "mc-title" in classes:
                capture = ("field", "title")
            elif "mc-place" in classes:
                capture = ("field", "place")
            elif "mc-meta" in classes:
                capture = ("field", "meta")
            elif "mc-deadline" in classes:
                capture = ("field", "deadline")
            elif "badge-level" in classes:
                capture = ("field", "level")
            elif "badge-disc" in classes:
                self._card["disciplines"].append([])
                capture = ("item", "disciplines", len(self._card["disciplines"]) - 1)
            elif any(token == "chip" or token.startswith("chip-") for token in classes):
                self._card["chips"].append([])
                capture = ("item", "chips", len(self._card["chips"]) - 1)
        self._stack.append((tag, capture))

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
            return
        if tag in ("script", "style", "noscript") and self._skip:
            self._skip -= 1
            return
        if not self._stack:
            return
        if self._stack[-1][0] == tag:
            _, capture = self._stack.pop()
        else:
            idx = None
            for i in range(len(self._stack) - 1, -1, -1):
                if self._stack[i][0] == tag:
                    idx = i
                    break
            if idx is None:
                return
            _, capture = self._stack.pop(idx)
        if capture is None:
            return
        kind = capture[0]
        if kind == "result_count":
            self.result_counts.append(_clean("".join(self._rc_parts)) or "")
            self._rc_parts = []
        elif kind == "card":
            self._finish_card()
        elif kind == "field" and self._card is not None:
            field = capture[1]
            self._card[field] = _clean("".join(self._card[field])) or ""
        elif kind == "item" and self._card is not None:
            _, field, index = capture
            self._card[field][index] = _clean("".join(self._card[field][index])) or ""

    def handle_data(self, data: str) -> None:
        if self._in_result_count():
            self._rc_parts.append(data)
            return
        if self._skip:
            return
        if self._in_title:
            self.title_parts.append(data)
        if self._card is not None:
            for _, capture in reversed(self._stack):
                if capture is None:
                    continue
                if capture[0] == "field":
                    self._card[capture[1]].append(data)
                    break
                if capture[0] == "item":
                    _, field, index = capture
                    self._card[field][index].append(data)
                    break
            return
        self.text_parts.append(data)

    def _finish_card(self) -> None:
        card = self._card
        self._card = None
        if not card or not card.get("slug"):
            return
        def _joined(field: str) -> str | None:
            value = card.get(field)
            if isinstance(value, list):
                return _clean("".join(value))
            return _clean(value)

        self.cards.append(
            {
                "slug": card["slug"],
                "day": _joined("day") or "",
                "mon": _joined("mon") or "",
                "year": _joined("year") or "",
                "level": _joined("level"),
                "disciplines": [d for d in card["disciplines"] if d],
                "chips": [c for c in card["chips"] if c],
                "title": _joined("title"),
                "place": _joined("place"),
                "meta": _joined("meta"),
                "deadline": _joined("deadline"),
                "country_code": card["country_code"],
            }
        )

    def has_no_matches(self) -> bool:
        text = " ".join(self.text_parts).lower()
        return "no matches found" in text


def _calendar_slug(href: str) -> str | None:
    text = href.strip()
    if not text or _CONTROL_RE.search(text):
        return None
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if parts.scheme or parts.netloc:
        if parts.scheme != "https" or (parts.hostname or "").lower() != "ipsc-calendar.com":
            return None
    path = parts.path
    if not path.startswith("/match/"):
        return None
    slug = path[len("/match/"):].strip("/")
    if not _CALENDAR_SLUG_RE.fullmatch(slug):
        return None
    return slug


def _page_from_href(href: str) -> int | None:
    text = href.strip()
    if not text or _CONTROL_RE.search(text):
        return None
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    query = urllib.parse.parse_qs(parts.query)
    values = query.get("page") or []
    if not values:
        return None
    try:
        page = int(values[0])
    except (TypeError, ValueError):
        return None
    return page if page >= 1 else None


def _year_from_calendar_title(title: str) -> int | None:
    matches = re.findall(r"IPSC Matches(?: in .+?)?\s+(20\d{2})\b", title)
    if not matches:
        return None
    return int(matches[-1])


def _calendar_date(day_raw: str, mon_raw: str, extra_raw: str, year: int | None) -> dict[str, Any]:
    day_text = _clean(day_raw) or ""
    mon_text = _clean(mon_raw) or ""
    extra_text = _clean(extra_raw) or ""
    date_text = _clean(f"{day_text} {mon_text} {extra_text}") or None
    result: dict[str, Any] = {"date": None, "date_text": date_text}
    if not day_text or not mon_text or year is None:
        return result
    month = MONTHS.get(mon_text[:3].lower())
    if month is None:
        return result
    day_numbers = re.findall(r"\d{1,2}", day_text)
    if not day_numbers:
        return result
    try:
        start = date(year, month, int(day_numbers[0]))
    except ValueError:
        return result
    end: date | None = None
    if len(day_numbers) > 1:
        try:
            end = date(year, month, int(day_numbers[1]))
        except ValueError:
            end = None
    if extra_text:
        stripped = extra_text.lstrip("–—- ").strip()
        match = re.fullmatch(r"(\d{1,2})\s+([A-Za-z]{3,9})(?:\s+((?:19|20)\d{2}))?", stripped)
        if match:
            end_month = MONTHS.get(match.group(2)[:3].lower())
            if end_month is not None:
                end_year = int(match.group(3)) if match.group(3) else year
                if end_year == year and end_month < month:
                    end_year += 1
                try:
                    end = date(end_year, end_month, int(match.group(1)))
                except ValueError:
                    end = None
        elif re.fullmatch(r"(?:19|20)\d{2}", stripped):
            # A bare year in the extra span is ambiguous; keep the start date only.
            end = None
    if end is not None and end != start:
        result["date"] = f"{start.isoformat()}..{end.isoformat()}"
    else:
        result["date"] = start.isoformat()
    return result


def _parse_total_matches(result_count_text: str) -> int | None:
    text = _clean(result_count_text)
    if not text:
        return None
    match = re.search(r"([\d,]+)\s+(?:upcoming|past)\s+match", text, re.I) or re.search(
        r"([\d,]+)\s+match", text, re.I
    )
    if not match:
        return None
    try:
        return int(match.group(1).replace(",", ""))
    except ValueError:
        return None


def normalize_calendar_card(raw: dict[str, Any], year: int | None) -> dict[str, Any] | None:
    title = _clean(raw.get("title"))
    slug = raw.get("slug")
    if not title or not isinstance(slug, str) or not _CALENDAR_SLUG_RE.fullmatch(slug):
        return None
    dates = _calendar_date(raw.get("day") or "", raw.get("mon") or "", raw.get("year") or "", year)
    item: dict[str, Any] = {
        "name": title,
        "date": dates["date"],
        "date_text": dates["date_text"],
        "location": _clean(raw.get("place")),
        "url": f"{CALENDAR_BASE}/match/{slug}",
        "level": _clean(raw.get("level")),
        "disciplines": list(raw.get("disciplines") or []),
        "status": "; ".join(raw.get("chips") or []) or None,
        "deadline": _clean(raw.get("deadline")),
        "meta": _clean(raw.get("meta")),
        "country_code": _clean(raw.get("country_code")),
    }
    return item


# -- store --------------------------------------------------------------------


class IpscDeskStore:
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

    # -- settings / transport -------------------------------------------------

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

    def _timeout_seconds(self) -> float:
        raw_setting = self._settings.get("request_timeout_seconds")
        raw = _num(raw_setting)
        if raw is None or isinstance(raw_setting, bool):
            value = DEFAULT_TIMEOUT_SECONDS
        else:
            value = int(raw)
        return float(max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value)))

    def _http_error_message(self, source: str, code: int) -> str:
        if code == 404:
            return f"{source}: HTTP 404 (not found)"
        if code == 429:
            return f"{source}: HTTP 429 (rate limited; slow down requests)"
        if code in (401, 403):
            return f"{source}: HTTP {code} (blocked or unavailable)"
        if code >= 500:
            return f"{source}: HTTP {code} (upstream server error)"
        return f"{source}: HTTP {code}"

    @staticmethod
    def _allowed_url(url: str) -> bool:
        if url.startswith(f"{WP_POSTS_URL}?") or url.startswith(f"{WP_PAGES_URL}?"):
            return True
        prefix = f"{LEGACY_RESULTS_URL}?year="
        if url.startswith(prefix) and url[len(prefix):].isdigit():
            return True
        if url.startswith(f"{CALENDAR_URL}?"):
            return True
        return False

    def _fetch_text(self, source: str, url: str, *, accept: str) -> str:
        if not self._allowed_url(url):
            raise IpscDeskError(
                f"{source}: refusing request to an unexpected URL",
                reason="invalid_arguments",
            )
        headers = {"User-Agent": USER_AGENT, "Accept": accept}
        if self._fetcher is not None:
            try:
                raw = self._fetcher(url, headers)
            except IpscDeskError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise IpscDeskError(
                    f"{source}: request failed ({type(exc).__name__})", reason="network"
                ) from exc
            if isinstance(raw, (bytes, bytearray)):
                return bytes(raw).decode("utf-8", "replace")
            if isinstance(raw, str):
                return raw
            raise IpscDeskError(
                f"{source}: injected fetcher returned an unsupported value",
                reason="bad_upstream_response",
            )
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_seconds()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
        except IpscDeskError:
            raise
        except urllib.error.HTTPError as exc:
            raise IpscDeskError(
                self._http_error_message(source, int(exc.code)),
                reason="http",
                status=int(exc.code),
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise IpscDeskError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc
        if len(body) > MAX_BODY_BYTES:
            raise IpscDeskError(f"{source}: response too large", reason="too_large")
        return body.decode("utf-8", "replace")

    def _fetch_json(self, source: str, url: str) -> Any:
        text = self._fetch_text(source, url, accept="application/json")
        try:
            return json.loads(text)
        except (ValueError, TypeError) as exc:
            raise IpscDeskError(
                f"{source}: response was not valid JSON", reason="bad_upstream_response"
            ) from exc

    # -- validation -----------------------------------------------------------

    def _text(
        self,
        value: Any,
        name: str,
        *,
        max_length: int,
        required: bool = False,
    ) -> str | None:
        if value is None:
            if required:
                raise IpscDeskError(f"{name} is required", reason="invalid_arguments")
            return None
        if not isinstance(value, str):
            raise IpscDeskError(f"{name} must be text", reason="invalid_arguments")
        if _CONTROL_RE.search(value):
            raise IpscDeskError(
                f"{name} must not contain control characters", reason="invalid_arguments"
            )
        text = " ".join(value.split())
        if not text:
            if required:
                raise IpscDeskError(f"{name} is required", reason="invalid_arguments")
            return None
        if len(text) > max_length:
            raise IpscDeskError(
                f"{name} must be {max_length} characters or fewer",
                reason="invalid_arguments",
            )
        return text

    def _limit(self, value: Any, name: str, default: int, maximum: int) -> int:
        if value is None:
            return default
        raw = value.strip() if isinstance(value, str) else value
        if isinstance(raw, bool):
            raise IpscDeskError(
                f"{name} must be between 1 and {maximum}", reason="invalid_arguments"
            )
        try:
            number = int(raw)
        except (TypeError, ValueError):
            raise IpscDeskError(
                f"{name} must be between 1 and {maximum}", reason="invalid_arguments"
            ) from None
        if isinstance(raw, float) and not raw.is_integer():
            raise IpscDeskError(
                f"{name} must be between 1 and {maximum}", reason="invalid_arguments"
            )
        if number < 1 or number > maximum:
            raise IpscDeskError(
                f"{name} must be between 1 and {maximum}", reason="invalid_arguments"
            )
        return number

    def _current_year(self) -> int:
        return datetime.fromtimestamp(float(self._clock()), tz=UTC).year

    # -- public operations ----------------------------------------------------

    def news(self, *, limit: Any = None) -> dict[str, Any]:
        count = self._limit(limit, "limit", DEFAULT_NEWS_LIMIT, MAX_NEWS_LIMIT)
        params = {
            "per_page": count,
            "_fields": "id,date_gmt,date,link,title,excerpt",
            "orderby": "date",
            "order": "desc",
        }
        url = f"{WP_POSTS_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("IPSC news", url)
        if not isinstance(payload, list):
            raise IpscDeskError(
                "IPSC news: unexpected response from the WordPress REST API "
                "(expected a list of posts)",
                reason="bad_upstream_response",
            )
        results: list[dict[str, Any]] = []
        skipped = 0
        for raw in payload:
            item = normalize_post(raw)
            if item is None:
                skipped += 1
                continue
            results.append(item)
        results = results[:count]
        note = (
            "News posts from the official ipsc.org WordPress REST API, newest first. "
            "Titles and excerpts are rendered HTML stripped to plain text and truncated; "
            "dates are UTC from date_gmt. WordPress content is editorial — open the link "
            "for the full post and attachments."
        )
        return {
            "ok": True,
            "source": "ipsc.org WordPress REST API",
            "url": WP_POSTS_URL,
            "limit": count,
            "count": len(results),
            "returned_by_api": len(payload),
            "skipped": skipped,
            "results": results,
            "fetched_at": iso_utc(self._clock()),
            "attribution": ATTRIBUTION,
            "note": note,
            "notes": [note],
        }

    def page(self, *, query: Any = None, limit: Any = None) -> dict[str, Any]:
        query_text = self._text(
            query, "query", max_length=MAX_QUERY_LENGTH, required=True
        )
        assert query_text is not None
        count = self._limit(limit, "limit", DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT)
        params = {
            "search": query_text,
            "per_page": count,
            "_fields": "id,date,link,title,excerpt",
        }
        url = f"{WP_PAGES_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("IPSC pages", url)
        if not isinstance(payload, list):
            raise IpscDeskError(
                "IPSC pages: unexpected response from the WordPress REST API "
                "(expected a list of pages)",
                reason="bad_upstream_response",
            )
        results: list[dict[str, Any]] = []
        skipped = 0
        for raw in payload:
            item = normalize_page(raw)
            if item is None:
                skipped += 1
                continue
            results.append(item)
        results = results[:count]
        note = (
            "Search results are official ipsc.org WordPress pages. WordPress search matches "
            "page content as well as titles, so results can be tangential (e.g. anti-doping "
            "or FAQ pages matching a rules query). This is editorial/Wiki-style content, "
            "not a structured rulebook API; open the page or check the official rulebook "
            "PDFs linked from ipsc.org for authoritative rules."
        )
        return {
            "ok": True,
            "source": "ipsc.org WordPress REST API",
            "url": WP_PAGES_URL,
            "query": query_text,
            "limit": count,
            "count": len(results),
            "returned_by_api": len(payload),
            "skipped": skipped,
            "results": results,
            "fetched_at": iso_utc(self._clock()),
            "attribution": ATTRIBUTION,
            "note": note,
            "notes": [note],
        }

    def _results_for_year(self, year: int) -> dict[str, Any]:
        url = f"{LEGACY_RESULTS_URL}?year={year}"
        parsed = parse_legacy_results(
            self._fetch_text("IPSC results", url, accept="text/html")
        )
        return {"url": url, **parsed}

    def results(self, *, year: Any = None, limit: Any = None) -> dict[str, Any]:
        count = self._limit(limit, "limit", DEFAULT_RESULTS_LIMIT, MAX_RESULTS_LIMIT)
        current_year = self._current_year()
        explicit = year is not None
        if explicit:
            if isinstance(year, bool):
                raise IpscDeskError(
                    f"year must be between {MIN_RESULTS_YEAR} and {current_year + 1}",
                    reason="invalid_arguments",
                )
            try:
                requested_year = int(year.strip() if isinstance(year, str) else year)
            except (TypeError, ValueError):
                raise IpscDeskError(
                    f"year must be between {MIN_RESULTS_YEAR} and {current_year + 1}",
                    reason="invalid_arguments",
                ) from None
            if isinstance(year, float) and not year.is_integer():
                raise IpscDeskError(
                    f"year must be between {MIN_RESULTS_YEAR} and {current_year + 1}",
                    reason="invalid_arguments",
                )
        else:
            requested_year = current_year
        if requested_year < MIN_RESULTS_YEAR or requested_year > current_year + 1:
            raise IpscDeskError(
                f"year must be between {MIN_RESULTS_YEAR} and {current_year + 1}",
                reason="invalid_arguments",
            )
        data = self._results_for_year(requested_year)
        result_year = requested_year
        fallback = False
        notes: list[str] = []
        if not data["rows"] and not data["no_results"]:
            raise IpscDeskError(
                "IPSC results: could not find a results table or a 'no results' notice "
                "on the official listing; the page HTML may have changed",
                reason="bad_upstream_response",
            )
        if not data["rows"] and data["no_results"] and not explicit and requested_year > MIN_RESULTS_YEAR:
            previous = self._results_for_year(requested_year - 1)
            if previous["rows"]:
                data = previous
                result_year = requested_year - 1
                fallback = True
                notes.append(
                    f"No results have been posted yet for {requested_year}; showing the "
                    f"most recent previous year with results ({result_year})."
                )
        rows = data["rows"]
        if not rows:
            notes.append(
                f"No results have been posted yet for {result_year} on the official IPSC "
                "results listing."
            )
        note = (
            "Parsed from the official IPSC match results listing at legacy.ipscadmin.org "
            "(embedded via iframe on https://www.ipsc.org/ipsc-match-results/). Rows are "
            "Level III+ matches whose organizers submitted results (newest first); 'url' "
            "opens the official result page. Not every match publishes full stage results, "
            "and PractiScore is not scraped (no documented public API)."
        )
        return {
            "ok": True,
            "source": "ipsc.org official match results (legacy.ipscadmin.org)",
            "url": data["url"],
            "requested_year": requested_year,
            "year": result_year,
            "fallback": fallback,
            "limit": count,
            "count": min(len(rows), count),
            "total_rows": len(rows),
            "results": rows[:count],
            "available_years": data["available_years"],
            "fetched_at": iso_utc(self._clock()),
            "attribution": ATTRIBUTION,
            "note": " ".join(notes + [note]),
            "notes": notes + [note],
        }

    def _calendar_url(
        self,
        *,
        query: str | None,
        country: str,
        page: int,
    ) -> str:
        params: dict[str, Any] = {"country": country}
        if query:
            params["q"] = query
        if page > 1:
            params["page"] = page
        return f"{CALENDAR_URL}?{urllib.parse.urlencode(params)}"

    def calendar(
        self,
        *,
        query: Any = None,
        country: Any = None,
        limit: Any = None,
    ) -> dict[str, Any]:
        query_text = self._text(query, "query", max_length=MAX_QUERY_LENGTH)
        count = self._limit(limit, "limit", DEFAULT_CALENDAR_LIMIT, MAX_CALENDAR_LIMIT)
        country_text = self._text(country, "country", max_length=16)
        if country_text is None or country_text.lower() == "all":
            country_code = "all"
        else:
            candidate = country_text.upper()
            if not re.fullmatch(r"[A-Z]{2}", candidate):
                raise IpscDeskError(
                    "country must be an ISO 3166-1 alpha-2 code such as 'CA', 'US' or "
                    "'all' (or omit for all countries)",
                    reason="invalid_arguments",
                )
            country_code = candidate
        results: list[dict[str, Any]] = []
        seen: set[str] = set()
        pages_fetched = 0
        total_matches: int | None = None
        page = 1
        first_url = self._calendar_url(query=query_text, country=country_code, page=1)
        while pages_fetched < 2 and len(results) < count:
            url = self._calendar_url(query=query_text, country=country_code, page=page)
            parser = CalendarParser()
            parser.feed(self._fetch_text("IPSC calendar", url, accept="text/html"))
            parser.close()
            pages_fetched += 1
            title = _clean("".join(parser.title_parts)) or ""
            year = _year_from_calendar_title(title)
            if parser.result_counts and total_matches is None:
                total_matches = _parse_total_matches(parser.result_counts[-1])
            page_items: list[dict[str, Any]] = []
            for raw in parser.cards:
                item = normalize_calendar_card(raw, year)
                if item is None:
                    continue
                page_items.append(item)
            if not page_items:
                if parser.has_no_matches():
                    if pages_fetched == 1:
                        return self._calendar_payload(
                            query_text=query_text,
                            country_code=country_code,
                            limit=count,
                            url=first_url,
                            total_matches=0,
                            results=[],
                            pages_fetched=pages_fetched,
                            extra_notes=[
                                "No matches matched the filters on ipsc-calendar.com."
                            ],
                        )
                    break
                if pages_fetched == 1:
                    raise IpscDeskError(
                        "IPSC calendar: no match cards were found and the page structure "
                        "may have changed",
                        reason="bad_upstream_response",
                    )
                break
            for item in page_items:
                if item["url"] in seen:
                    continue
                seen.add(item["url"])
                results.append(item)
                if len(results) >= count:
                    break
            highest_page = max(parser.page_numbers) if parser.page_numbers else page
            if len(results) >= count or highest_page <= page:
                break
            page += 1
        results = results[:count]
        return self._calendar_payload(
            query_text=query_text,
            country_code=country_code,
            limit=count,
            url=first_url,
            total_matches=total_matches,
            results=results,
            pages_fetched=pages_fetched,
            extra_notes=[],
        )

    def _calendar_payload(
        self,
        *,
        query_text: str | None,
        country_code: str,
        limit: int,
        url: str,
        total_matches: int | None,
        results: list[dict[str, Any]],
        pages_fetched: int,
        extra_notes: list[str],
    ) -> dict[str, Any]:
        note = (
            "ipsc-calendar.com is an independent aggregator of practical-shooting matches "
            "(not ipsc.org); it merges registration platforms, the official calendar, "
            "national federations and club sites. Dates come from the card day/month plus "
            "the page year (ranges use YYYY-MM-DD..YYYY-MM-DD); verify dates, level and "
            "registration on the organizer's page before travelling. country='all' is used "
            "by default because the site otherwise geo-guesses a country from the request IP."
        )
        return {
            "ok": True,
            "source": "ipsc-calendar.com (independent aggregator)",
            "url": url,
            "query": query_text,
            "country": country_code,
            "limit": limit,
            "count": len(results),
            "total_matches": total_matches,
            "pages_fetched": pages_fetched,
            "results": results,
            "fetched_at": iso_utc(self._clock()),
            "attribution": ATTRIBUTION,
            "note": note,
            "notes": extra_notes + [note],
        }

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": PLUGIN_VERSION,
            "toolset": TOOLSET,
            "tools": [
                "ipsc_status",
                "ipsc_news",
                "ipsc_page",
                "ipsc_results",
                "ipsc_calendar",
            ],
            "verified_on": VERIFIED_ON,
            "keyless": True,
            "sources": {
                "wordpress_rest_api": {
                    "verified": True,
                    "verified_on": VERIFIED_ON,
                    "base_url": WP_API_BASE,
                    "urls": {
                        "posts": WP_POSTS_URL,
                        "pages": WP_PAGES_URL,
                        "categories": f"{WP_API_BASE}/categories",
                        "types": f"{WP_API_BASE}/types",
                    },
                    "robots": IPSC_ROBOTS_NOTE,
                    "note": (
                        "HTTP 200; posts carry id, date, date_gmt, link, title.rendered, "
                        "excerpt.rendered, categories, featured_media; pages search is "
                        "supported with ?search=&per_page=&_fields=."
                    ),
                },
                "official_match_results": {
                    "verified": True,
                    "verified_on": VERIFIED_ON,
                    "page": IPSC_RESULTS_PAGE,
                    "legacy_url": LEGACY_RESULTS_URL,
                    "year_param": LEGACY_RESULTS_URL + "?year={year}",
                    "robots": LEGACY_ROBOTS_NOTE,
                    "note": (
                        "The official /ipsc-match-results/ page embeds "
                        "legacy.ipscadmin.org/results/indexnew.php in an iframe. Its "
                        "?year=YYYY view is server-rendered HTML: date, level (III), match "
                        "name and matchResult.php?ref=... links. On 2027-01-02 the 2027 "
                        "listing said 'No results have been posted yet.' and 2026 had 715 rows."
                    ),
                },
                "ipsc_calendar": {
                    "verified": True,
                    "verified_on": VERIFIED_ON,
                    "url": CALENDAR_URL,
                    "robots": CALENDAR_ROBOTS_NOTE,
                    "independent": True,
                    "note": (
                        "HTTP 200; server-rendered match cards (24 per page, ?page=2 next) "
                        "with filters q, country (ISO alpha-2 or 'all'), discipline, level, "
                        "when and page. Passing country=all avoids the site's IP-based "
                        "country guess. Independent aggregator, not ipsc.org."
                    ),
                },
                "scoring_services": {
                    "verified": True,
                    "used": False,
                    "url": SCORING_SERVICES_DOCS,
                    "note": SCORING_SERVICES_NOTE,
                },
                "practiscore": {
                    "verified": False,
                    "used": False,
                    "note": PRACTISCORE_NOTE,
                },
            },
            "endpoints": {
                "news": WP_POSTS_URL + "?per_page={limit}&_fields=...",
                "pages_search": WP_PAGES_URL + "?search={query}&per_page={limit}&_fields=...",
                "results": LEGACY_RESULTS_URL + "?year={year}",
                "results_official_page": IPSC_RESULTS_PAGE,
                "calendar": CALENDAR_URL + "?country={CC|all}&q={query}&page={page}",
                "robots": {
                    "ipsc_org": IPSC_ROBOTS_URL,
                    "legacy_results": LEGACY_ROBOTS_URL,
                    "ipsc_calendar": CALENDAR_ROBOTS_URL,
                },
            },
            "availability": {
                "news": True,
                "pages_search": True,
                "official_results_links": True,
                "match_results_table": True,
                "calendar": "ipsc-calendar.com (independent aggregator)",
                "official_federation_events_api": False,
                "practiscore_api": False,
            },
            "limits": {
                "news_limit_default": DEFAULT_NEWS_LIMIT,
                "news_limit_max": MAX_NEWS_LIMIT,
                "page_limit_default": DEFAULT_PAGE_LIMIT,
                "page_limit_max": MAX_PAGE_LIMIT,
                "results_limit_default": DEFAULT_RESULTS_LIMIT,
                "results_limit_max": MAX_RESULTS_LIMIT,
                "results_year_min": MIN_RESULTS_YEAR,
                "calendar_limit_default": DEFAULT_CALENDAR_LIMIT,
                "calendar_limit_max": MAX_CALENDAR_LIMIT,
                "query_max_chars": MAX_QUERY_LENGTH,
                "short_text_max_chars": SHORT_TEXT_CHARS,
                "request_timeout_seconds_min": MIN_TIMEOUT_SECONDS,
                "request_timeout_seconds_max": MAX_TIMEOUT_SECONDS,
                "max_body_bytes": MAX_BODY_BYTES,
            },
            "caveats": [
                "IPSC match results are published by match organizers: a registered Level III "
                "(or higher) match must submit results within two weeks, via WinMSS or the "
                "official Match Results Form; the federation does not publish one unified "
                "results API. Results pages can lag or be incomplete.",
                PRACTISCORE_NOTE,
                SCORING_SERVICES_NOTE,
                "ipsc-calendar.com is an independent aggregator, not an official IPSC site; "
                "it can lag official listings and registration happens on the organizer's "
                "platform. Verify details before travelling or paying.",
                "WordPress REST content (news/pages) is editorial and can change; page search "
                "matches content as well as titles. Rulebooks are PDFs linked from ipsc.org, "
                "not served as structured data here.",
                "All sources are HTML/JSON pages that can be redesigned; parsers raise a "
                "clear error when expected structures are missing.",
                "No federation login, registration, payment or PractiScore scraping is "
                "performed; this plugin is read-only and keyless.",
            ],
            "attribution": ATTRIBUTION,
            "terms_urls": {
                "official": IPSC_BASE,
                "match_results": IPSC_RESULTS_PAGE,
                "scoring_services_docs": SCORING_SERVICES_DOCS,
                "calendar": CALENDAR_BASE,
            },
            "notes": [
                "Verified live 2027-01-02: WordPress REST posts/pages/categories/types "
                "returned HTTP 200; /ipsc-match-results/ (200) embeds legacy.ipscadmin.org "
                "results; indexnew.php?year=2027 had no results yet while year=2026 listed "
                "715 rows; ipsc-calendar.com/matches returned HTTP 200 with 24 cards per page.",
                "Low-volume GET lookups only: news (1), page search (1), results (1-2; one "
                "fallback year when the current year is empty), calendar (1-2 pages max).",
                "robots.txt: ipsc.org disallows only /wp-admin/; legacy.ipscadmin.org "
                "allows / for reference use; ipsc-calendar.com allows / except private paths.",
                "Stdlib only (urllib + html.parser), HTTPS with timeout, descriptive "
                "User-Agent, 4 MiB response cap; no telemetry, subprocesses, files, "
                "credentials or extra dependencies.",
            ],
        }
