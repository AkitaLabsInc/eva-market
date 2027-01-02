"""FIA World Endurance Championship (WEC / Le Mans) official pages for the wec-desk plugin.

Sources (keyless public HTML, verified live 2027-01-02)
---------------------------------------------------------
- Official news index: ``GET https://www.fiawec.com/en/news/`` (title links, page 2 = ``?page=2``)
- Official race navigation/calendar: race links ``/en/race/<slug>`` with day+month in the
  season selector on ``https://www.fiawec.com/en/``. ``/en/calendar`` returns 404, so the
  calendar is read from the official season race links in the site navigation.
- Official race pages: ``GET https://www.fiawec.com/en/race/<slug>`` (``<h1>``, ``<title>``,
  meta description and schema.org ``SportsEvent`` JSON-LD with dates, circuit, address and
  session sub-events).
- Official standings: ``GET https://www.fiawec.com/en/page/manufacturers-classification``
  (server-rendered HTML tables for the default season, four championships including
  Hypercar manufacturers/drivers and LMGT3 teams/drivers).
- Official results: ``GET https://www.fiawec.com/en/page/resultats-1`` (server-rendered
  HTML table for the page's default season/event/session/category selection).

Deliberately NOT used
---------------------
- ``https://api.openwec.com`` (OpenWEC): proprietary license, "all rights reserved, no use
  without agreement". Never called.
- Live timing is a paid FIAWEC+ / official app service and is not bypassed.
- No free official WEC timing/results JSON API was verified.

Transport
---------
Production uses only the Python standard library (``urllib`` over fixed HTTPS URLs,
timeouts, a descriptive User-Agent, ``html.parser``). No telemetry, subprocesses, files or
extra dependencies. An injected ``fetcher(url, headers) -> str`` returns HTML text so
offline tests never touch the network.
"""
from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from typing import Any, Callable

PLUGIN_NAME = "wec-desk"
PLUGIN_VERSION = "0.1.0"
TOOLSET = "wec-desk"
USER_AGENT = "EvaWecDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
VERIFIED_ON = "2027-01-02"

WEC_BASE = "https://www.fiawec.com"
WEC_HOME_URL = f"{WEC_BASE}/en/"
WEC_NEWS_URL = f"{WEC_BASE}/en/news/"
WEC_RACE_BASE = f"{WEC_BASE}/en/race/"
WEC_RACE_URL_TEMPLATE = WEC_RACE_BASE + "{slug}"
WEC_STANDINGS_URL = f"{WEC_BASE}/en/page/manufacturers-classification"
WEC_RESULTS_URL = f"{WEC_BASE}/en/page/resultats-1"
WEC_ROBOTS_URL = f"{WEC_BASE}/robots.txt"
WEC_ROBOTS_NOTE = (
    "robots.txt verified 2027-01-02: 'User-agent: *' / 'Allow: /' — the whole public site is crawlable."
)
OPENWEC_API = "https://api.openwec.com"
OPENWEC_NOTE = (
    "OpenWEC (api.openwec.com) is NOT called: its API carries a proprietary "
    "'all rights reserved, no use without agreement' license."
)

MAX_BODY_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 120
DEFAULT_NEWS_LIMIT = 10
MAX_NEWS_LIMIT = 15
MAX_NEWS_PAGES = 2
DEFAULT_RACES_LIMIT = 20
MAX_RACES_LIMIT = 30
SHORT_TEXT_CHARS = 240
MAX_QUERY_LENGTH = 100
MAX_RACE_ARG_LENGTH = 250

DEFAULTS: dict[str, Any] = {"request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS}

ATTRIBUTION = (
    "Data from the official FIA World Endurance Championship site (https://www.fiawec.com/). "
    "Not affiliated with or endorsed by the FIA, ACO or WEC."
)

MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

_RACE_PATH_RE = re.compile(r"^/en/race/([a-z0-9][a-z0-9-]*)/?$")
_NEWS_PATH_RE = re.compile(r"^/en/news/([a-z0-9][a-z0-9-]*)/(\d+)$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,120}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_DAY_RE = re.compile(r"^\d{1,2}$")
_DATE_TEXT_RE = re.compile(
    r"From\s+\d{1,2}\s+to\s+\d{1,2}\s+[A-Z][a-z]+\s+\d{4}"
)

Fetcher = Callable[[str, dict[str, str]], Any]


class WecDeskError(RuntimeError):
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


def _slug_name(slug: str) -> str:
    """Derive a readable event label from a race slug (official names come from wec_race)."""
    small = {"of", "the", "and"}
    words: list[str] = []
    for index, part in enumerate(slug.split("-")):
        if not part:
            continue
        lowered = part.lower()
        if index > 0 and lowered in small:
            words.append(lowered)
        elif any(ch.isalpha() for ch in part):
            words.append(part[:1].upper() + part[1:])
        else:
            words.append(part)
    return " ".join(words) or slug


def _fiawec_path(href: Any, prefix: str) -> str | None:
    """Return the path of a fiawec.com URL under ``prefix`` (relative or absolute)."""
    if not isinstance(href, str):
        return None
    text = href.strip()
    if not text or _CONTROL_RE.search(text):
        return None
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if parts.scheme:
        if parts.scheme not in ("http", "https"):
            return None
        host = (parts.hostname or "").lower()
        if host not in ("www.fiawec.com", "fiawec.com"):
            return None
    path = parts.path
    if not path.startswith(prefix):
        return None
    return path


def _race_slug_from_href(href: Any) -> str | None:
    path = _fiawec_path(href, "/en/race/")
    if path is None:
        return None
    match = _RACE_PATH_RE.fullmatch(path)
    if not match:
        return None
    return match.group(1)


def _news_url_from_href(href: Any) -> str | None:
    path = _fiawec_path(href, "/en/news/")
    if path is None:
        return None
    match = _NEWS_PATH_RE.fullmatch(path)
    if not match:
        return None
    return f"{WEC_NEWS_URL}{match.group(1)}/{match.group(2)}"


# -- HTML parsers -------------------------------------------------------------


class RaceLinksParser(HTMLParser):
    """Collect season race links (anchor with <strong>day</strong> and <small>Mon</small>)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.races: list[dict[str, Any]] = []
        self._seen: set[str] = set()
        self._anchor: dict[str, Any] | None = None
        self._stack: list[str | None] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            href = dict(attrs).get("href")
            slug = _race_slug_from_href(href)
            self._anchor = {"slug": slug, "strong": [], "small": [], "text": []} if slug else None
            self._stack = []
            return
        if self._anchor is None:
            return
        if tag in ("strong", "b"):
            self._stack.append("strong")
        elif tag == "small":
            self._stack.append("small")
        elif tag in ("img", "br", "input", "meta", "link", "hr", "wbr", "area", "base", "col", "embed", "param", "source", "track"):
            return
        else:
            self._stack.append(None)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            if self._anchor is not None:
                self._finish_anchor()
            return
        if self._anchor is not None and self._stack and not self._is_void(tag):
            self._stack.pop()

    @staticmethod
    def _is_void(tag: str) -> bool:
        return tag in ("img", "br", "input", "meta", "link", "hr", "wbr", "area", "base", "col", "embed", "param", "source", "track")

    def handle_data(self, data: str) -> None:
        if self._anchor is None:
            return
        self._anchor["text"].append(data)
        current = self._stack[-1] if self._stack else None
        if current == "strong":
            self._anchor["strong"].append(data)
        elif current == "small":
            self._anchor["small"].append(data)

    def _finish_anchor(self) -> None:
        anchor = self._anchor
        self._anchor = None
        self._stack = []
        if anchor is None:
            return
        slug = anchor["slug"]
        strong = _clean("".join(anchor["strong"]))
        small = _clean("".join(anchor["small"]))
        if not slug or not strong or not small:
            return
        if slug in self._seen:
            return
        if not _DAY_RE.fullmatch(strong):
            return
        month = MONTHS.get(small[:3].lower())
        if month is None:
            return
        day = int(strong)
        year_match = re.search(r"-(\d{4})$", slug)
        year = int(year_match.group(1)) if year_match else None
        iso_date = None
        if year is not None:
            try:
                iso_date = date(year, month, day).isoformat()
            except ValueError:
                iso_date = None
        code = None
        for token in "".join(anchor["text"]).split():
            if re.fullmatch(r"[A-Z]{2,4}", token):
                code = token
                break
        self._seen.add(slug)
        self.races.append(
            {
                "name": _slug_name(slug),
                "slug": slug,
                "url": WEC_RACE_URL_TEMPLATE.format(slug=slug),
                "date": iso_date,
                "country_code": code,
            }
        )


class NewsParser(HTMLParser):
    """Collect article links from the official news index."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.order: list[str] = []
        self.titles: dict[str, str | None] = {}
        self._anchor: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        url = _news_url_from_href(dict(attrs).get("href"))
        self._anchor = {"url": url, "text": []} if url else None

    def handle_endtag(self, tag: str) -> None:
        if tag != "a" or self._anchor is None:
            return
        url = self._anchor["url"]
        text = _clean("".join(self._anchor["text"]))
        self._anchor = None
        if not url:
            return
        if url not in self.titles:
            self.order.append(url)
            self.titles[url] = None
        if text and (self.titles[url] is None or len(text) > len(self.titles[url] or "")):
            self.titles[url] = text

    def handle_data(self, data: str) -> None:
        if self._anchor is not None:
            self._anchor["text"].append(data)

    def items(self) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for url in self.order:
            title = self.titles.get(url)
            if title:
                out.append({"title": title, "url": url})
        return out


class RacePageParser(HTMLParser):
    """Capture <title>, <h1>, meta description, visible text and JSON-LD blocks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.h1_parts: list[str] = []
        self.meta: dict[str, str] = {}
        self.jsonld: list[str] = []
        self.text_parts: list[str] = []
        self._in_title = False
        self._in_h1 = False
        self._script_buf: list[str] | None = None
        self._script_type = ""
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "title":
            self._in_title = True
        elif tag == "h1":
            self._in_h1 = True
        elif tag == "meta":
            name = (values.get("name") or values.get("property") or "").lower()
            if name in ("description", "og:description", "twitter:description"):
                content = _clean(values.get("content"))
                if content and name not in self.meta:
                    self.meta[name] = content
        elif tag == "script":
            self._script_buf = []
            self._script_type = (values.get("type") or "").strip().lower()
        elif tag in ("style", "noscript"):
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag == "h1":
            self._in_h1 = False
        elif tag == "script":
            if self._script_buf is not None and self._script_type == "application/ld+json":
                self.jsonld.append("".join(self._script_buf))
            self._script_buf = None
            self._script_type = ""
        elif tag in ("style", "noscript") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if self._script_buf is not None:
            self._script_buf.append(data)
            return
        if self._in_title:
            self.title_parts.append(data)
        if self._in_h1:
            self.h1_parts.append(data)
        if not self._skip:
            self.text_parts.append(data)


class TableExtractor(HTMLParser):
    """Extract table headers/rows, plus the last button or bold heading before each table."""

    _VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[dict[str, Any]] = []
        self._table: dict[str, Any] | None = None
        self._section: str | None = None
        self._row: list[dict[str, Any]] | None = None
        self._cell: dict[str, Any] | None = None
        self._button: list[str] | None = None
        self._last_button: str | None = None
        self._bold_stack: list[list[str] | None] = []
        self._last_bold: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        classes = (values.get("class") or "").split()
        if tag == "button":
            self._button = []
            return
        if tag == "div":
            bold = "fw-bold" in classes and any(
                token in classes for token in ("fs-lg-5", "fs-7", "fs-8")
            )
            self._bold_stack.append([] if bold else None)
            return
        if self._table is None:
            if tag == "table":
                self._table = {
                    "class": " ".join(classes),
                    "button": self._last_button,
                    "heading": self._last_bold,
                    "headers": [],
                    "rows": [],
                }
                self._section = None
            return
        if tag == "thead":
            self._section = "thead"
        elif tag == "tbody":
            self._section = "tbody"
        elif tag == "tr":
            if self._row is None:
                self._row = []
        elif tag in ("th", "td"):
            if self._row is not None and self._cell is None:
                self._cell = {"buf": [], "links": []}
        elif tag == "a":
            if self._cell is not None:
                href = values.get("href")
                if href:
                    self._cell["links"].append(href)
        elif tag in self._VOID:
            return

    def handle_endtag(self, tag: str) -> None:
        if tag == "button":
            if self._button is not None:
                self._last_button = _clean("".join(self._button))
            self._button = None
            return
        if tag == "div":
            if self._bold_stack:
                buf = self._bold_stack.pop()
                if buf is not None:
                    text = _clean("".join(buf))
                    if text:
                        self._last_bold = text
            return
        if self._table is None:
            return
        if tag in ("th", "td"):
            if self._cell is not None and self._row is not None:
                self._row.append(
                    {"text": _clean("".join(self._cell["buf"])) or "", "links": self._cell["links"]}
                )
            self._cell = None
        elif tag == "tr":
            if self._row is not None:
                target = "headers" if self._section == "thead" else "rows"
                self._table[target].append(self._row)
            self._row = None
        elif tag in ("thead", "tbody"):
            self._section = None
        elif tag == "table":
            self.tables.append(self._table)
            self._table = None
            self._section = None
            self._row = None
            self._cell = None

    def handle_data(self, data: str) -> None:
        if self._button is not None:
            self._button.append(data)
        if self._bold_stack:
            for buf in reversed(self._bold_stack):
                if buf is not None:
                    buf.append(data)
                    break
        if self._cell is not None:
            self._cell["buf"].append(data)


class SelectParser(HTMLParser):
    """Collect <select> blocks with their options and the selected option."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.selects: list[dict[str, Any]] = []
        self._select: dict[str, Any] | None = None
        self._option: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "select":
            self._select = {
                "action": values.get("data-live-action-param")
                or values.get("data-action-param")
                or "",
                "options": [],
            }
        elif tag == "option" and self._select is not None:
            selected = any(key == "selected" for key, _ in attrs)
            self._option = {"value": values.get("value"), "selected": selected, "text": []}

    def handle_endtag(self, tag: str) -> None:
        if tag == "option" and self._select is not None and self._option is not None:
            self._option["text"] = _clean("".join(self._option["text"])) or ""
            self._select["options"].append(self._option)
            self._option = None
        elif tag == "select" and self._select is not None:
            self.selects.append(self._select)
            self._select = None
            self._option = None

    def handle_data(self, data: str) -> None:
        if self._option is not None:
            self._option["text"].append(data)

    def selected_label(self, action: str) -> str | None:
        for select in self.selects:
            if select["action"] == action:
                return self._pick(select)
        return None

    @staticmethod
    def _pick(select: dict[str, Any]) -> str | None:
        options = select.get("options") or []
        for option in options:
            if option.get("selected") and option.get("text"):
                return option["text"]
        for option in options:
            if option.get("text"):
                return option["text"]
        return None

    def label_by_heuristic(self, kind: str) -> str | None:
        for select in self.selects:
            options = select.get("options") or []
            texts = [option.get("text") or "" for option in options]
            if kind == "season" and texts and all(re.fullmatch(r"\d{4}", t) for t in texts):
                return self._pick(select)
            if kind == "session" and any("FREE PRACTICE" in t.upper() for t in texts) and any(
                "RACE" == t.upper() for t in texts
            ):
                return self._pick(select)
            if kind == "category" and any(t.upper() == "HYPERCAR" for t in texts) and any(
                t.upper() == "LMGT3" for t in texts
            ):
                return self._pick(select)
        return None


# -- store --------------------------------------------------------------------


class WecDeskStore:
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
        raw = _num(self._settings.get("request_timeout_seconds"))
        if raw is None or isinstance(self._settings.get("request_timeout_seconds"), bool):
            value = DEFAULT_TIMEOUT_SECONDS
        else:
            value = int(raw)
        return float(max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value)))

    def _http_error_message(self, source: str, code: int) -> str:
        if code == 404:
            return f"{source}: HTTP 404 (not found — check the race slug or page)"
        if code == 429:
            return f"{source}: HTTP 429 (rate limited; slow down requests)"
        if code in (401, 403):
            return f"{source}: HTTP {code} (blocked or unavailable)"
        if code >= 500:
            return f"{source}: HTTP {code} (upstream server error)"
        return f"{source}: HTTP {code}"

    def _fetch_html(self, source: str, url: str) -> str:
        if not url.startswith(WEC_BASE + "/en/"):
            raise WecDeskError(
                f"{source}: refusing request to an unexpected URL",
                reason="invalid_arguments",
            )
        headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"}
        if self._fetcher is not None:
            try:
                raw = self._fetcher(url, headers)
            except WecDeskError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise WecDeskError(
                    f"{source}: request failed ({type(exc).__name__})", reason="network"
                ) from exc
            if isinstance(raw, (bytes, bytearray)):
                return bytes(raw).decode("utf-8", "replace")
            if isinstance(raw, str):
                return raw
            raise WecDeskError(
                f"{source}: injected fetcher returned an unsupported value",
                reason="bad_upstream_response",
            )
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_seconds()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
        except WecDeskError:
            raise
        except urllib.error.HTTPError as exc:
            raise WecDeskError(
                self._http_error_message(source, int(exc.code)),
                reason="http",
                status=int(exc.code),
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise WecDeskError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc
        if len(body) > MAX_BODY_BYTES:
            raise WecDeskError(f"{source}: response too large", reason="too_large")
        return body.decode("utf-8", "replace")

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
                raise WecDeskError(f"{name} is required", reason="invalid_arguments")
            return None
        if not isinstance(value, str):
            raise WecDeskError(f"{name} must be text", reason="invalid_arguments")
        if _CONTROL_RE.search(value):
            raise WecDeskError(
                f"{name} must not contain control characters", reason="invalid_arguments"
            )
        text = " ".join(value.split())
        if not text:
            if required:
                raise WecDeskError(f"{name} is required", reason="invalid_arguments")
            return None
        if len(text) > max_length:
            raise WecDeskError(
                f"{name} must be {max_length} characters or fewer",
                reason="invalid_arguments",
            )
        return text

    def _limit(self, value: Any, name: str, default: int, maximum: int) -> int:
        if value is None:
            return default
        raw = value.strip() if isinstance(value, str) else value
        if isinstance(raw, bool):
            raise WecDeskError(
                f"{name} must be between 1 and {maximum}", reason="invalid_arguments"
            )
        try:
            number = int(raw)
        except (TypeError, ValueError):
            raise WecDeskError(
                f"{name} must be between 1 and {maximum}", reason="invalid_arguments"
            ) from None
        if isinstance(raw, float) and not raw.is_integer():
            raise WecDeskError(
                f"{name} must be between 1 and {maximum}", reason="invalid_arguments"
            )
        if number < 1 or number > maximum:
            raise WecDeskError(
                f"{name} must be between 1 and {maximum}", reason="invalid_arguments"
            )
        return number

    def _race_slug(self, value: Any) -> str:
        text = self._text(
            value, "race", max_length=MAX_RACE_ARG_LENGTH, required=True
        )
        assert text is not None
        candidate = text
        lowered = candidate.lower()
        if lowered.startswith("http://") or lowered.startswith("https://"):
            try:
                parts = urllib.parse.urlsplit(candidate)
            except ValueError:
                raise WecDeskError(
                    "race must be a race slug such as 'qatar-1812km-2027' or an "
                    "official fiawec.com race page URL",
                    reason="invalid_arguments",
                ) from None
            host = (parts.hostname or "").lower()
            if parts.scheme != "https" or host not in ("www.fiawec.com", "fiawec.com"):
                raise WecDeskError(
                    "race URL must be an https://www.fiawec.com/en/race/<slug> page",
                    reason="invalid_arguments",
                )
            if parts.query or parts.fragment:
                raise WecDeskError(
                    "race URL must not include a query string or fragment",
                    reason="invalid_arguments",
                )
            candidate = parts.path
        if candidate.startswith("/en/race/"):
            candidate = candidate[len("/en/race/"):]
        candidate = candidate.strip("/").lower()
        if candidate.startswith("race/"):
            candidate = candidate[len("race/"):]
        if not _SLUG_RE.fullmatch(candidate):
            raise WecDeskError(
                "race must be a race slug such as 'qatar-1812km-2027' or an "
                "official fiawec.com race page URL",
                reason="invalid_arguments",
            )
        return candidate

    # -- public operations ----------------------------------------------------

    def news(self, *, limit: Any = None) -> dict[str, Any]:
        count = self._limit(limit, "limit", DEFAULT_NEWS_LIMIT, MAX_NEWS_LIMIT)
        results: list[dict[str, str]] = []
        seen: set[str] = set()
        pages_fetched = 0
        for page in range(1, MAX_NEWS_PAGES + 1):
            if len(results) >= count:
                break
            url = WEC_NEWS_URL if page == 1 else f"{WEC_NEWS_URL}?page={page}"
            parser = NewsParser()
            parser.feed(self._fetch_html("WEC news", url))
            parser.close()
            pages_fetched += 1
            items = parser.items()
            new_items = [item for item in items if item["url"] not in seen]
            if not new_items:
                break
            for item in new_items:
                seen.add(item["url"])
                results.append(item)
                if len(results) >= count:
                    break
        results = results[:count]
        note = (
            "Items are parsed from the official fiawec.com news index in page order (newest "
            "first). The index HTML exposes headline links only — no dates or summaries — so "
            "open an article for its date and details. HTML changes on the official site can "
            "break parsing."
        )
        return {
            "ok": True,
            "source": "fiawec",
            "url": WEC_NEWS_URL,
            "limit": count,
            "count": len(results),
            "pages_fetched": pages_fetched,
            "results": results,
            "fetched_at": iso_utc(self._clock()),
            "attribution": ATTRIBUTION,
            "note": note,
            "notes": [note],
        }

    def races(self, *, query: Any = None, limit: Any = None) -> dict[str, Any]:
        query_text = self._text(query, "query", max_length=MAX_QUERY_LENGTH)
        count = self._limit(limit, "limit", DEFAULT_RACES_LIMIT, MAX_RACES_LIMIT)
        parser = RaceLinksParser()
        parser.feed(self._fetch_html("WEC calendar", WEC_HOME_URL))
        parser.close()
        all_races = parser.races
        if not all_races:
            raise WecDeskError(
                "WEC calendar: no season race links were found on the official home page; "
                "the site HTML may have changed",
                reason="bad_upstream_response",
            )
        if query_text:
            needle = query_text.casefold()
            matched = [
                race
                for race in all_races
                if needle in race["name"].casefold()
                or needle in race["slug"].casefold()
                or (race.get("country_code") or "").casefold() == needle
            ]
        else:
            matched = list(all_races)
        years = [r["slug"][-4:] for r in all_races if re.search(r"-\d{4}$", r["slug"])]
        season = max(set(years), key=years.count) if years else None
        results = [
            {
                "name": race["name"],
                "url": race["url"],
                "date": race["date"],
                "country_code": race["country_code"],
                "slug": race["slug"],
            }
            for race in matched[:count]
        ]
        note = (
            "The official site has no /en/calendar page (HTTP 404); this list is parsed from "
            "the official season race links (day, month, country code) in fiawec.com site "
            "navigation. Names are derived from race slugs and dates from the nav day/month "
            "plus the slug year; call wec_race for the official title, circuit, description "
            "and session schedule. Only the current season shown in navigation is returned."
        )
        return {
            "ok": True,
            "source": "fiawec",
            "url": WEC_HOME_URL,
            "season": season,
            "query": query_text,
            "limit": count,
            "total": len(all_races),
            "matched": len(matched),
            "count": len(results),
            "results": results,
            "fetched_at": iso_utc(self._clock()),
            "attribution": ATTRIBUTION,
            "note": note,
            "notes": [note],
        }

    def race(self, *, race: Any = None) -> dict[str, Any]:
        slug = self._race_slug(race)
        url = WEC_RACE_URL_TEMPLATE.format(slug=slug)
        parser = RacePageParser()
        parser.feed(self._fetch_html("WEC race", url))
        parser.close()
        h1 = _clean("".join(parser.h1_parts))
        page_title = _clean("".join(parser.title_parts))
        description = (
            parser.meta.get("description")
            or parser.meta.get("og:description")
            or parser.meta.get("twitter:description")
        )
        event: dict[str, Any] | None = None
        for raw in parser.jsonld:
            try:
                data = json.loads(raw)
            except (ValueError, TypeError):
                continue
            candidates = data if isinstance(data, list) else [data]
            for item in candidates:
                if isinstance(item, dict) and item.get("@type") == "SportsEvent":
                    event = item
                    break
            if event is not None:
                break
        if not h1 and event is None and not page_title:
            raise WecDeskError(
                "WEC race page: could not parse a race title; the official HTML may have changed",
                reason="bad_upstream_response",
            )
        full_name = _clean(event.get("name")) if event else None
        start_timestamp = _clean(event.get("startDate")) if event else None
        end_timestamp = _clean(event.get("endDate")) if event else None
        start_date = None
        end_date = None
        if start_timestamp and re.match(r"^\d{4}-\d{2}-\d{2}", start_timestamp):
            start_date = start_timestamp[:10]
        if end_timestamp and re.match(r"^\d{4}-\d{2}-\d{2}", end_timestamp):
            end_date = end_timestamp[:10]
        location = event.get("location") if isinstance(event, dict) else None
        circuit = None
        address = None
        if isinstance(location, dict):
            circuit = _clean(location.get("name"))
            raw_address = location.get("address")
            if isinstance(raw_address, str):
                address = _clean(raw_address)
            elif isinstance(raw_address, dict):
                address = _clean(
                    " ".join(
                        str(v) for v in raw_address.values() if isinstance(v, str) and v.strip()
                    )
                )
        schedule: list[dict[str, Any]] = []
        if event and isinstance(event.get("subEvent"), list):
            for sub in event["subEvent"]:
                if not isinstance(sub, dict):
                    continue
                name = _clean(sub.get("name"))
                if not name:
                    continue
                schedule.append(
                    {
                        "name": name,
                        "start": _clean(sub.get("startDate")),
                        "end": _clean(sub.get("endDate")),
                    }
                )
        visible = " ".join(" ".join(parser.text_parts).split())
        date_text_match = _DATE_TEXT_RE.search(visible)
        date_text = _clean(date_text_match.group(0)) if date_text_match else None
        name = h1 or (page_title.split(":", 1)[0].strip() if page_title else None) or _slug_name(slug)
        description_short = _short_text(description)
        note = (
            "Parsed from the official fiawec.com race page (title, h1, meta description and "
            "schema.org SportsEvent JSON-LD). JSON-LD start/end dates can span build-up days "
            "and differ from the printed 'From … to …' date range, which is returned in "
            "date_text; session times come from the page JSON-LD. HTML changes can break parsing."
        )
        return {
            "ok": True,
            "source": "fiawec",
            "url": url,
            "slug": slug,
            "name": name,
            "full_name": full_name,
            "title": page_title,
            "date": start_date,
            "end_date": end_date,
            "start_timestamp": start_timestamp,
            "end_timestamp": end_timestamp,
            "date_text": date_text,
            "circuit": circuit,
            "address": address,
            "description_short": description_short,
            "schedule": schedule,
            "fetched_at": iso_utc(self._clock()),
            "attribution": ATTRIBUTION,
            "note": note,
            "notes": [note],
        }

    def standings(self) -> dict[str, Any]:
        html_text = self._fetch_html("WEC standings", WEC_STANDINGS_URL)
        extractor = TableExtractor()
        extractor.feed(html_text)
        extractor.close()
        raw_tables = [
            table
            for table in extractor.tables
            if "table-standing" in table.get("class", "").split()
        ]
        if not raw_tables:
            raise WecDeskError(
                "WEC standings: no standings tables were found on the official page; "
                "the site HTML may have changed",
                reason="bad_upstream_response",
            )
        title_match = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.S | re.I)
        season = None
        if title_match:
            season_match = re.search(r"(\d{4})\s+standings", html.unescape(title_match.group(1)), re.I)
            if season_match:
                season = int(season_match.group(1))
        tables: list[dict[str, Any]] = []
        for index, raw_table in enumerate(raw_tables, 1):
            header_rows = raw_table.get("headers") or []
            headers = header_rows[0] if header_rows else []
            labels: list[str | None] = []
            rounds: list[dict[str, Any]] = []
            round_idxs: list[int] = []
            for i, header in enumerate(headers):
                text = header.get("text") or ""
                slug = None
                for link in header.get("links") or []:
                    slug = _race_slug_from_href(link)
                    if slug:
                        break
                if slug:
                    round_idxs.append(i)
                    round_name = _slug_name(slug)
                    rounds.append(
                        {
                            "slug": slug,
                            "name": round_name,
                            "url": WEC_RACE_URL_TEMPLATE.format(slug=slug),
                            "label": _clean(text),
                        }
                    )
                    labels.append(round_name)
                else:
                    labels.append(_clean(text))
            name_idx = None
            for i, header in enumerate(headers):
                if (header.get("text") or "").strip() in ("Manufacturer", "Team", "Drivers"):
                    name_idx = i
                    break
            if name_idx is None:
                continue
            num_idx = None
            for i, header in enumerate(headers):
                if (header.get("text") or "").strip() in ("N°", "Nº", "No.", "No"):
                    num_idx = i
                    break
            pos_idx = 0
            for i, header in enumerate(headers):
                if (header.get("text") or "").strip().lower().rstrip(".") == "pos":
                    pos_idx = i
                    break
            total_idx = len(headers) - 1
            for i, header in enumerate(headers):
                low = (header.get("text") or "").strip().lower()
                if "total" in low and "point" in low:
                    total_idx = i
                    break
            rows: list[dict[str, Any]] = []
            for raw_row in raw_table.get("rows") or []:
                cells = [cell.get("text") or "" for cell in raw_row]

                def at(idx: int | None) -> str | None:
                    if idx is None or idx < 0 or idx >= len(cells):
                        return None
                    value = cells[idx]
                    return value if value != "" else None

                name = at(name_idx)
                if not name:
                    continue
                pos_raw = at(pos_idx)
                pos: Any = pos_raw
                if pos_raw is not None and re.fullmatch(r"\d+", pos_raw):
                    pos = int(pos_raw)
                total_raw = at(total_idx)
                total_points: Any = total_raw
                if total_raw is not None and re.fullmatch(r"-?\d+", total_raw):
                    total_points = int(total_raw)
                row: dict[str, Any] = {
                    "pos": pos,
                    "name": name,
                    "round_points": [at(i) for i in round_idxs],
                    "total_points": total_points,
                }
                if num_idx is not None:
                    row["number"] = at(num_idx)
                rows.append(row)
            tables.append(
                {
                    "title": raw_table.get("button")
                    or raw_table.get("heading")
                    or f"Standings table {index}",
                    "headers": labels,
                    "rounds": rounds,
                    "row_count": len(rows),
                    "rows": rows,
                }
            )
        if not tables:
            raise WecDeskError(
                "WEC standings: tables were found but none had a recognizable championship "
                "layout; the site HTML may have changed",
                reason="bad_upstream_response",
            )
        note = (
            "Server-rendered HTML tables from the official standings page for the default "
            "season shown there (2026 at verification). The season/category selectors are "
            "JavaScript live components and are not switchable here. Round columns are "
            "matched to race pages; 'round_points' keeps the site's raw cell text (e.g. "
            "'36 +1'). Verify ties and penalties on the official page."
        )
        return {
            "ok": True,
            "source": "fiawec",
            "url": WEC_STANDINGS_URL,
            "season": season,
            "count": len(tables),
            "tables": tables,
            "fetched_at": iso_utc(self._clock()),
            "attribution": ATTRIBUTION,
            "note": note,
            "notes": [note],
        }

    def results(self) -> dict[str, Any]:
        html_text = self._fetch_html("WEC results", WEC_RESULTS_URL)
        extractor = TableExtractor()
        extractor.feed(html_text)
        extractor.close()
        raw_tables = [
            table
            for table in extractor.tables
            if "table-standing" in table.get("class", "").split()
        ]
        if not raw_tables:
            raise WecDeskError(
                "WEC results: no results table was found on the official page; "
                "the site HTML may have changed",
                reason="bad_upstream_response",
            )
        raw_table = raw_tables[0]
        header_rows = raw_table.get("headers") or []
        headers = header_rows[0] if header_rows else []
        header_labels = [cell.get("text") or "" for cell in headers]

        def find_header(*names: str) -> int | None:
            for i, label in enumerate(header_labels):
                normalized = " ".join(label.lower().split())
                if normalized in names:
                    return i
            return None

        team_idx = find_header("team")
        if team_idx is None:
            raise WecDeskError(
                "WEC results: results table layout changed (no Team column found)",
                reason="bad_upstream_response",
            )
        column_map = {
            "pos": find_header("pos.", "pos"),
            "number": find_header("n°", "nº", "no.", "no"),
            "team": team_idx,
            "laps": find_header("laps"),
            "total_time": find_header("total time"),
            "gap": find_header("gap"),
            "interval": find_header("interval"),
            "avg_kmh": find_header("avg. (km/h)", "avg (km/h)"),
            "best_lap": find_header("best lap"),
            "on": find_header("on"),
        }
        rows: list[dict[str, Any]] = []
        for raw_row in raw_table.get("rows") or []:
            cells = [cell.get("text") or "" for cell in raw_row]

            def at(idx: int | None) -> str | None:
                if idx is None or idx < 0 or idx >= len(cells):
                    return None
                value = cells[idx]
                return value if value != "" else None

            team = at(team_idx)
            if not team:
                continue
            row: dict[str, Any] = {}
            for key, idx in column_map.items():
                value = at(idx)
                if key == "pos" and value is not None and re.fullmatch(r"\d+", value):
                    value = int(value)
                row[key] = value
            rows.append(row)
        selects = SelectParser()
        selects.feed(html_text)
        selects.close()
        season = selects.selected_label("changeSeason") or selects.label_by_heuristic("season")
        event = selects.selected_label("changeRace") or None
        session = selects.selected_label("sessionChanged") or selects.label_by_heuristic("session")
        category = selects.selected_label("changeCategory") or selects.label_by_heuristic("category")
        table_title = raw_table.get("heading")
        if season is None or event is None or session is None or category is None:
            # Heuristic fallbacks only label missing selects; leave honest None values.
            pass
        note = (
            "Server-rendered default view of the official results page. Its season/event/"
            "session/category selectors are JavaScript live components (not switchable by URL "
            "here), so the tool reports whichever selection the page rendered by default; "
            "'event' is the selector's country label because the page HTML does not include "
            "the full event name. Results are final classifications as published by the FIA WEC."
        )
        return {
            "ok": True,
            "source": "fiawec",
            "url": WEC_RESULTS_URL,
            "season": season,
            "event": event,
            "session": session,
            "category": category,
            "table_title": table_title,
            "headers": header_labels,
            "count": len(rows),
            "results": rows,
            "fetched_at": iso_utc(self._clock()),
            "attribution": ATTRIBUTION,
            "note": note,
            "notes": [note],
        }

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": PLUGIN_VERSION,
            "toolset": TOOLSET,
            "tools": [
                "wec_status",
                "wec_news",
                "wec_races",
                "wec_race",
                "wec_standings",
                "wec_results",
            ],
            "verified_on": VERIFIED_ON,
            "keyless": True,
            "sources": {
                "official_news_html": {
                    "verified": True,
                    "verified_on": VERIFIED_ON,
                    "url": WEC_NEWS_URL,
                    "robots": WEC_ROBOTS_NOTE,
                    "note": (
                        "HTTP 200; article headline links in page order (10 per page, ?page=2 "
                        "next). No dates or summaries are present in the index HTML."
                    ),
                },
                "official_race_pages": {
                    "verified": True,
                    "verified_on": VERIFIED_ON,
                    "url_template": WEC_RACE_URL_TEMPLATE,
                    "robots": WEC_ROBOTS_NOTE,
                    "note": (
                        "HTTP 200 for /en/race/qatar-1812km-2027; title, h1, meta description "
                        "and schema.org SportsEvent JSON-LD (dates, circuit, sub-events)."
                    ),
                },
                "official_calendar_links": {
                    "verified": True,
                    "verified_on": VERIFIED_ON,
                    "url": WEC_HOME_URL,
                    "robots": WEC_ROBOTS_NOTE,
                    "note": (
                        "/en/calendar returns HTTP 404. The season race list (9 races for 2027 "
                        "at verification) is parsed from the official season race links in "
                        "site navigation, which carry day/month and country code."
                    ),
                },
                "official_standings_html": {
                    "verified": True,
                    "verified_on": VERIFIED_ON,
                    "url": WEC_STANDINGS_URL,
                    "robots": WEC_ROBOTS_NOTE,
                    "note": (
                        "HTTP 200; server-rendered HTML tables for the default season (2026 at "
                        "verification): Hypercar manufacturers/drivers and LMGT3 teams/drivers."
                    ),
                },
                "official_results_html": {
                    "verified": True,
                    "verified_on": VERIFIED_ON,
                    "url": WEC_RESULTS_URL,
                    "robots": WEC_ROBOTS_NOTE,
                    "note": (
                        "HTTP 200; server-rendered results table for the page's default "
                        "season/event/session/category selection (Hypercar - Final at verification)."
                    ),
                },
                "openwec_api": {
                    "verified": False,
                    "used": False,
                    "url": OPENWEC_API,
                    "note": OPENWEC_NOTE,
                },
            },
            "endpoints": {
                "news": WEC_NEWS_URL,
                "news_page": WEC_NEWS_URL + "?page={page}",
                "races": WEC_HOME_URL,
                "race": WEC_RACE_URL_TEMPLATE,
                "standings": WEC_STANDINGS_URL,
                "results": WEC_RESULTS_URL,
                "robots": WEC_ROBOTS_URL,
            },
            "availability": {
                "news": True,
                "calendar": "official season race links (HTML; no /en/calendar page)",
                "race_page": True,
                "standings": "official HTML tables (default season view)",
                "results": "official HTML table (default selection view)",
                "official_timing_json": False,
                "standings_or_results_link_only": False,
            },
            "limits": {
                "news_limit_default": DEFAULT_NEWS_LIMIT,
                "news_limit_max": MAX_NEWS_LIMIT,
                "news_pages_max": MAX_NEWS_PAGES,
                "races_limit_default": DEFAULT_RACES_LIMIT,
                "races_limit_max": MAX_RACES_LIMIT,
                "query_max_chars": MAX_QUERY_LENGTH,
                "race_arg_max_chars": MAX_RACE_ARG_LENGTH,
                "short_text_max_chars": SHORT_TEXT_CHARS,
                "request_timeout_seconds_min": MIN_TIMEOUT_SECONDS,
                "request_timeout_seconds_max": MAX_TIMEOUT_SECONDS,
                "max_body_bytes": MAX_BODY_BYTES,
            },
            "limitations": [
                "No free official WEC timing or results JSON API was verified; OpenWEC "
                "(api.openwec.com) is proprietary ('all rights reserved, no use without "
                "agreement') and is not called.",
                "Live timing is a FIAWEC+ subscription / official app service and is not bypassed.",
                "The official site is server-rendered HTML only for these views: parsing uses "
                "html.parser with no JS renderer; site redesigns can break parsers (errors say so).",
                "The standings and results pages are JavaScript live components for switching "
                "season/event/session/category; tools parse only the default selection rendered "
                "in HTML (2026 standings and Hypercar - Final at verification).",
                "The news index HTML has no dates or summaries; wec_news returns title + URL only.",
                "The official calendar has no /en/calendar page (404); wec_races parses the "
                "current-season race links from site navigation, so race names are slug-derived "
                "and only the season shown in navigation is listed.",
                "Official pages are third-party content subject to change; verify decisions "
                "(tickets, travel, results) on fiawec.com.",
            ],
            "attribution": ATTRIBUTION,
            "robots_url": WEC_ROBOTS_URL,
            "terms_urls": {
                "official": WEC_BASE,
                "legal_terms": f"{WEC_BASE}/en/page/mentions-legales-1",
                "privacy": f"{WEC_BASE}/en/page/privacy-policy",
            },
            "notes": [
                "Verified live 2027-01-02: /en/news, /en/race/qatar-1812km-2027, "
                "/en/page/manufacturers-classification and /en/page/resultats-1 all returned "
                "HTTP 200; /en/calendar, /en/standings and /en/results returned HTTP 404.",
                "robots.txt allows the full public site (User-agent: * / Allow: /). Low-volume "
                "single-request lookups only (news may fetch page 2 when limit > page 1 items).",
                "OpenWEC API is not used; its license forbids use without agreement.",
                OPENWEC_NOTE,
                "Stdlib only (urllib + html.parser), HTTPS with timeout, descriptive User-Agent, "
                "4 MiB response cap; no telemetry, subprocesses, files or extra dependencies.",
            ],
        }
