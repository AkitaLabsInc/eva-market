"""Niagara Falls Rankin Innovation Hub site reader (nf-innovation-hub plugin).

Concept front-desk reader for https://nfinnovationhub.ca, live-verified on
2027-01-02:

- Events: ``GET /events/`` server-renders Modern Events Calendar (MEC) cards
  (``<article class="mec-event-article">``). The MEC ``mec/v1`` REST API
  returns ``[]`` on this site, so it is deliberately NOT used; the HTML cards
  are parsed with stdlib ``html.parser`` instead.
- Programs: ``GET /wp-json/wp/v2/pages?per_page=100`` — children of the
  ``programs`` page (Ignite, Elevate, Bloom by MWM) plus the top-level
  E=STEAM / Blue Ocean Angels pages when present, with ``-apply`` child
  pages as their apply URLs.
- News: ``GET /wp-json/wp/v2/media-article`` posts.
- Contact / tour: ``GET /contact/`` and ``GET /book-a-tour/`` are parsed
  live (hours, phone, address, department contacts with ``mailto:`` links,
  contact-form categories, social links, tour form fields/options).
  Department names/emails are never hardcoded here — they are read from the
  page at fetch time.
- Search: ``GET /wp-json/wp/v2/search``.

The plugin is strictly READ-ONLY: it only sends HTTPS GET requests to the
single allowed host ``nfinnovationhub.ca`` (enforced before every request)
and never submits any Hub form. Booking/contacting happens on the Hub site.

Transport mirrors the other first-party desks: primary path is Eva's
``services.http.request`` (``HttpService``), with an injected ``fetcher``
hook for offline tests (gdelt-desk style) and a guarded stdlib ``urllib``
fallback when no SDK HTTP service is present. Parsed results are cached in
profile plugin state for ``cache_ttl_seconds`` (default 300; 0 disables);
a failed refresh serves the last cached reading labelled ``stale``.
"""
from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, time as dt_time
from html.parser import HTMLParser
from typing import Any, Callable

try:  # America/Toronto is the Hub's local zone; fall back to UTC if tzdata is absent.
    from zoneinfo import ZoneInfo

    LOCAL_TZ = ZoneInfo("America/Toronto")
except Exception:  # noqa: BLE001 - zoneinfo data unavailable
    LOCAL_TZ = UTC

VERSION = "0.1.0"
USER_AGENT = "EvaRankinHub/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
BASE_URL = "https://nfinnovationhub.ca"
ALLOWED_HOSTS = frozenset({"nfinnovationhub.ca"})
VERIFIED_AT = "2027-01-02"
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_EXCERPT_LENGTH = 500
MAX_TITLE_LENGTH = 300

EVENTS_URL = f"{BASE_URL}/events/"
CONTACT_URL = f"{BASE_URL}/contact/"
TOUR_URL = f"{BASE_URL}/book-a-tour/"
PROGRAMS_URL = f"{BASE_URL}/programs/"
PAGES_ENDPOINT = f"{BASE_URL}/wp-json/wp/v2/pages"
NEWS_ENDPOINT = f"{BASE_URL}/wp-json/wp/v2/media-article"
SEARCH_ENDPOINT = f"{BASE_URL}/wp-json/wp/v2/search"

DEFAULT_CACHE_TTL = 300
DEFAULT_TIMEOUT = 20
DEFAULT_EVENT_LIMIT = 10
MAX_EVENT_LIMIT = 50
DEFAULT_NEWS_LIMIT = 5
MAX_NEWS_LIMIT = 50
NEWS_FETCH_LIMIT = 50
DEFAULT_SEARCH_LIMIT = 10
MAX_SEARCH_LIMIT = 100
MAX_QUERY_LENGTH = 300

# Top-level program pages that live outside /programs/ (verified on the site
# 2027-01-02). Included only when the pages endpoint actually returns them.
EXTRA_PROGRAM_SLUGS = ("esteam", "blueoceanangels", "protohype")

DEFAULTS: dict[str, Any] = {
    "cache_ttl_seconds": DEFAULT_CACHE_TTL,
    "request_timeout_seconds": DEFAULT_TIMEOUT,
}

CACHE_KEYS = {
    "events": "feed.cache.events",
    "programs": "feed.cache.programs",
    "news": "feed.cache.news",
    "contact": "feed.cache.contact",
    "tour": "feed.cache.tour",
}

CAVEATS = [
    "Read-only reader: hub tools only fetch public pages on nfinnovationhub.ca and never submit the Hub's contact or tour forms — booking and contacting happen on the Hub site.",
    "Event dates/times come from the MEC cards rendered on /events/; starts_at is best-effort (America/Toronto) and is null when the card's date label cannot be parsed. Unparseable dates are kept, not invented.",
    "Contact hours, phone, address and department contacts are parsed live from /contact/ at fetch time and may change when the Hub updates the page; nothing is hardcoded.",
    "Program apply URLs are listed only when an apply child page exists in wp-json; null means no apply page was found, not that applications are closed.",
    "Parsed results are cached in profile plugin state for cache_ttl_seconds (default 300 s, 0 disables); a failed refresh with an expired cache serves the last reading labelled stale=true with cache_error.",
    "Data is as published on nfinnovationhub.ca at fetch time and may lag the Hub's own schedule; always confirm details at the linked page.",
]

Fetcher = Callable[[str, dict[str, str]], Any]


class RankinError(RuntimeError):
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


def _strip_html(value: Any, *, max_length: int | None = None) -> str | None:
    """Strip tags/entities from a WP rendered field, collapse whitespace, cap length."""
    if value is None:
        return None
    text = re.sub(r"<[^>]*>", " ", str(value))
    text = html.unescape(text)
    text = " ".join(text.split())
    if not text:
        return None
    if max_length is not None and len(text) > max_length:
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


def _check_fetch_url(url: str, *, source: str) -> str:
    """Refuse anything but HTTPS URLs on the single allowed host."""
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise RankinError(f"{source}: invalid URL.", reason="refused") from exc
    host = (parsed.hostname or "").lower().rstrip(".")
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or port is not None and port != 443
        or host not in ALLOWED_HOSTS
    ):
        raise RankinError(
            f"{source}: refusing to fetch a URL outside the allowed host "
            f"({', '.join(sorted(ALLOWED_HOSTS))}).",
            reason="refused",
        )
    return url


def _http_error_detail(body: bytes) -> str:
    if not body:
        return ""
    text = body.decode("utf-8", "replace").strip()
    if not text:
        return ""
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        return (_strip_html(text) or "")[:200]
    if isinstance(payload, dict):
        for key in ("message", "detail", "description", "error"):
            value = _strip_html(payload.get(key))
            if value:
                return value[:200]
    return (_strip_html(text) or "")[:200]


# ── tiny DOM over html.parser (stdlib only) ────────────────────────────────────

_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "source", "track", "wbr",
})


class _Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: dict[str, str], parent: "_Node | None") -> None:
        self.tag = tag
        self.attrs = attrs
        self.children: list[Any] = []  # _Node | str
        self.parent = parent

    def has_class(self, name: str) -> bool:
        return name in (self.attrs.get("class") or "").split()


class _DomBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("[document]", {}, None)
        self._stack: list[_Node] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = _Node(tag, {k: (v or "") for k, v in attrs}, self._stack[-1])
        self._stack[-1].children.append(node)
        if tag not in _VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = _Node(tag, {k: (v or "") for k, v in attrs}, self._stack[-1])
        self._stack[-1].children.append(node)

    def handle_endtag(self, tag: str) -> None:
        for depth in range(len(self._stack) - 1, 0, -1):
            if self._stack[depth].tag == tag:
                del self._stack[depth:]
                return

    def handle_data(self, data: str) -> None:
        if data:
            self._stack[-1].children.append(data)


def _parse_dom(html_text: str) -> _Node:
    builder = _DomBuilder()
    builder.feed(html_text)
    builder.close()
    return builder.root


def _iter_nodes(node: _Node) -> list[_Node]:
    out: list[_Node] = []

    def walk(current: _Node) -> None:
        for child in current.children:
            if isinstance(child, _Node):
                out.append(child)
                walk(child)

    walk(node)
    return out


def _node_text(node: _Node | None, *, br: str = " ") -> str:
    if node is None:
        return ""
    parts: list[str] = []

    def walk(current: _Node) -> None:
        for child in current.children:
            if isinstance(child, str):
                parts.append(child)
            elif child.tag == "br":
                parts.append(br)
            elif child.tag in ("script", "style", "svg"):
                continue
            else:
                walk(child)

    walk(node)
    if br == "\n":
        lines = [" ".join(line.split()) for line in "".join(parts).split("\n")]
        return "\n".join(line for line in lines if line)
    return " ".join("".join(parts).split())


def _first(node: _Node, predicate: Callable[[_Node], bool]) -> _Node | None:
    for candidate in _iter_nodes(node):
        if predicate(candidate):
            return candidate
    return None


def _find_all(node: _Node, predicate: Callable[[_Node], bool]) -> list[_Node]:
    return [candidate for candidate in _iter_nodes(node) if predicate(candidate)]


def _ancestor(node: _Node, predicate: Callable[[_Node], bool]) -> _Node | None:
    current = node.parent
    while current is not None:
        if predicate(current):
            return current
        current = current.parent
    return None


# ── event date parsing ─────────────────────────────────────────────────────────

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_WEEKDAYS = {
    "mon", "monday", "tue", "tues", "tuesday", "wed", "wednesday", "thu",
    "thur", "thurs", "thursday", "fri", "friday", "sat", "saturday",
    "sun", "sunday",
}


def _parse_time_of_day(text: str | None) -> dt_time | None:
    if not text:
        return None
    match = re.search(r"(\d{1,2})(?::(\d{2}))?\s*([AaPp]\.?[Mm]\.?)?", text)
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    meridiem = (match.group(3) or "").lower().replace(".", "")
    if meridiem in ("am", "pm"):
        if not 1 <= hour <= 12:
            return None
        if meridiem == "am":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
    if hour > 23 or minute > 59:
        return None
    return dt_time(hour, minute)


def _parse_starts_at(
    date_label: str | None,
    start_time_label: str | None,
    toggle_ym: str | None,
    now_ts: float,
) -> datetime | None:
    """Best-effort starts_at from a MEC date label; None when unparseable.

    Year resolution: an explicit 4-digit year in the label wins, then the
    article's ``mec-toggle-YYYYMM`` class when its month matches, then the
    current year — rolling forward one year only when the inferred date is
    more than ~6 months in the past (e.g. a January label scraped in
    December). Timezone is America/Toronto.
    """
    if not date_label:
        return None
    try:
        now_local = datetime.fromtimestamp(float(now_ts), tz=LOCAL_TZ)
    except (OverflowError, OSError, ValueError):
        now_local = datetime.now(tz=LOCAL_TZ)

    text = date_label.strip()
    day = month = year = None
    iso = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text)
    if iso:
        year, month, day = (int(part) for part in iso.groups())
    else:
        tokens = [t.strip(",.") for t in re.split(r"\s+", text.lower()) if t.strip(",.")]
        for token in tokens:
            if token in _MONTHS and month is None:
                month = _MONTHS[token]
            elif re.fullmatch(r"\d{4}", token) and year is None:
                year = int(token)
            elif re.fullmatch(r"\d{1,2}(?:st|nd|rd|th)?", token) and day is None:
                day = int(re.match(r"\d{1,2}", token).group(0))  # type: ignore[union-attr]
        if month is None or day is None:
            return None

    explicit_year = year is not None
    if year is None and toggle_ym and re.fullmatch(r"\d{6}", toggle_ym):
        toggle_year, toggle_month = int(toggle_ym[:4]), int(toggle_ym[4:])
        if toggle_month == month:
            year = toggle_year
            explicit_year = True
    if year is None:
        year = now_local.year

    tod = _parse_time_of_day(start_time_label) or dt_time(0, 0)
    try:
        parsed = datetime.combine(datetime(year, month, day).date(), tod, tzinfo=LOCAL_TZ)
    except ValueError:
        return None
    if not explicit_year and (now_local - parsed).days > 183:
        try:
            parsed = parsed.replace(year=year + 1)
        except ValueError:
            return None
    return parsed


def _event_starts_at_iso(parsed: datetime | None) -> str | None:
    return parsed.isoformat(timespec="seconds") if parsed is not None else None


# ── HTML page parsers ──────────────────────────────────────────────────────────


def parse_event_cards(html_text: str, *, now_ts: float) -> list[dict[str, Any]]:
    """Parse MEC event cards from the /events/ page HTML (stdlib parser)."""
    root = _parse_dom(html_text)
    articles = _find_all(
        root, lambda n: n.tag == "article" and n.has_class("mec-event-article")
    )
    events: list[dict[str, Any]] = []
    for index, article in enumerate(articles):
        title_node = _first(
            article,
            lambda n: n.tag in ("h2", "h3") and n.has_class("mec-event-title"),
        )
        title_link = _first(title_node, lambda n: n.tag == "a") if title_node else None
        if title_link is None:
            title_link = _first(
                article,
                lambda n: n.tag == "a" and n.has_class("mec-color-hover"),
            )
        title = _clean(_node_text(title_link or title_node)) or "(untitled)"
        url = _valid_http_url(title_link.attrs.get("href")) if title_link else None
        if title_link is None:
            image_link = _first(
                article,
                lambda n: n.tag == "a" and _first(n, lambda c: c.tag == "img") is not None,
            )
            url = _valid_http_url(image_link.attrs.get("href")) if image_link else None

        image_url = None
        image_node = _first(article, lambda n: n.has_class("mec-event-image"))
        img = _first(image_node or article, lambda n: n.tag == "img")
        if img is not None:
            image_url = _valid_http_url(img.attrs.get("src") or img.attrs.get("data-src"))

        date_node = _first(article, lambda n: n.has_class("mec-start-date-label"))
        if date_node is None:
            date_node = _first(article, lambda n: n.has_class("mec-event-d"))
        date_label = _clean(_node_text(date_node))

        start_time_node = _first(article, lambda n: n.has_class("mec-start-time"))
        end_time_node = _first(article, lambda n: n.has_class("mec-end-time"))
        start_time = _clean(_node_text(start_time_node))
        end_time = _clean(_node_text(end_time_node))
        if start_time and end_time:
            time_label: str | None = f"{start_time} - {end_time}"
        elif start_time or end_time:
            time_label = start_time or end_time
        else:
            time_details = _first(article, lambda n: n.has_class("mec-time-details"))
            time_label = _clean(_node_text(time_details))

        venue_name: str | None = None
        venue_address: str | None = None
        venue_wrap = _first(article, lambda n: n.has_class("mec-venue-details"))
        address_node = _first(article, lambda n: n.has_class("mec-event-address"))
        if address_node is not None:
            venue_address = _clean(_node_text(address_node))
        if venue_wrap is not None:
            for child in venue_wrap.children:
                if isinstance(child, _Node) and child.tag == "span":
                    venue_name = _clean(_node_text(child))
                    break
        venue_parts: list[str] = []
        for part in (venue_name, venue_address):
            if part and part not in venue_parts:
                venue_parts.append(part)
        venue = ", ".join(venue_parts) or None

        excerpt: str | None = None
        desc_node = _first(article, lambda n: n.has_class("mec-event-description"))
        if desc_node is not None:
            excerpt = _clean(_node_text(desc_node))
            if excerpt:
                excerpt = re.sub(r"\s*\.\.\.$", "", excerpt).strip() or None
                if excerpt and len(excerpt) > MAX_EXCERPT_LENGTH:
                    excerpt = excerpt[: MAX_EXCERPT_LENGTH - 1].rstrip() + "…"

        organizer_node = _first(article, lambda n: n.has_class("mec-organizer-item"))
        organizer = _clean(_node_text(organizer_node))

        toggle_match = re.search(r"mec-toggle-(\d{6})", article.attrs.get("class") or "")
        toggle_ym = toggle_match.group(1) if toggle_match else None
        starts_at = _parse_starts_at(date_label, start_time, toggle_ym, now_ts)

        events.append({
            "title": title,
            "url": url,
            "date_label": date_label,
            "starts_at": _event_starts_at_iso(starts_at),
            "time_label": time_label,
            "venue": venue,
            "excerpt": excerpt,
            "organizer": organizer,
            "image_url": image_url,
            "_sort_index": index,
            "_starts_dt": starts_at.isoformat(timespec="seconds") if starts_at else None,
        })

    events.sort(key=lambda e: (e["_starts_dt"] is None, e["_starts_dt"] or "", e["_sort_index"]))
    for event in events:
        del event["_sort_index"]
        del event["_starts_dt"]
    return events


def parse_form_fields(form: _Node, root: _Node) -> list[dict[str, Any]]:
    """Extract visible fields from an Elementor form, live from the markup."""
    labels_by_for: dict[str, str] = {}
    for label in _find_all(root, lambda n: n.tag == "label"):
        target = label.attrs.get("for")
        text = _clean(_node_text(label))
        if target and text:
            labels_by_for[target] = text

    fields: list[dict[str, Any]] = []
    by_name: dict[str, dict[str, Any]] = {}

    def group_label(node: _Node) -> str | None:
        group = _ancestor(node, lambda n: n.has_class("elementor-field-group"))
        if group is not None:
            label_node = _first(
                group,
                lambda n: n.tag == "label" and n.has_class("elementor-field-label"),
            )
            text = _clean(_node_text(label_node))
            if text:
                return text
        node_id = node.attrs.get("id")
        if node_id and labels_by_for.get(node_id):
            return labels_by_for[node_id]
        placeholder = _clean(node.attrs.get("placeholder"))
        if placeholder:
            return placeholder.rstrip("*").strip() or None
        return None

    for node in _iter_nodes(form):
        if node.tag == "input":
            field_type = (node.attrs.get("type") or "text").lower()
            if field_type in ("hidden", "submit", "button", "image", "reset"):
                continue
            style = (node.attrs.get("style") or "").replace(" ", "").lower()
            if "display:none" in style:
                continue  # honeypot / hidden trap field
        elif node.tag in ("select", "textarea"):
            field_type = node.tag
        else:
            continue

        name = node.attrs.get("name") or node.attrs.get("id") or field_type
        required = "required" in node.attrs

        if field_type in ("checkbox", "radio"):
            existing = by_name.get(name)
            if existing is None:
                existing = {
                    "name": name,
                    "label": group_label(node),
                    "type": field_type,
                    "required": required,
                    "options": [],
                }
                by_name[name] = existing
                fields.append(existing)
            option_text = None
            node_id = node.attrs.get("id")
            if node_id and labels_by_for.get(node_id):
                option_text = labels_by_for[node_id]
            value = _clean(node.attrs.get("value")) or option_text
            if value and value not in existing["options"]:
                existing["options"].append(value)
            existing["required"] = existing["required"] or required
            continue

        field: dict[str, Any] = {
            "name": name,
            "label": group_label(node),
            "type": field_type,
            "required": required,
        }
        if node.tag == "select":
            options: list[str] = []
            for opt in _find_all(node, lambda n: n.tag == "option"):
                if not (opt.attrs.get("value") or "").strip():
                    continue  # placeholder option ("Select a time", ...)
                text = _clean(_node_text(opt))
                if text and text not in options:
                    options.append(text)
            field["options"] = options
        fields.append(field)
        by_name[name] = field
    return fields


def _first_form(root: _Node) -> _Node | None:
    return _first(root, lambda n: n.tag == "form")


def _select_categories(fields: list[dict[str, Any]]) -> list[str]:
    selects = [f for f in fields if f.get("type") == "select" and f.get("options")]
    for field in selects:
        haystack = f"{field.get('label') or ''} {field.get('name') or ''}".lower()
        if "help" in haystack or "how can we help" in haystack:
            return list(field["options"])
    return list(selects[0]["options"]) if selects else []


def parse_contact_page(html_text: str) -> dict[str, Any]:
    """Parse hours/phone/address/departments/categories/socials from /contact/."""
    root = _parse_dom(html_text)
    hours = phone = address = None

    for wrapper in _find_all(root, lambda n: n.has_class("elementor-icon-box-wrapper")):
        title_node = _first(wrapper, lambda n: n.has_class("elementor-icon-box-title"))
        desc_node = _first(wrapper, lambda n: n.has_class("elementor-icon-box-description"))
        title = (_clean(_node_text(title_node)) or "").lower()
        desc_raw = _node_text(desc_node, br="\n")
        segments = [line.strip().rstrip(",;").strip() for line in desc_raw.split("\n")]
        desc = "; ".join(segment for segment in segments if segment) or None
        if not desc:
            continue
        if "hour" in title and hours is None:
            hours = desc
        elif ("call" in title or "phone" in title) and phone is None:
            phone = desc
        elif ("location" in title or "address" in title) and address is None:
            address = desc

    if phone is None:
        tel_link = _first(root, lambda n: n.tag == "a" and (n.attrs.get("href") or "").startswith("tel:"))
        if tel_link is not None:
            phone = _clean(tel_link.attrs.get("href", "")[4:]) or _clean(_node_text(tel_link))
    if phone is None:
        match = re.search(r"\(\d{3}\)\s*\d{3}-\d{4}", _node_text(root))
        phone = match.group(0) if match else None

    departments: list[dict[str, Any]] = []
    seen_emails: set[str] = set()
    for wrapper in _find_all(root, lambda n: n.has_class("elementor-image-box-wrapper")):
        mailto = _first(
            wrapper,
            lambda n: n.tag == "a" and (n.attrs.get("href") or "").lower().startswith("mailto:"),
        )
        if mailto is None:
            continue
        email = (mailto.attrs.get("href") or "")[7:].split("?")[0].strip().lower() or None
        if email and email in seen_emails:
            continue
        if email:
            seen_emails.add(email)
        name_node = _first(wrapper, lambda n: n.has_class("elementor-image-box-title"))
        name = _clean(_node_text(name_node))
        if not name:
            continue
        desc_node = _first(wrapper, lambda n: n.has_class("elementor-image-box-description"))
        role: str | None = None
        if desc_node is not None:
            strong = _first(desc_node, lambda n: n.tag == "strong")
            role = _clean(_node_text(strong))
            if role is None:
                text = _clean(_node_text(desc_node))
                if text and email:
                    text = text.replace(email, "").strip(" ·|-")
                    role = text or None
        departments.append({"name": name, "role": role, "email": email})

    form_categories: list[str] = []
    form = _first_form(root)
    if form is not None:
        form_categories = _select_categories(parse_form_fields(form, root))

    socials: list[dict[str, Any]] = []
    seen_social_urls: set[str] = set()
    for anchor in _find_all(root, lambda n: n.tag == "a" and n.has_class("elementor-social-icon")):
        url = _valid_http_url(anchor.attrs.get("href"))
        if not url or url in seen_social_urls:
            continue
        seen_social_urls.add(url)
        network = None
        for token in (anchor.attrs.get("class") or "").split():
            if token.startswith("elementor-social-icon-") and token != "elementor-social-icon":
                suffix = token[len("elementor-social-icon-"):]
                suffix = suffix.removesuffix("-in").removesuffix("-f")
                network = suffix or None
                break
        if network is None:
            network = (_clean(anchor.attrs.get("aria-label")) or "").lower() or None
        socials.append({"network": network, "url": url})

    return {
        "hours": hours,
        "phone": phone,
        "address": address,
        "departments": departments,
        "form_categories": form_categories,
        "socials": socials,
    }


def parse_tour_page(html_text: str) -> dict[str, Any]:
    """Parse booking URL, spaces, time options and form fields from /book-a-tour/."""
    root = _parse_dom(html_text)
    form = _first_form(root)
    fields = parse_form_fields(form, root) if form is not None else []

    checkbox_fields = [f for f in fields if f.get("type") == "checkbox" and f.get("options")]
    spaces: list[str] = []
    preferred: list[str] = list(checkbox_fields[0]["options"]) if checkbox_fields else []
    for field in checkbox_fields:
        haystack = f"{field.get('label') or ''} {field.get('name') or ''}".lower()
        if "area" in haystack or "see" in haystack or "interest" in haystack or "space" in haystack:
            preferred = list(field["options"])
            break
    for option in preferred:
        if option not in spaces:
            spaces.append(option)

    preferred_time_options: list[str] = []
    for field in fields:
        if field.get("type") != "select":
            continue
        haystack = f"{field.get('label') or ''} {field.get('name') or ''}".lower()
        if "time" in haystack:
            preferred_time_options = list(field.get("options") or [])
            break

    return {
        "booking_url": TOUR_URL,
        "spaces": spaces,
        "preferred_time_options": preferred_time_options,
        "form_fields": fields,
    }


# ── wp-json parsers ────────────────────────────────────────────────────────────


def _wp_title(raw: Any) -> str | None:
    if isinstance(raw, dict):
        return _strip_html(raw.get("rendered"), max_length=MAX_TITLE_LENGTH)
    return _strip_html(raw, max_length=MAX_TITLE_LENGTH)


def _wp_excerpt(raw: Any) -> str | None:
    if isinstance(raw, dict):
        return _strip_html(raw.get("rendered"), max_length=MAX_EXCERPT_LENGTH)
    return _strip_html(raw, max_length=MAX_EXCERPT_LENGTH)


def parse_programs(pages: Any) -> list[dict[str, Any]]:
    """Programs from wp-json pages: /programs/ children + known top-level pages."""
    if not isinstance(pages, list):
        raise RankinError(
            "Programs: unexpected response (expected a JSON list of pages).",
            reason="bad_upstream_response",
        )
    by_id: dict[Any, dict[str, Any]] = {}
    for page in pages:
        if isinstance(page, dict) and page.get("id") is not None:
            by_id[page["id"]] = page

    root_page = next(
        (p for p in pages if isinstance(p, dict) and p.get("slug") == "programs"),
        None,
    )
    program_pages: list[dict[str, Any]] = []
    if root_page is not None:
        root_id = root_page.get("id")
        program_pages.extend(
            p for p in pages
            if isinstance(p, dict) and p.get("parent") == root_id and p.get("slug") != "programs"
        )
    for slug in EXTRA_PROGRAM_SLUGS:
        for page in pages:
            if (
                isinstance(page, dict)
                and page.get("slug") == slug
                and page.get("parent") in (0, None)
                and page not in program_pages
            ):
                program_pages.append(page)
                break

    children_by_parent: dict[Any, list[dict[str, Any]]] = {}
    for page in pages:
        if isinstance(page, dict) and page.get("parent") is not None:
            children_by_parent.setdefault(page["parent"], []).append(page)

    programs: list[dict[str, Any]] = []
    for page in program_pages:
        url = _valid_http_url(page.get("link"))
        if not url:
            continue
        title = _wp_title(page.get("title")) or _clean(page.get("slug")) or "(untitled)"
        name = re.sub(r"\s*[–—-]\s*About\s*$", "", title).strip() or title
        excerpt = _wp_excerpt(page.get("excerpt"))
        apply_url = None
        apply_candidates = [
            child for child in children_by_parent.get(page.get("id"), [])
            if (child.get("slug") or "") == "apply"
            or (child.get("slug") or "").endswith("-apply")
        ]
        apply_candidates.sort(
            key=lambda c: (0 if c.get("slug") == "apply" else 1, len(c.get("slug") or ""))
        )
        if apply_candidates:
            apply_url = _valid_http_url(apply_candidates[0].get("link"))
        programs.append({
            "name": name,
            "tagline": excerpt,
            "excerpt": excerpt,
            "url": url,
            "apply_url": apply_url,
            "slug": _clean(page.get("slug")),
        })
    return programs


def parse_news(posts: Any) -> list[dict[str, Any]]:
    if not isinstance(posts, list):
        raise RankinError(
            "News: unexpected response (expected a JSON list of media-article posts).",
            reason="bad_upstream_response",
        )
    news: list[dict[str, Any]] = []
    for post in posts:
        if not isinstance(post, dict):
            continue
        link = _valid_http_url(post.get("link"))
        if not link:
            continue
        news.append({
            "title": _wp_title(post.get("title")) or "(untitled)",
            "date": _clean(post.get("date")),
            "link": link,
            "excerpt": _wp_excerpt(post.get("excerpt")),
        })
    return news


def parse_search_results(items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        raise RankinError(
            "Search: unexpected response (expected a JSON list).",
            reason="bad_upstream_response",
        )
    results: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = _valid_http_url(item.get("url"))
        if not url:
            continue
        item_id = item.get("id")
        results.append({
            "id": item_id if isinstance(item_id, int) else None,
            "title": _wp_title(item.get("title")) or "(untitled)",
            "url": url,
            "type": _clean(item.get("type")),
            "subtype": _clean(item.get("subtype")),
        })
    return results


# ── store / service ────────────────────────────────────────────────────────────


class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        _check_fetch_url(newurl, source="Hub site")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class RankinStore:
    """Cached, read-only access to nfinnovationhub.ca for the nf-innovation-hub tools."""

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
            except Exception:  # noqa: BLE001 - settings service may refuse a key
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
            number = DEFAULT_TIMEOUT
        return float(max(1, min(number, 120)))

    def _cache_ttl(self) -> int:
        value = self._setting("cache_ttl_seconds")
        try:
            if isinstance(value, bool):
                raise ValueError
            number = int(value)
        except (TypeError, ValueError):
            return DEFAULT_CACHE_TTL
        return max(0, min(number, 86400))

    # -- HTTP -----------------------------------------------------------------

    def _fetch_bytes(self, source: str, url: str, *, accept: str) -> bytes:
        _check_fetch_url(url, source=source)
        headers = {"User-Agent": USER_AGENT, "Accept": accept}
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, headers)
            except RankinError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise RankinError(
                    f"{source}: request failed ({type(exc).__name__}).", reason="network"
                ) from exc
            if isinstance(payload, (bytes, bytearray)):
                return self._body_or_raise(source, bytes(payload))
            if isinstance(payload, str):
                return self._body_or_raise(source, payload.encode("utf-8"))
            return self._body_or_raise(source, json.dumps(payload).encode("utf-8"))

        http = getattr(self._services, "http", None) if self._services is not None else None
        if http is not None:
            try:
                response = http.request("GET", url, headers=headers, timeout=self._timeout())
            except Exception as exc:  # noqa: BLE001 - SDK transport boundary
                # FakeServices' offline placeholder: fall through to urllib so
                # handler-level tests without a fake HttpService still exercise
                # the stdlib path instead of a harness artefact.
                if "Supply a test implementation" not in str(exc):
                    from hermes_sdk import HttpError

                    if isinstance(exc, HttpError):
                        reason = "refused" if getattr(exc, "reason", "") == "refused" else "network"
                        raise RankinError(f"{source}: {exc}", reason=reason) from exc
                    raise RankinError(
                        f"{source}: request failed ({type(exc).__name__}).", reason="network"
                    ) from exc
            else:
                status = int(getattr(response, "status", 0) or 0)
                body = bytes(getattr(response, "body", b"") or b"")
                if len(body) > MAX_BODY_BYTES:
                    raise RankinError(f"{source}: response too large.", reason="too_large")
                if status == 429:
                    raise RankinError(f"{source}: rate limited (HTTP 429).", reason="rate_limited")
                if status == 404:
                    raise RankinError(f"{source}: HTTP 404 (not found).", reason="not_found")
                if not 200 <= status < 300:
                    detail = _http_error_detail(body)
                    message = f"{source}: HTTP {status}."
                    if detail:
                        message += f" {detail}"
                    raise RankinError(message, reason="http")
                return self._body_or_raise(source, body)

        # Stdlib fallback (no SDK HTTP service): fixed allowed host only.
        request = urllib.request.Request(url, headers=headers, method="GET")
        opener = urllib.request.build_opener(_GuardedRedirect())
        try:
            with opener.open(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise RankinError(f"{source}: response too large.", reason="too_large")
                return self._body_or_raise(source, body)
        except RankinError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(getattr(exc, "code", 0) or 0)
            if code == 429:
                raise RankinError(f"{source}: rate limited (HTTP 429).", reason="rate_limited") from exc
            if code == 404:
                raise RankinError(f"{source}: HTTP 404 (not found).", reason="not_found") from exc
            try:
                detail = _http_error_detail(exc.read(400))
            except Exception:  # noqa: BLE001 - best-effort detail
                detail = ""
            message = f"{source}: HTTP {code}."
            if detail:
                message += f" {detail}"
            raise RankinError(message, reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
            raise RankinError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc

    @staticmethod
    def _body_or_raise(source: str, body: bytes) -> bytes:
        if not body.strip():
            raise RankinError(f"{source}: empty response.", reason="bad_upstream_response")
        return body

    def _fetch_text(self, source: str, url: str) -> str:
        return self._fetch_bytes(
            source, url, accept="text/html;q=0.9, */*;q=0.5"
        ).decode("utf-8", "replace")

    def _fetch_json(self, source: str, url: str) -> Any:
        body = self._fetch_bytes(source, url, accept="application/json")
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise RankinError(
                f"{source}: response was not valid JSON.", reason="bad_upstream_response"
            ) from exc

    # -- cache ----------------------------------------------------------------

    def _read_cache(self, key: str) -> dict[str, Any] | None:
        state = getattr(self._services, "state", None)
        if state is None:
            return None
        try:
            entry = state.get(CACHE_KEYS[key])
        except Exception:  # noqa: BLE001 - state unavailable
            return None
        if not isinstance(entry, dict):
            return None
        fetched_at = entry.get("fetched_at")
        data = entry.get("data")
        if not isinstance(fetched_at, (int, float)) or isinstance(fetched_at, bool):
            return None
        if not isinstance(data, (dict, list)):
            return None
        return {"fetched_at": float(fetched_at), "data": data}

    def _write_cache(self, key: str, data: Any, fetched_at: float) -> None:
        state = getattr(self._services, "state", None)
        if state is None:
            return
        try:
            state.set(CACHE_KEYS[key], {"fetched_at": fetched_at, "data": data})
        except Exception:  # noqa: BLE001 - cache is best-effort
            pass

    def _load_cached(
        self, key: str, loader: Callable[[], Any]
    ) -> tuple[Any, dict[str, Any]]:
        """Return (data, meta); serve a stale cache labelled stale on refresh failure."""
        ttl = self._cache_ttl()
        now = float(self._clock())
        cached = self._read_cache(key)
        if cached is not None and ttl > 0:
            age = now - cached["fetched_at"]
            if 0 <= age < ttl:
                return cached["data"], {
                    "cached": True,
                    "stale": False,
                    "fetched_at": iso_utc(cached["fetched_at"]),
                    "cache_age_seconds": int(age),
                }
        try:
            data = loader()
        except RankinError as exc:
            if cached is not None and ttl > 0:
                age = max(0, now - cached["fetched_at"])
                return cached["data"], {
                    "cached": True,
                    "stale": True,
                    "fetched_at": iso_utc(cached["fetched_at"]),
                    "cache_age_seconds": int(age),
                    "cache_error": str(exc),
                }
            raise
        if ttl > 0:
            self._write_cache(key, data, now)
        return data, {
            "cached": False,
            "stale": False,
            "fetched_at": iso_utc(now),
            "cache_age_seconds": 0,
        }

    @staticmethod
    def _meta_fields(meta: dict[str, Any]) -> dict[str, Any]:
        out = {
            "cached": bool(meta.get("cached")),
            "stale": bool(meta.get("stale")),
            "cache_age_seconds": int(meta.get("cache_age_seconds") or 0),
        }
        if meta.get("cache_error"):
            out["cache_error"] = meta["cache_error"]
        return out

    # -- loaders ---------------------------------------------------------------

    def _events_data(self) -> list[dict[str, Any]]:
        html_text = self._fetch_text("Events page", EVENTS_URL)
        return parse_event_cards(html_text, now_ts=float(self._clock()))

    def _programs_data(self) -> list[dict[str, Any]]:
        params = {"per_page": "100", "_fields": "id,slug,title,link,parent,excerpt"}
        url = f"{PAGES_ENDPOINT}?{urllib.parse.urlencode(params)}"
        return parse_programs(self._fetch_json("Programs (wp-json pages)", url))

    def _news_data(self) -> list[dict[str, Any]]:
        params = {
            "per_page": str(NEWS_FETCH_LIMIT),
            "orderby": "date",
            "order": "desc",
            "_fields": "date,slug,link,title,excerpt",
        }
        url = f"{NEWS_ENDPOINT}?{urllib.parse.urlencode(params)}"
        return parse_news(self._fetch_json("News (media-article)", url))

    def _contact_data(self) -> dict[str, Any]:
        return parse_contact_page(self._fetch_text("Contact page", CONTACT_URL))

    def _tour_data(self) -> dict[str, Any]:
        return parse_tour_page(self._fetch_text("Tour page", TOUR_URL))

    # -- validation -------------------------------------------------------------

    @staticmethod
    def _validate_limit(value: Any, *, default: int, maximum: int, label: str) -> int:
        if value is None or value == "":
            return default
        if isinstance(value, bool):
            raise RankinError(f"{label} must be an integer.", reason=f"invalid_{label}")
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise RankinError(f"{label} must be an integer.", reason=f"invalid_{label}") from exc
        return max(1, min(number, maximum))

    @staticmethod
    def _validate_query(query: Any) -> str:
        if query is None:
            raise RankinError("query is required.", reason="invalid_query")
        text = str(query).strip()
        if not text:
            raise RankinError("query is required and must not be blank.", reason="invalid_query")
        if len(text) > MAX_QUERY_LENGTH:
            raise RankinError(
                f"query must be at most {MAX_QUERY_LENGTH} characters.", reason="invalid_query"
            )
        if any(ord(ch) < 32 for ch in text):
            raise RankinError("query must not contain control characters.", reason="invalid_query")
        return text

    # -- public operations -------------------------------------------------------


    def events(self, *, upcoming_only: Any = True, limit: Any = DEFAULT_EVENT_LIMIT) -> dict[str, Any]:
        cap = self._validate_limit(limit, default=DEFAULT_EVENT_LIMIT, maximum=MAX_EVENT_LIMIT, label="limit")
        only_upcoming = True if upcoming_only is None else bool(upcoming_only)
        all_events, meta = self._load_cached("events", self._events_data)
        now_ts = float(self._clock())
        selected = list(all_events)
        if only_upcoming:
            now_local = datetime.fromtimestamp(now_ts, tz=LOCAL_TZ)
            upcoming: list[dict[str, Any]] = []
            for event in selected:
                starts = event.get("starts_at")
                if not starts:
                    upcoming.append(event)  # unparseable: keep, never invent/drop on a guess
                    continue
                try:
                    starts_dt = datetime.fromisoformat(starts)
                except ValueError:
                    upcoming.append(event)
                    continue
                if starts_dt >= now_local:
                    upcoming.append(event)
            selected = upcoming
        unparseable = sum(1 for e in selected if not e.get("starts_at"))
        page = selected[:cap]
        note = (
            "Events parsed live from the MEC cards on /events/ (the mec/v1 API returns [] "
            "on this site and is not used), sorted by start date when parseable."
        )
        if only_upcoming:
            note += " Events with a parseable start before now are excluded; unparseable dates are kept."
        if not page:
            note += " No events found on the page right now — an empty list is reported as-is, never invented."
        return {
            "ok": True,
            "fetched_at": meta["fetched_at"],
            "source": EVENTS_URL,
            **self._meta_fields(meta),
            "upcoming_only": only_upcoming,
            "limit": cap,
            "total_on_page": len(all_events),
            "unparseable_dates": unparseable,
            "count": len(page),
            "events": page,
            "note": note,
            "caveats": list(CAVEATS),
        }

    def programs(self) -> dict[str, Any]:
        data, meta = self._load_cached("programs", self._programs_data)
        note = (
            "Programs from wp-json pages: children of /programs/ plus the E=STEAM and "
            "Blue Ocean Angels top-level pages when present. apply_url is null when no "
            "apply child page exists."
        )
        if not data:
            note += " No program pages were found in wp-json pages right now."
        return {
            "ok": True,
            "fetched_at": meta["fetched_at"],
            "source": PAGES_ENDPOINT,
            **self._meta_fields(meta),
            "count": len(data),
            "programs": data,
            "note": note,
            "caveats": list(CAVEATS),
        }

    def news(self, *, limit: Any = DEFAULT_NEWS_LIMIT) -> dict[str, Any]:
        cap = self._validate_limit(limit, default=DEFAULT_NEWS_LIMIT, maximum=MAX_NEWS_LIMIT, label="limit")
        data, meta = self._load_cached("news", self._news_data)
        page = list(data)[:cap]
        note = "Latest media-article posts from wp-json, newest first."
        if not page:
            note += " No media-article posts were returned."
        return {
            "ok": True,
            "fetched_at": meta["fetched_at"],
            "source": NEWS_ENDPOINT,
            **self._meta_fields(meta),
            "limit": cap,
            "count": len(page),
            "news": page,
            "note": note,
            "caveats": list(CAVEATS),
        }

    def contact(self) -> dict[str, Any]:
        data, meta = self._load_cached("contact", self._contact_data)
        note = (
            "Parsed live from /contact/ at fetch time (hours, phone, address, department "
            "contacts and contact-form categories). Department names/roles/emails are read "
            "from the page's mailto links — never hardcoded. Fields are null/empty when the "
            "page does not publish them."
        )
        return {
            "ok": True,
            "fetched_at": meta["fetched_at"],
            "source": CONTACT_URL,
            **self._meta_fields(meta),
            "hours": data.get("hours"),
            "phone": data.get("phone"),
            "address": data.get("address"),
            "departments": data.get("departments") or [],
            "form_categories": data.get("form_categories") or [],
            "socials": data.get("socials") or [],
            "note": note,
            "caveats": list(CAVEATS),
        }

    def tour(self) -> dict[str, Any]:
        data, meta = self._load_cached("tour", self._tour_data)
        note = (
            "Tour form fields/options parsed live from /book-a-tour/. This plugin is "
            "read-only and never submits the form — booking happens on the Hub site at "
            "booking_url."
        )
        return {
            "ok": True,
            "fetched_at": meta["fetched_at"],
            "source": TOUR_URL,
            **self._meta_fields(meta),
            "booking_url": data.get("booking_url") or TOUR_URL,
            "spaces": data.get("spaces") or [],
            "preferred_time_options": data.get("preferred_time_options") or [],
            "form_fields": data.get("form_fields") or [],
            "note": note,
            "caveats": list(CAVEATS),
        }

    def search(self, query: Any, *, limit: Any = DEFAULT_SEARCH_LIMIT) -> dict[str, Any]:
        text = self._validate_query(query)
        cap = self._validate_limit(limit, default=DEFAULT_SEARCH_LIMIT, maximum=MAX_SEARCH_LIMIT, label="limit")
        params = {"search": text, "per_page": str(cap)}
        url = f"{SEARCH_ENDPOINT}?{urllib.parse.urlencode(params)}"
        results = parse_search_results(self._fetch_json("Site search (wp-json)", url))[:cap]
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": SEARCH_ENDPOINT,
            "cached": False,
            "stale": False,
            "cache_age_seconds": 0,
            "query": text,
            "limit": cap,
            "count": len(results),
            "results": results,
            "source_url": url,
            "note": "Live wp-json search across the Hub site; results are not cached.",
            "caveats": list(CAVEATS),
        }

    def updates(self) -> dict[str, Any]:
        now_ts = float(self._clock())
        errors: dict[str, str] = {}
        events_page: list[dict[str, Any]] = []
        news_page: list[dict[str, Any]] = []
        fetched_candidates: list[str] = []
        try:
            events_result = self.events(upcoming_only=True, limit=3)
            events_page = events_result["events"]
            fetched_candidates.append(events_result["fetched_at"])
        except RankinError as exc:
            errors["events"] = str(exc)
        try:
            news_result = self.news(limit=3)
            news_page = news_result["news"]
            fetched_candidates.append(news_result["fetched_at"])
        except RankinError as exc:
            errors["news"] = str(exc)
        if errors and len(errors) == 2:
            raise RankinError(
                f"Hub updates unavailable — events: {errors['events']} News: {errors['news']}",
                reason="network",
            )
        return {
            "ok": True,
            "fetched_at": iso_utc(now_ts),
            "source": BASE_URL,
            "events_fetched_at": fetched_candidates[0] if fetched_candidates else None,
            "news_fetched_at": fetched_candidates[1] if len(fetched_candidates) > 1 else None,
            "next_events": events_page,
            "latest_news": news_page,
            "errors": errors,
            "partial": bool(errors),
            "note": (
                "Combined digest for briefings: next 3 upcoming events + latest 3 news "
                "articles. A failing section is reported in errors with partial=true "
                "instead of invented entries."
            ),
            "caveats": list(CAVEATS),
        }

    def status(self) -> dict[str, Any]:
        """Live site reachability + counts (events/programs/latest news).

        Unlike the data tools, hub_status reports reachability instead of
        raising when the site cannot be fetched: reachable=false with
        per-section errors and null counts.
        """
        now_ts = float(self._clock())
        errors: dict[str, str] = {}
        sections: dict[str, Any] = {}
        upcoming_events: int | None = None
        try:
            all_events, meta = self._load_cached("events", self._events_data)
            now_local = datetime.fromtimestamp(now_ts, tz=LOCAL_TZ)
            count = 0
            for event in all_events:
                starts = event.get("starts_at")
                if not starts:
                    count += 1
                    continue
                try:
                    if datetime.fromisoformat(starts) >= now_local:
                        count += 1
                except ValueError:
                    count += 1
            upcoming_events = count
            sections["events"] = {
                "ok": True,
                "upcoming_count": upcoming_events,
                "fetched_at": meta["fetched_at"],
                "cached": meta.get("cached", False),
                "stale": meta.get("stale", False),
            }
        except RankinError as exc:
            errors["events"] = str(exc)
            sections["events"] = {"ok": False, "upcoming_count": None}
        try:
            programs_result = self.programs()
            sections["programs"] = {
                "ok": True,
                "count": programs_result["count"],
                "fetched_at": programs_result["fetched_at"],
                "cached": programs_result.get("cached", False),
                "stale": programs_result.get("stale", False),
            }
        except RankinError as exc:
            errors["programs"] = str(exc)
            sections["programs"] = {"ok": False, "count": None}
        latest_news_date: str | None = None
        try:
            news_result = self.news(limit=1)
            if news_result["news"]:
                latest_news_date = news_result["news"][0].get("date")
            sections["news"] = {
                "ok": True,
                "latest_date": latest_news_date,
                "fetched_at": news_result["fetched_at"],
                "cached": news_result.get("cached", False),
                "stale": news_result.get("stale", False),
            }
        except RankinError as exc:
            errors["news"] = str(exc)
            sections["news"] = {"ok": False, "latest_date": None}

        reachable = any(section.get("ok") for section in sections.values())
        return {
            "ok": reachable,
            "plugin": "nf-innovation-hub",
            "version": VERSION,
            "checked_at": iso_utc(now_ts),
            "fetched_at": iso_utc(now_ts),
            "source": "Niagara Falls Rankin Innovation Hub (nfinnovationhub.ca)",
            "base_url": BASE_URL,
            "allowed_hosts": sorted(ALLOWED_HOSTS),
            "reachable": reachable,
            "verified_at": VERIFIED_AT,
            "upcoming_events": (
                sections["events"]["upcoming_count"] if sections["events"].get("ok") else None
            ),
            "programs": sections["programs"].get("count") if sections["programs"].get("ok") else None,
            "latest_news_date": latest_news_date,
            "sections": sections,
            "errors": errors,
            "settings": {
                "cache_ttl_seconds": self._cache_ttl(),
                "request_timeout_seconds": self._timeout(),
            },
            "settings_errors": [],
            "endpoints": {
                "events": EVENTS_URL,
                "programs": PAGES_ENDPOINT,
                "news": NEWS_ENDPOINT,
                "contact": CONTACT_URL,
                "tour": TOUR_URL,
                "search": SEARCH_ENDPOINT,
            },
            "note": (
                "hub_status fetches the live Hub site (through the cache) and reports "
                "reachability plus counts; counts are null for a section that could not "
                "be fetched. Read-only GETs to nfinnovationhub.ca only; forms are never "
                "submitted."
            ),
            "caveats": list(CAVEATS),
        }
