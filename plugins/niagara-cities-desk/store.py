"""Niagara Cities Desk store (niagara-cities-desk plugin).

Read-only reader for the 12 Niagara municipalities reachable from the
Welland/Niagara area, live-verified on 2027-01-02:

- City sites: homepage/contact/news pages on each municipality's own domain
  (www.welland.ca, www.stcatharines.ca, niagarafalls.ca, www.thorold.ca,
  www.portcolborne.ca, www.forterie.ca, notl.org, www.grimsby.ca,
  www.lincoln.ca, www.pelham.ca, www.wainfleet.ca, www.westlincoln.ca).
  Contact details are parsed live from the contact page (homepage/footer
  as fallback) — no personal data is hardcoded anywhere in this plugin.
  News comes from each city's news listing page (HTML anchors/headings),
  or from an RSS/Atom feed when a listing URL serves one.
- Open data: Niagara Open Data CKAN (https://niagaraopendata.ca) with
  per-municipality organizations (city-of-welland, city-of-st-catharines,
  city-of-niagara-falls, town-of-fort-erie, town-of-lincoln,
  niagara-on-the-lake) via package_search, plus ArcGIS Hub search APIs for
  the three hub cities (open-welland.hub.arcgis.com, open.niagarafalls.ca,
  st-catharines-open-data-2-stcatharines.hub.arcgis.com).
- Welland ArcGIS FeatureServers (arcgisweb.welland.ca .../OpenData):
  OPENDATA_Active_Municipal_Facilities and OPENDATA_Parks are queried with
  a bounded where=1=1 query for facility highlights.
- Recreation registration portals are account-based (ActiveNet/Active
  Communities style). This plugin exposes deep links only and NEVER logs
  in or books. The St. Catharines Service Request Portal and municipal
  permit searches (CityView/CloudPermit style landing pages) are likewise
  deep-link only.

Transport mirrors the other first-party desks: primary path is Eva's
``services.http.request`` (HttpService), with an injected ``fetcher`` hook
for offline tests (gdelt-desk style) and a guarded stdlib ``urllib``
fallback. Every request is checked against ALLOWED_HOSTS (the 12 city
hosts plus the shared open-data hosts) before it is sent. Parsed results
are cached in profile plugin state for ``cache_ttl_seconds`` (default
300; 0 disables); a failed refresh serves the last cached reading
labelled ``stale``.
"""
from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "EvaNiagaraCities/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
VERIFIED_AT = "2027-01-02"
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_TITLE_LENGTH = 300
MAX_EXCERPT_LENGTH = 500
MAX_QUERY_LENGTH = 300

DEFAULT_CACHE_TTL = 300
DEFAULT_TIMEOUT = 20
DEFAULT_NEWS_LIMIT = 5
MAX_NEWS_LIMIT = 25
NEWS_FETCH_LIMIT = 25
DEFAULT_DIGEST_LIMIT = 3
MAX_DIGEST_LIMIT = 10
DEFAULT_FACILITY_LIMIT = 10
MAX_FACILITY_LIMIT = 20
DEFAULT_OPENDATA_LIMIT = 10
MAX_OPENDATA_LIMIT = 50

CKAN_BASE = "https://niagaraopendata.ca"
CKAN_PACKAGE_SEARCH = f"{CKAN_BASE}/api/3/action/package_search"
WELLAND_ARCGIS_BASE = "https://arcgisweb.welland.ca/serverprod/rest/services/OpenData"
WELLAND_FACILITIES_SERVICE = "OPENDATA_Active_Municipal_Facilities"
WELLAND_PARKS_SERVICE = "OPENDATA_Parks"
WELLAND_BUILDING_PERMITS_SERVICE = "OPENDATA_Building_Permits_Pre_May_2019"

_ACCOUNT_NOTE = (
    "Account-based registration portal (ActiveNet/Active Communities style): "
    "create an account on the portal to register. This plugin only deep-links "
    "— it never logs in or books programs."
)
_GENERIC_REC_NOTE = (
    "Program registration, where offered, happens on the city site/portal "
    "linked here and may require an account. Deep links only — this plugin "
    "never logs in or books."
)

# slug, name, domain, base_url, contact_path, news_path, recreation_path,
# recreation_portal_url, recreation_note, permit_path, ckan_org, hub_url
_CITY_ROWS: tuple[tuple[Any, ...], ...] = (
    ("welland", "City of Welland", "welland.ca", "https://www.welland.ca",
     "/contact-us/", "/news/",
     "/community-and-recreation/welland-community-centre/program-registration/",
     "https://anc.ca.apm.activecommunities.com/welland/home", _ACCOUNT_NOTE,
     "/for-wellanders/permits-and-licences/", "city-of-welland",
     "https://open-welland.hub.arcgis.com"),
    ("st-catharines", "City of St. Catharines", "stcatharines.ca", "https://www.stcatharines.ca",
     "/council-and-administration/contact-us/", "/news/",
     "/recreation-and-leisure/activestc-program-registration/",
     "https://anc.ca.apm.activecommunities.com/activestc/home", _ACCOUNT_NOTE,
     "/applications-licences-and-permits/building-permits/", "city-of-st-catharines",
     "https://st-catharines-open-data-2-stcatharines.hub.arcgis.com"),
    ("niagara-falls", "City of Niagara Falls", "niagarafalls.ca", "https://niagarafalls.ca",
     "/city-government/contact-us/", "/news/",
     "/recreation-culture-and-community/recreation-programs-and-facilities/",
     "https://anc.ca.apm.activecommunities.com/niagarafalls/home", _ACCOUNT_NOTE,
     "/city-government/forms-licences-and-permits/", "city-of-niagara-falls",
     "https://open.niagarafalls.ca"),
    ("thorold", "City of Thorold", "thorold.ca", "https://www.thorold.ca",
     "/council-administration/contact-us/", "/news",
     "/recreation-culture-community/sports-and-leisure/",
     "https://anc.ca.apm.activecommunities.com/thoroldrec/home", _ACCOUNT_NOTE,
     "/council-administration/applications-licences-and-permits/", None, None),
    ("port-colborne", "City of Port Colborne", "portcolborne.ca", "https://www.portcolborne.ca",
     "/government-news/contact-us", "/government-news/news-notices",
     "/recreation-events", None,
     "Registration (leisure-guide style) is handled on the city recreation "
     "pages linked here and may require an account. Deep links only — never "
     "logged in or booked by this plugin.",
     "/planning-building-infrastructure/building-renovating/building-permits-fees",
     None, None),
    ("fort-erie", "Town of Fort Erie", "forterie.ca", "https://www.forterie.ca",
     None, "/news", "/recreation-and-culture/", None, _GENERIC_REC_NOTE,
     "/build-and-invest/building-and-renovating/building-permits/",
     "town-of-fort-erie", None),
    ("niagara-on-the-lake", "Town of Niagara-on-the-Lake", "notl.org", "https://notl.org",
     None, "/news", None, None, _GENERIC_REC_NOTE, None,
     "niagara-on-the-lake", None),
    ("grimsby", "Town of Grimsby", "grimsby.ca", "https://www.grimsby.ca",
     "/contact/", "/news/",
     "/parks-recreation-and-culture/classes-workshops-and-programs/",
     None, _GENERIC_REC_NOTE,
     "/town-hall/applications-licences-and-permits/", None, None),
    ("lincoln", "Town of Lincoln", "lincoln.ca", "https://www.lincoln.ca",
     "/Contact", "/council-administration/news-updates",
     "/parks-forestry-recreation-culture", None, _GENERIC_REC_NOTE,
     "/services/applications-permits-licences", "town-of-lincoln", None),
    ("pelham", "Town of Pelham", "pelham.ca", "https://www.pelham.ca",
     "/contacts-directory/", "/news/", "/arts-events-recreation/",
     None, _GENERIC_REC_NOTE,
     "/pelham-government/permits-applications-licenses/building-permits/",
     None, None),
    ("wainfleet", "Township of Wainfleet", "wainfleet.ca", "https://www.wainfleet.ca",
     "/contact", "/news", "/recreation-and-culture", None, _GENERIC_REC_NOTE,
     "/buildingpermits", None, None),
    ("west-lincoln", "Township of West Lincoln", "westlincoln.ca", "https://www.westlincoln.ca",
     "/contacts-directory/", "/news/", "/recreation-and-leisure",
     None, _GENERIC_REC_NOTE,
     "/build-and-invest/building-and-demolition-permits/", None, None),
)


def _city_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (slug, name, domain, base, contact, news, rec, portal, note, permit, org, hub) = row
    return {
        "slug": slug,
        "name": name,
        "domain": domain,
        "base_url": base,
        "contact_url": (base + contact) if contact else base + "/",
        "contact_configured": bool(contact),
        "news_url": base + news,
        "recreation_landing_url": (base + rec) if rec else base + "/",
        "recreation_portal_url": portal,
        "recreation_note": note,
        "permit_search_url": (base + permit) if permit else None,
        "ckan_org": org,
        "hub_url": hub,
    }


CITIES: list[dict[str, Any]] = [_city_dict(row) for row in _CITY_ROWS]
CITIES_BY_SLUG: dict[str, dict[str, Any]] = {c["slug"]: c for c in CITIES}
SUPPORTED_SLUGS: list[str] = [c["slug"] for c in CITIES]

ALLOWED_HOSTS = frozenset(
    {host for c in CITIES for host in (c["domain"], f"www.{c['domain']}")}
    | {
        "niagaraopendata.ca",
        "open-welland.hub.arcgis.com",
        "open.niagarafalls.ca",
        "st-catharines-open-data-2-stcatharines.hub.arcgis.com",
        "arcgisweb.welland.ca",
    }
)

DEFAULTS: dict[str, Any] = {
    "cache_ttl_seconds": DEFAULT_CACHE_TTL,
    "request_timeout_seconds": DEFAULT_TIMEOUT,
}

CAVEATS = [
    "Read-only reader: tools only fetch public pages/APIs on the 12 city hosts named in plugin.yaml plus niagaraopendata.ca and the ArcGIS Hub/Welland FeatureServer hosts; recreation portals, permit searches and the St. Catharines Service Request Portal are deep links only — this plugin never logs in, books, submits forms, or looks up a personal service request.",
    "Contact address/phone/hours/email are parsed live from each city's contact page (homepage/footer as fallback) at fetch time and may change when the city updates its site; unknown fields are null, never guessed, and no personal data is hardcoded.",
    "News items are parsed from each city's public news listing (or its RSS/Atom feed when one is linked); listing order is kept as published (usually newest first) and dates are only reported when the listing itself shows them.",
    "Niagara Open Data (CKAN) organizations exist for Welland, St. Catharines, Niagara Falls, Fort Erie, Lincoln and Niagara-on-the-Lake; the other municipalities have no CKAN org on niagaraopendata.ca as of 2027-01-02 and report that explicitly instead of invented datasets.",
    "ArcGIS Hub search covers the three hub cities (Welland, St. Catharines, Niagara Falls). Hub item links may point to arcgis.com service URLs — those are returned as links only and are never fetched.",
    "Parsed results are cached in profile plugin state for cache_ttl_seconds (default 300 s, 0 disables); a failed refresh with an expired cache serves the last reading labelled stale=true with cache_error.",
]

Fetcher = Callable[[str, dict[str, str]], Any]


class NiagaraError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason
        self.supported_cities: list[str] | None = None


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _cap(text: str | None, maximum: int) -> str | None:
    if text and len(text) > maximum:
        return text[: maximum - 1].rstrip() + "…"
    return text


def _strip_html(value: Any, *, max_length: int | None = None) -> str | None:
    if value is None:
        return None
    text = re.sub(r"<[^>]*>", " ", str(value))
    text = html.unescape(text)
    text = " ".join(text.split())
    if not text:
        return None
    return _cap(text, max_length) if max_length is not None else text


def _valid_http_url(value: Any, *, base: str | None = None) -> str | None:
    text = _clean(value)
    if not text or any(ord(ch) <= 32 for ch in text):
        return None
    if base:
        text = urllib.parse.urljoin(base, text)
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    return text


def _check_fetch_url(url: str, *, source: str) -> str:
    """Refuse anything but HTTPS URLs on the allowed city/open-data hosts."""
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise NiagaraError(f"{source}: invalid URL.", reason="refused") from exc
    host = (parsed.hostname or "").lower().rstrip(".")
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or port is not None and port != 443
        or host not in ALLOWED_HOSTS
    ):
        raise NiagaraError(
            f"{source}: refusing to fetch a URL outside the allowed hosts "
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


# ── city slug resolution ──────────────────────────────────────────────────────

_ALIASES: dict[str, str] = {
    "welland": "welland",
    "st-catharines": "st-catharines",
    "stcatharines": "st-catharines",
    "saint-catharines": "st-catharines",
    "niagara-falls": "niagara-falls",
    "niagarafalls": "niagara-falls",
    "nf": "niagara-falls",
    "thorold": "thorold",
    "port-colborne": "port-colborne",
    "portcolborne": "port-colborne",
    "fort-erie": "fort-erie",
    "forterie": "fort-erie",
    "niagara-on-the-lake": "niagara-on-the-lake",
    "notl": "niagara-on-the-lake",
    "grimsby": "grimsby",
    "lincoln": "lincoln",
    "pelham": "pelham",
    "wainfleet": "wainfleet",
    "west-lincoln": "west-lincoln",
    "westlincoln": "west-lincoln",
}
for _slug, _domain in ((c["slug"], c["domain"]) for c in CITIES):
    _ALIASES[_domain] = _slug
    _ALIASES[_domain.replace(".", "-")] = _slug  # normalised form, e.g. welland-ca
    _ALIASES[_domain.removesuffix(".ca").removesuffix(".org")] = _slug


def _normalise_city_key(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text


def resolve_city(value: Any) -> dict[str, Any]:
    """Resolve a forgiving city argument to its config dict.

    Accepts canonical slugs plus aliases such as 'St. Catharines',
    'city of welland', 'NOTL' or 'West Lincoln'. Unknown cities raise a
    NiagaraError (reason=unknown_city) listing the supported slugs.
    """
    key = _normalise_city_key(value)
    candidates = [key]
    for prefix in ("city-of-", "town-of-", "township-of-"):
        if key.startswith(prefix):
            candidates.append(key[len(prefix):])
    for candidate in candidates:
        slug = _ALIASES.get(candidate)
        if slug:
            return CITIES_BY_SLUG[slug]
    exc = NiagaraError(
        f"Unknown city {value!r}. Supported cities: {', '.join(SUPPORTED_SLUGS)}.",
        reason="unknown_city",
    )
    exc.supported_cities = list(SUPPORTED_SLUGS)
    raise exc


# ── tiny DOM over html.parser (stdlib only) ───────────────────────────────────

_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "source", "track", "wbr",
})


class _Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: dict[str, str], parent: "_Node | None") -> None:
        self.tag = tag
        self.attrs = attrs
        self.children: list[Any] = []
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


def _ancestors(node: _Node) -> list[_Node]:
    out: list[_Node] = []
    current = node.parent
    while current is not None:
        out.append(current)
        current = current.parent
    return out


def _ancestor(node: _Node, predicate: Callable[[_Node], bool]) -> _Node | None:
    return next((a for a in _ancestors(node) if predicate(a)), None)


def _page_title(root: _Node) -> str | None:
    title = _first(root, lambda n: n.tag == "title")
    return _clean(_node_text(title))


# ── date helpers ──────────────────────────────────────────────────────────────

_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sept": 9, "sep": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}
_MONTH_NAMES = "|".join(sorted(_MONTHS, key=len, reverse=True))


def _iso_date_from_label(text: str | None) -> str | None:
    if not text:
        return None
    match = re.search(r"\b(20\d{2})-(\d{2})-(\d{2})\b", text)
    if match:
        return match.group(0)
    match = re.search(
        rf"\b({_MONTH_NAMES})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(20\d{{2}})\b",
        text, re.I,
    )
    if match:
        month = _MONTHS.get(match.group(1).lower().rstrip("."))
        if month:
            return f"{int(match.group(3)):04d}-{month:02d}-{int(match.group(2)):02d}"
    match = re.search(
        rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_NAMES})\.?,?\s+(20\d{{2}})\b",
        text, re.I,
    )
    if match:
        month = _MONTHS.get(match.group(2).lower().rstrip("."))
        if month:
            return f"{int(match.group(3)):04d}-{month:02d}-{int(match.group(1)):02d}"
    return None


def _split_title_date(title: str) -> tuple[str, str | None]:
    """Split a trailing ' - December 30, 2026' date suffix off a listing title."""
    match = re.match(r"^(.*?)\s+[-–—]\s+([A-Dr-z][^<>]{0,40}?20\d{2})\s*$", title)
    if match:
        iso = _iso_date_from_label(match.group(2))
        if iso:
            return match.group(1).strip(), iso
    return title, None


# ── news parsers (RSS/Atom feed + HTML listing) ───────────────────────────────

_GENERIC_NEWS_TITLES = frozenset({
    "media releases & news", "media releases and news", "media releases",
    "notices and announcements", "notice and announcements",
    "news and announcements", "news, notices and updates",
    "public service announcement", "news and notices", "news & updates",
    "news and updates", "news", "read more", "learn more", "more news",
    "view all news", "all news", "newsroom", "latest news",
})
_GENERIC_NEWS_URL_FRAGMENTS = (
    "/news/authors/", "/media-releases-news", "/notices-and-announcements",
    "/public-service-announcement", "/newsroom/contacts-for-media-inquiries",
    "/news-notices-and-updates/arts-and-culture-newsletters",
    "/news-notices-and-updates/garden-city-current-newsletter",
    "/service-request-portal",
)
_NEWS_HREF_HINTS = (
    "/news/", "/news/posts/", "/news/post/", "/posts/", "/news-notices",
    "news-", "/media-release", "/news-updates", "/newsroom/",
)


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def parse_news_feed(text: str) -> list[dict[str, Any]] | None:
    """Parse an RSS/Atom document; returns None when text is not a feed."""
    stripped = text.lstrip()
    if not (stripped.startswith("<?xml") or stripped.startswith("<rss") or stripped.startswith("<feed")):
        return None
    try:
        root_el = ET.fromstring(text.encode("utf-8", "replace"))
    except ET.ParseError:
        return None
    kind = _local_tag(root_el.tag)
    if kind not in ("rss", "feed", "rdf"):
        return None
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    entries = [el for el in root_el.iter() if _local_tag(el.tag) in ("item", "entry")]
    for entry in entries:
        title = url = date_label = excerpt = None
        for child in entry:
            tag = _local_tag(child.tag)
            if tag == "title":
                title = _clean(child.text)
            elif tag == "link":
                rel = (child.get("rel") or "").lower()
                if not url or rel == "alternate":
                    url = _clean(child.get("href") or child.text)
            elif tag in ("pubdate", "published", "updated", "date"):
                date_label = _clean(child.text)
            elif tag in ("description", "summary", "content"):
                excerpt = _strip_html(child.text, max_length=MAX_EXCERPT_LENGTH) if child.text else None
        if not title or not _valid_http_url(url) or url in seen:
            continue
        seen.add(url)
        title, split_date = _split_title_date(title)
        items.append({
            "title": _cap(title, MAX_TITLE_LENGTH) or "(untitled)",
            "url": url,
            "date": _iso_date_from_label(date_label) or split_date,
            "date_label": date_label,
            "excerpt": excerpt,
        })
    return items


def parse_news_listing(html_text: str, base_url: str) -> list[dict[str, Any]]:
    """Parse a city news listing page (article cards, linked headings, anchors).

    Candidates are merged in document order and deduplicated by URL.
    Generic navigation/category links (e.g. 'Media Releases & News') are
    excluded. Dates come only from <time datetime> attributes or explicit
    date text on the listing itself; otherwise date is null.
    """
    _DATE_ATTACHMENTS.clear()
    root = _parse_dom(html_text)
    ordered = _iter_nodes(root)
    index_of = {id(node): pos for pos, node in enumerate(ordered)}
    candidates: list[tuple[int, str, str]] = []  # (doc index, title, url)

    def container_date(container: _Node | None) -> tuple[str | None, str | None]:
        if container is None:
            return None, None
        time_node = _first(container, lambda n: n.tag == "time")
        if time_node is not None:
            raw = _clean(time_node.attrs.get("datetime"))
            iso = _iso_date_from_label(raw) or (raw[:10] if raw and re.match(r"\d{4}-\d{2}-\d{2}", raw) else None)
            label = _clean(_node_text(time_node)) or raw
            if iso:
                return iso, label
        text = _node_text(container)
        iso = _iso_date_from_label(text)
        return iso, None

    def add(node: _Node, title: str | None, url: str | None) -> None:
        title = _clean(title)
        url = _valid_http_url(url, base=base_url) if url else None
        if not title or not url or len(title) < 15:
            return
        if title.lower().rstrip(".") in _GENERIC_NEWS_TITLES:
            return
        path = urllib.parse.urlsplit(url).path.lower()
        if any(fragment in path for fragment in _GENERIC_NEWS_URL_FRAGMENTS):
            return
        candidates.append((index_of.get(id(node), 0), title, url))

    # 1) <article> cards: title link inside the card.
    for article in _iter_nodes(root):
        if article.tag != "article":
            continue
        link = _first(article, lambda n: n.tag == "a" and len(_clean(_node_text(n)) or "") >= 15)
        if link is None:
            continue
        title = _clean(_node_text(link))
        url = _valid_http_url(link.attrs.get("href"), base=base_url)
        if url:
            iso, label = container_date(article)
            candidates.append((index_of.get(id(article), 0), title or "", url))
            _attach_date(candidates, url, iso, label, article)

    # 2) Linked headings (Lincoln / Wainfleet / Port Colborne style listings).
    for heading in ordered:
        if heading.tag not in ("h2", "h3"):
            continue
        if any(a.tag in ("header", "nav", "footer") for a in _ancestors(heading)):
            continue
        title = _clean(_node_text(heading))
        if not title or len(title) < 20 or title.lower() in _GENERIC_NEWS_TITLES:
            continue
        link = _first(heading, lambda n: n.tag == "a" and n.attrs.get("href"))
        if link is None:
            wrapping = next((a for a in _ancestors(heading) if a.tag == "a" and a.attrs.get("href")), None)
            link = wrapping
        if link is None and heading.parent is not None:
            link = _first(heading.parent, lambda n: n.tag == "a" and n.attrs.get("href"))
        if link is None:
            continue
        url = _valid_http_url(link.attrs.get("href"), base=base_url)
        if url:
            container = heading.parent or heading
            iso, label = container_date(container)
            candidates.append((index_of.get(id(heading), 0), title, url))
            _attach_date(candidates, url, iso, label, container)

    # 3) Standalone anchors whose href looks like a news post (Umbraco-style lists).
    for node in ordered:
        if node.tag != "a":
            continue
        if any(a.tag in ("nav", "header", "footer") for a in _ancestors(node)):
            continue  # navigation/mega-menu links are not news items
        href = node.attrs.get("href") or ""
        if not any(hint in href.lower() for hint in _NEWS_HREF_HINTS):
            continue
        title = _clean(_node_text(node))
        url = _valid_http_url(href, base=base_url)
        if url and title:
            container = node.parent
            iso, label = container_date(container)
            candidates.append((index_of.get(id(node), 0), title, url))
            _attach_date(candidates, url, iso, label, container)

    candidates.sort(key=lambda item: item[0])
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _pos, title, url in candidates:
        if url in seen:
            continue
        seen.add(url)
        # Final generic-link filter (also covers article/heading candidates):
        path = urllib.parse.urlsplit(url).path.lower()
        segments = [seg for seg in path.split("/") if seg]
        if any(fragment in path for fragment in _GENERIC_NEWS_URL_FRAGMENTS):
            continue
        if len(segments) == 2 and segments[0] == "news" and segments[1].endswith("-news"):
            continue  # category landing page, e.g. /news/town-of-grimsby-news/
        if segments == ["news-notices-and-updates"]:
            continue  # section landing page, not a news item
        clean_title, split_date = _split_title_date(title)
        if clean_title.lower().rstrip(".") in _GENERIC_NEWS_TITLES or len(clean_title) < 15:
            continue
        meta = _DATE_ATTACHMENTS.get(url, {})
        items.append({
            "title": _cap(clean_title, MAX_TITLE_LENGTH) or "(untitled)",
            "url": url,
            "date": meta.get("date") or split_date,
            "date_label": meta.get("date_label"),
            "excerpt": meta.get("excerpt"),
        })
    _DATE_ATTACHMENTS.clear()
    return items


_DATE_ATTACHMENTS: dict[str, dict[str, Any]] = {}


def _attach_date(candidates: list, url: str, iso: str | None, label: str | None, container: _Node | None) -> None:
    excerpt = None
    if container is not None and container.tag == "article":
        para = _first(container, lambda n: n.tag == "p")
        if para is not None:
            excerpt = _cap(_clean(_node_text(para)), MAX_EXCERPT_LENGTH)
    existing = _DATE_ATTACHMENTS.get(url)
    if existing and existing.get("date") and not iso:
        # A later duplicate anchor must not erase a date already found.
        if excerpt and not existing.get("excerpt"):
            existing["excerpt"] = excerpt
        return
    _DATE_ATTACHMENTS[url] = {"date": iso, "date_label": label, "excerpt": excerpt}


def find_feed_link(html_text: str, base_url: str) -> str | None:
    """Find an RSS/Atom autodiscovery link on a listing page, if any."""
    root = _parse_dom(html_text)
    for node in _iter_nodes(root):
        if node.tag != "link":
            continue
        rel = (node.attrs.get("rel") or "").lower()
        typ = (node.attrs.get("type") or "").lower()
        if "alternate" in rel and ("rss" in typ or "atom" in typ or "xml" in typ):
            return _valid_http_url(node.attrs.get("href"), base=base_url)
    return None


def find_portal_link(html_text: str, base_url: str) -> str | None:
    """Find an external recreation registration portal link on a landing page."""
    root = _parse_dom(html_text)
    for node in _iter_nodes(root):
        if node.tag != "a":
            continue
        href = _clean((node.attrs.get("href") or "").replace("&amp;", "&"))
        if href and "activecommunities.com" in href.lower():
            return _valid_http_url(href, base=base_url)
    for node in _iter_nodes(root):
        if node.tag != "a":
            continue
        href = _clean((node.attrs.get("href") or "").replace("&amp;", "&"))
        text = (_clean(_node_text(node)) or "").lower()
        if href and "activenet" in href.lower() and "regist" in text:
            return _valid_http_url(href, base=base_url)
    return None


# ── contact-page parser ───────────────────────────────────────────────────────

_PHONE_RE = r"\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}"
_POSTAL_RE = r"[A-Z]\d[A-Z]\s?\d[A-Z]\d"
_STREET_SUFFIX = (
    r"(?:Street|St\.?|Avenue|Ave\.?|Road|Rd\.?|Drive|Dr\.?|Parkway|Pkwy\.?|"
    r"Square|Lane|Court|Crescent|Boulevard|Blvd\.?|Trail|Way|Highway|Hwy\.?)"
)


def parse_contact_html(html_text: str) -> dict[str, Any]:
    """Parse address/phone/fax/email/hours/title from a city contact page.

    Every field is extracted from the page itself; anything not found is
    None (never guessed). Footer blocks on these municipal sites carry
    'Address ... Phone ... Fax ... Email ... Hours of Operation ...' text,
    which the patterns below read directly.
    """
    root = _parse_dom(html_text)
    flat = _node_text(root)
    lined = _node_text(root, br="\n")

    phone: str | None = None
    tel_link = _first(root, lambda n: n.tag == "a" and (n.attrs.get("href") or "").lower().startswith("tel:"))
    if tel_link is not None:
        phone = _clean(_node_text(tel_link)) or _clean((tel_link.attrs.get("href") or "")[4:])
        if phone and not re.search(_PHONE_RE, phone):
            phone = None
    if phone is None:
        match = re.search(rf"(?:Phone|Telephone|Tel)\.?\s*:?\s*({_PHONE_RE})", flat, re.I)
        phone = match.group(1).strip() if match else None
    if phone is None:
        match = re.search(_PHONE_RE, flat)
        phone = match.group(0) if match else None

    fax: str | None = None
    fax_match = re.search(rf"Fax\.?\s*:?\s*({_PHONE_RE})", flat, re.I)
    if fax_match:
        fax = fax_match.group(1).strip()

    email: str | None = None
    for node in _iter_nodes(root):
        if node.tag != "a":
            continue
        href = node.attrs.get("href") or ""
        if href.lower().startswith("mailto:"):
            candidate = href[7:].split("?")[0].strip().lower()
            if "@" in candidate and "webmaster" not in candidate:
                email = candidate
                break

    address: str | None = None
    street = re.search(
        rf"(\d{{1,6}}\s+[A-Z][A-Za-z.'\-]*(?:\s+[A-Z][A-Za-z.'\-]*)*\s+{_STREET_SUFFIX}\b"
        rf"[^.]{{0,90}}?\b{_POSTAL_RE}\b)",
        flat,
    )
    if street:
        address = _clean(street.group(1))
    if address is None:
        pobox = re.search(
            rf"((?:P\.?O\.?\s*Box|Post\s*Office\s*Box)\s*\d+[^.]{{0,60}}?\b{_POSTAL_RE}\b)",
            flat,
        )
        if pobox:
            address = _clean(pobox.group(1))
    if address is None:
        # Smallest block (address/footer-ish element) that carries a postal code.
        best: str | None = None
        for node in _iter_nodes(root):
            if node.tag not in ("address", "footer", "p", "small", "div", "li", "span"):
                continue
            text = _clean(_node_text(node))
            if text and re.search(_POSTAL_RE, text) and len(text) <= 300:
                if best is None or len(text) < len(best):
                    best = text
        address = best

    hours: str | None = None
    _time_token = r"\d{1,2}(?::\d{2})?\s*(?:a\.m\.|p\.m\.|am|pm)"
    _range_re = re.compile(
        rf"{_time_token}\s*(?:to|-|–|—)\s*{_time_token}", re.I
    )
    range_match = _range_re.search(flat)
    if range_match is None:
        range_match = re.search(
            r"\d{1,2}:\d{2}\s*(?:a\.m\.|p\.m\.|am|pm)?\s*(?:to|-|–|—)\s*"
            r"\d{1,2}:\d{2}\s*(?:a\.m\.|p\.m\.|am|pm)?",
            flat, re.I,
        )
    if range_match is not None:
        window_start = max(0, range_match.start() - 140)
        window = flat[window_start:range_match.start()]
        start = range_match.start()
        for anchor in ("Hours of Operation", "Office Hours", "City Hall Hours", "Monday", "Mon.", "Mon "):
            idx = window.rfind(anchor)
            if idx != -1:
                start = window_start + idx
                if anchor == "Hours of Operation":
                    # include the label's value start, not the label itself
                    start = window_start + idx + len(anchor)
                    monday = window.rfind("Monday", idx)
                    if monday != -1:
                        start = window_start + monday
                break
        hours = _cap(_clean(flat[start:range_match.end()]), 200)
    if hours is None:
        for line in lined.split("\n"):
            if re.search(r"hours", line, re.I) and re.search(r"\d", line):
                suffix = re.sub(r"^.*?(?:hours(?:\s+of\s+operation)?)\s*:?\s*",
                                "", line, flags=re.I).strip()
                # Only accept time-bearing suffixes (a phone number is not hours).
                if (suffix and len(suffix) >= 8 and suffix.lower() != line.lower()
                        and re.search(r"(a\.m\.|p\.m\.|\bam\b|\bpm\b|monday|closed)", suffix, re.I)):
                    hours = _cap(suffix, 200)
                    break

    return {
        "page_title": _page_title(root),
        "address": _cap(address, 300),
        "phone": phone,
        "fax": fax,
        "email": email,
        "hours": _cap(hours, 200),
    }


# ── CKAN / Hub / ArcGIS parsers ───────────────────────────────────────────────

def parse_ckan_packages(payload: Any) -> tuple[int, list[dict[str, Any]]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("result"), dict):
        raise NiagaraError(
            "Open data (CKAN): unexpected response (expected a CKAN package_search object).",
            reason="bad_upstream_response",
        )
    result = payload["result"]
    if payload.get("success") is False:
        raise NiagaraError("Open data (CKAN): CKAN reported success=false.", reason="bad_upstream_response")
    total = result.get("count")
    total = int(total) if isinstance(total, int) and not isinstance(total, bool) else 0
    datasets: list[dict[str, Any]] = []
    for raw in result.get("results") or []:
        if not isinstance(raw, dict):
            continue
        name = _clean(raw.get("name"))
        if not name:
            continue
        org = raw.get("organization") if isinstance(raw.get("organization"), dict) else {}
        resources: list[dict[str, Any]] = []
        for res in (raw.get("resources") or [])[:5]:
            if not isinstance(res, dict):
                continue
            res_url = _valid_http_url(res.get("url"))
            if res_url:
                resources.append({
                    "name": _clean(res.get("name")),
                    "format": _clean(res.get("format")),
                    "url": res_url,
                })
        datasets.append({
            "title": _cap(_clean(raw.get("title")) or name, MAX_TITLE_LENGTH),
            "name": name,
            "url": f"{CKAN_BASE}/dataset/{urllib.parse.quote(name)}",
            "notes_excerpt": _strip_html(raw.get("notes"), max_length=MAX_EXCERPT_LENGTH),
            "organization": _clean(org.get("name")),
            "num_resources": int(raw["num_resources"]) if isinstance(raw.get("num_resources"), int) else None,
            "metadata_modified": _clean(raw.get("metadata_modified")),
            "resources": resources,
        })
    return total, datasets


def parse_hub_items(payload: Any, *, hub_base: str) -> list[dict[str, Any]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
        raise NiagaraError(
            "Open data (ArcGIS Hub): unexpected response (expected a GeoJSON FeatureCollection).",
            reason="bad_upstream_response",
        )
    items: list[dict[str, Any]] = []
    for feature in payload["features"]:
        if not isinstance(feature, dict):
            continue
        props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
        title = _clean(props.get("title")) or _clean(props.get("name"))
        if not title:
            continue
        url = _valid_http_url(props.get("url"))
        if not url and props.get("id"):
            url = f"{hub_base}/datasets/{urllib.parse.quote(str(props['id']))}_0"
        modified = props.get("modified")
        modified_iso = None
        if isinstance(modified, (int, float)) and not isinstance(modified, bool) and modified > 0:
            try:
                modified_iso = iso_utc(modified / 1000.0)
            except (OverflowError, OSError, ValueError):
                modified_iso = None
        items.append({
            "title": _cap(title, MAX_TITLE_LENGTH),
            "name": _clean(props.get("name")),
            "type": _clean(props.get("type")),
            "snippet": _strip_html(props.get("snippet") or props.get("description"),
                                    max_length=MAX_EXCERPT_LENGTH),
            "url": url,
            "modified": modified_iso,
            "owner": _clean(props.get("owner")),
        })
    return items


def parse_arcgis_features(payload: Any, *, layer: str) -> list[dict[str, Any]]:
    """Normalise ArcGIS FeatureServer query features (bounded caller-side)."""
    if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
        detail = ""
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            detail = _clean(payload["error"].get("message")) or ""
        raise NiagaraError(
            f"Welland ArcGIS ({layer}): unexpected response.{' ' + detail if detail else ''}",
            reason="bad_upstream_response",
        )
    out: list[dict[str, Any]] = []
    for feature in payload["features"]:
        attrs = feature.get("attributes") if isinstance(feature, dict) else None
        if not isinstance(attrs, dict):
            continue
        name = (
            _clean(attrs.get("Name")) or _clean(attrs.get("ParkName"))
            or _clean(attrs.get("name")) or _clean(attrs.get("NAME"))
        )
        if not name:
            continue
        amenities = [
            key for key, value in attrs.items()
            if key not in ("OBJECTID", "Name", "ParkName", "Address", "URL", "Type", "SubType")
            and isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
        ]
        out.append({
            "name": _cap(name, MAX_TITLE_LENGTH),
            "layer": layer,
            "type": _clean(attrs.get("Type")),
            "subtype": _clean(attrs.get("SubType")),
            "address": _cap(_clean(attrs.get("Address")), 200),
            "url": _valid_http_url(attrs.get("URL")),
            "amenities": amenities[:12],
        })
    return out


# ── transport ─────────────────────────────────────────────────────────────────


class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        _check_fetch_url(newurl, source="City/open-data site")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class NiagaraCitiesStore:
    """Cached, read-only access to the 12 Niagara city sites + open data."""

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
        self._settings, self._settings_errors = self._read_settings()

    # -- settings -------------------------------------------------------------

    def _read_settings(self) -> tuple[dict[str, Any], list[str]]:
        out = dict(DEFAULTS)
        errors: list[str] = []
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out, errors
        for key, default in DEFAULTS.items():
            try:
                value = settings.get(key, default)
            except Exception:  # noqa: BLE001 - settings service may refuse a key
                continue
            if value is None:
                continue
            out[key] = value
            if isinstance(value, bool) or not isinstance(value, int):
                try:
                    int(value)  # type: ignore[arg-type]
                except (TypeError, ValueError):
                    errors.append(f"{key}={value!r} is not an integer; using default {default}.")
                    out[key] = default
        return out, errors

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
            except NiagaraError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise NiagaraError(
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
                if "Supply a test implementation" not in str(exc):
                    from hermes_sdk import HttpError

                    if isinstance(exc, HttpError):
                        reason = "refused" if getattr(exc, "reason", "") == "refused" else "network"
                        raise NiagaraError(f"{source}: {exc}", reason=reason) from exc
                    raise NiagaraError(
                        f"{source}: request failed ({type(exc).__name__}).", reason="network"
                    ) from exc
            else:
                status = int(getattr(response, "status", 0) or 0)
                body = bytes(getattr(response, "body", b"") or b"")
                if len(body) > MAX_BODY_BYTES:
                    raise NiagaraError(f"{source}: response too large.", reason="too_large")
                if status == 429:
                    raise NiagaraError(f"{source}: rate limited (HTTP 429).", reason="rate_limited")
                if status == 404:
                    raise NiagaraError(f"{source}: HTTP 404 (not found).", reason="not_found")
                if not 200 <= status < 300:
                    detail = _http_error_detail(body)
                    message = f"{source}: HTTP {status}."
                    if detail:
                        message += f" {detail}"
                    raise NiagaraError(message, reason="http")
                return self._body_or_raise(source, body)

        request = urllib.request.Request(url, headers=headers, method="GET")
        opener = urllib.request.build_opener(_GuardedRedirect())
        try:
            with opener.open(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise NiagaraError(f"{source}: response too large.", reason="too_large")
                return self._body_or_raise(source, body)
        except NiagaraError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(getattr(exc, "code", 0) or 0)
            if code == 429:
                raise NiagaraError(f"{source}: rate limited (HTTP 429).", reason="rate_limited") from exc
            if code == 404:
                raise NiagaraError(f"{source}: HTTP 404 (not found).", reason="not_found") from exc
            try:
                detail = _http_error_detail(exc.read(400))
            except Exception:  # noqa: BLE001 - best-effort detail
                detail = ""
            message = f"{source}: HTTP {code}."
            if detail:
                message += f" {detail}"
            raise NiagaraError(message, reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
            raise NiagaraError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc

    @staticmethod
    def _body_or_raise(source: str, body: bytes) -> bytes:
        if not body.strip():
            raise NiagaraError(f"{source}: empty response.", reason="bad_upstream_response")
        return body

    def _fetch_text(self, source: str, url: str) -> str:
        return self._fetch_bytes(
            source, url, accept="text/html;q=0.9, application/rss+xml;q=0.8, */*;q=0.5"
        ).decode("utf-8", "replace")

    def _fetch_json(self, source: str, url: str) -> Any:
        body = self._fetch_bytes(source, url, accept="application/json")
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise NiagaraError(
                f"{source}: response was not valid JSON.", reason="bad_upstream_response"
            ) from exc

    # -- cache ----------------------------------------------------------------

    @staticmethod
    def _state_key(key: str) -> str:
        safe = re.sub(r"[^A-Za-z0-9_:\-\.]", "-", key)
        return f"feed.cache.{safe}"

    def _read_cache(self, key: str) -> dict[str, Any] | None:
        state = getattr(self._services, "state", None)
        if state is None:
            return None
        try:
            entry = state.get(self._state_key(key))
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
            state.set(self._state_key(key), {"fetched_at": fetched_at, "data": data})
        except Exception:  # noqa: BLE001 - cache is best-effort
            pass

    def _load_cached(self, key: str, loader: Callable[[], Any]) -> tuple[Any, dict[str, Any]]:
        ttl = self._cache_ttl()
        now = float(self._clock())
        cached = self._read_cache(key)
        if cached is not None and ttl > 0:
            age = now - cached["fetched_at"]
            if 0 <= age < ttl:
                return cached["data"], {
                    "cached": True, "stale": False,
                    "fetched_at": iso_utc(cached["fetched_at"]),
                    "cache_age_seconds": int(age),
                }
        try:
            data = loader()
        except NiagaraError as exc:
            if cached is not None and ttl > 0:
                age = max(0, now - cached["fetched_at"])
                return cached["data"], {
                    "cached": True, "stale": True,
                    "fetched_at": iso_utc(cached["fetched_at"]),
                    "cache_age_seconds": int(age),
                    "cache_error": str(exc),
                }
            raise
        if ttl > 0:
            self._write_cache(key, data, now)
        return data, {
            "cached": False, "stale": False,
            "fetched_at": iso_utc(now), "cache_age_seconds": 0,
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

    # -- validation -------------------------------------------------------------

    @staticmethod
    def _validate_limit(value: Any, *, default: int, maximum: int, label: str) -> int:
        if value is None or value == "":
            return default
        if isinstance(value, bool):
            raise NiagaraError(f"{label} must be an integer.", reason=f"invalid_{label}")
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise NiagaraError(f"{label} must be an integer.", reason=f"invalid_{label}") from exc
        return max(1, min(number, maximum))

    @staticmethod
    def _validate_query(query: Any) -> str:
        if query is None:
            return ""
        text = str(query).strip()
        if len(text) > MAX_QUERY_LENGTH:
            raise NiagaraError(
                f"query must be at most {MAX_QUERY_LENGTH} characters.", reason="invalid_query"
            )
        if any(ord(ch) < 32 for ch in text):
            raise NiagaraError("query must not contain control characters.", reason="invalid_query")
        return text

    # -- loaders ----------------------------------------------------------------

    def _contact_data(self, city: dict[str, Any]) -> dict[str, Any]:
        slug = city["slug"]
        source_url = city["contact_url"]
        source_label = "contact page" if city["contact_configured"] else "homepage"
        try:
            parsed = parse_contact_html(
                self._fetch_text(f"{city['name']} contact page", source_url)
            )
        except NiagaraError as exc:
            if city["contact_configured"]:
                # Fall back to homepage/footer extraction per spec.
                homepage = city["base_url"] + "/"
                parsed = parse_contact_html(
                    self._fetch_text(f"{city['name']} homepage", homepage)
                )
                parsed["source_urls"] = [homepage]
                parsed["source_label"] = "homepage (contact page unavailable: " + str(exc) + ")"
                parsed["fallback_note"] = (
                    "The configured contact page could not be fetched; fields below "
                    "were parsed from the homepage/footer instead."
                )
                return parsed
            raise
        parsed["source_urls"] = [source_url]
        parsed["source_label"] = source_label
        parsed["fallback_note"] = None
        # Fill still-missing core fields from the homepage when the contact
        # page publishes neither phone nor address.
        if city["contact_configured"] and parsed.get("phone") is None and parsed.get("address") is None:
            homepage = city["base_url"] + "/"
            try:
                home_parsed = parse_contact_html(
                    self._fetch_text(f"{city['name']} homepage", homepage)
                )
            except NiagaraError:
                home_parsed = None
            if home_parsed:
                filled: list[str] = []
                for field in ("address", "phone", "fax", "email", "hours"):
                    if parsed.get(field) is None and home_parsed.get(field):
                        parsed[field] = home_parsed[field]
                        filled.append(field)
                if filled:
                    parsed["source_urls"].append(homepage)
                    parsed["fallback_note"] = (
                        "Contact page published no phone/address; missing fields "
                        f"({', '.join(filled)}) were filled from the homepage/footer."
                    )
        return parsed

    def _news_data(self, city: dict[str, Any]) -> list[dict[str, Any]]:
        text = self._fetch_text(f"{city['name']} news", city["news_url"])
        feed_items = parse_news_feed(text)
        if feed_items is not None:
            return feed_items[:NEWS_FETCH_LIMIT]
        items = parse_news_listing(text, city["news_url"])
        if not items:
            feed_url = find_feed_link(text, city["news_url"])
            if feed_url:
                try:
                    feed_text = self._fetch_text(f"{city['name']} news feed", feed_url)
                    feed_items = parse_news_feed(feed_text)
                    if feed_items:
                        return feed_items[:NEWS_FETCH_LIMIT]
                except NiagaraError:
                    pass
        return items[:NEWS_FETCH_LIMIT]

    def _recreation_landing_link(self, city: dict[str, Any]) -> str | None:
        text = self._fetch_text(
            f"{city['name']} recreation page", city["recreation_landing_url"]
        )
        return find_portal_link(text, city["recreation_landing_url"])

    def _ckan_search(self, *, org: str | None, query: str, rows: int) -> tuple[int, list[dict[str, Any]]]:
        parts = []
        if org:
            parts.append(f"organization:{org}")
        if query:
            parts.append(query)
        params = {"q": " ".join(parts), "rows": str(rows)}
        url = f"{CKAN_PACKAGE_SEARCH}?{urllib.parse.urlencode(params)}"
        return parse_ckan_packages(self._fetch_json("Niagara Open Data (CKAN)", url))

    def _hub_search(self, city: dict[str, Any], query: str, rows: int) -> list[dict[str, Any]]:
        hub = city["hub_url"]
        params: dict[str, str] = {"limit": str(rows)}
        if query:
            params["q"] = query
        url = f"{hub}/api/search/v1/collections/all/items?{urllib.parse.urlencode(params)}"
        return parse_hub_items(self._fetch_json(f"{city['name']} ArcGIS Hub", url), hub_base=hub)

    def _welland_facilities_data(self, fetch_rows: int) -> dict[str, Any]:
        """Bounded Welland Municipal_Facilities + Parks FeatureServer queries."""
        facilities: list[dict[str, Any]] = []
        parks: list[dict[str, Any]] = []
        errors: dict[str, str] = {}
        for label, service, bucket in (
            ("facilities", WELLAND_FACILITIES_SERVICE, facilities),
            ("parks", WELLAND_PARKS_SERVICE, parks),
        ):
            params = {
                "where": "1=1",
                "outFields": "*",
                "returnGeometry": "false",
                "resultRecordCount": str(fetch_rows),
                "f": "json",
            }
            url = f"{WELLAND_ARCGIS_BASE}/{service}/FeatureServer/0/query?{urllib.parse.urlencode(params)}"
            try:
                payload = self._fetch_json(f"Welland ArcGIS {label}", url)
                bucket.extend(parse_arcgis_features(payload, layer=label))
            except NiagaraError as exc:
                errors[label] = str(exc)
        if errors and len(errors) == 2:
            raise NiagaraError(
                f"Welland facility layers unavailable — facilities: {errors['facilities']} "
                f"Parks: {errors['parks']}",
                reason="network",
            )
        return {"facilities": facilities, "parks": parks, "errors": errors}

    # -- public operations --------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """Per-city reachability matrix (homepage + CKAN org counts).

        Unlike the data tools, cities_status reports failures per city
        instead of raising: unreachable cities get reachable=false with a
        labelled error. ok is true when at least one city is reachable.
        """
        now_ts = float(self._clock())
        rows: list[dict[str, Any]] = []
        errors: dict[str, str] = {}
        for city in CITIES:
            slug = city["slug"]
            row: dict[str, Any] = {
                "slug": slug,
                "name": city["name"],
                "domain": city["domain"],
                "base_url": city["base_url"],
                "homepage_url": city["base_url"] + "/",
                "reachable": False,
                "page_title": None,
                "phone_found": False,
                "ckan_org": city["ckan_org"],
                "ckan_dataset_count": None,
                "hub_url": city["hub_url"],
                "error": None,
            }
            try:
                def _homepage(city=city) -> dict[str, Any]:
                    parsed = parse_contact_html(
                        self._fetch_text(f"{city['name']} homepage", city["base_url"] + "/")
                    )
                    return {
                        "page_title": parsed.get("page_title"),
                        "phone_found": bool(parsed.get("phone")),
                    }

                home, meta = self._load_cached(f"status:{slug}", _homepage)
                row["reachable"] = True
                row["page_title"] = home.get("page_title")
                row["phone_found"] = bool(home.get("phone_found"))
                row["fetched_at"] = meta["fetched_at"]
                row["cached"] = bool(meta.get("cached"))
                row["stale"] = bool(meta.get("stale"))
            except NiagaraError as exc:
                row["error"] = str(exc)
                errors[slug] = str(exc)
            if city["ckan_org"]:
                org = city["ckan_org"]
                try:
                    def _ckan_count(org=org) -> dict[str, Any]:
                        total, _items = self._ckan_search(org=org, query="", rows=1)
                        return {"count": total}

                    count_data, _meta = self._load_cached(f"ckan-count:{org}", _ckan_count)
                    row["ckan_dataset_count"] = count_data.get("count")
                except NiagaraError as exc:
                    row["ckan_error"] = str(exc)
            rows.append(row)
        reachable = sum(1 for r in rows if r["reachable"])
        return {
            "ok": reachable > 0,
            "plugin": "niagara-cities-desk",
            "version": VERSION,
            "checked_at": iso_utc(now_ts),
            "fetched_at": iso_utc(now_ts),
            "source": "12 Niagara municipality sites + Niagara Open Data CKAN",
            "verified_at": VERIFIED_AT,
            "allowed_hosts": sorted(ALLOWED_HOSTS),
            "reachable": reachable > 0,
            "summary": {
                "total": len(rows),
                "reachable": reachable,
                "unreachable": len(rows) - reachable,
                "with_ckan_org": sum(1 for r in rows if r["ckan_org"]),
                "with_arcgis_hub": sum(1 for r in rows if r["hub_url"]),
            },
            "cities": rows,
            "supported_cities": list(SUPPORTED_SLUGS),
            "errors": errors,
            "settings": {
                "cache_ttl_seconds": self._cache_ttl(),
                "request_timeout_seconds": self._timeout(),
            },
            "settings_errors": list(self._settings_errors),
            "note": (
                "cities_status fetches each city homepage (through the cache) and "
                "reports a reachability matrix; CKAN dataset counts come from a "
                "rows=1 package_search per configured organization. A city that "
                "cannot be fetched is labelled with its error instead of raising."
            ),
            "caveats": list(CAVEATS),
        }

    def info(self, city: Any) -> dict[str, Any]:
        cfg = resolve_city(city)
        data, meta = self._load_cached(
            f"info:{cfg['slug']}", lambda: self._contact_data(cfg)
        )
        source_urls = data.get("source_urls") or [cfg["contact_url"]]
        note = (
            f"Parsed live from the {cfg['name']} "
            f"{data.get('source_label') or 'contact page'} at fetch time "
            f"({', '.join(source_urls)}). Unknown fields are null — never guessed."
        )
        if data.get("fallback_note"):
            note += f" {data['fallback_note']}"
        return {
            "ok": True,
            "fetched_at": meta["fetched_at"],
            "source": source_urls[0],
            "source_url": source_urls[0],
            "source_urls": source_urls,
            **self._meta_fields(meta),
            "city": cfg["slug"],
            "name": cfg["name"],
            "domain": cfg["domain"],
            "base_url": cfg["base_url"],
            "page_title": data.get("page_title"),
            "address": data.get("address"),
            "phone": data.get("phone"),
            "fax": data.get("fax"),
            "email": data.get("email"),
            "hours": data.get("hours"),
            "contact_url": cfg["contact_url"],
            "note": note,
            "caveats": list(CAVEATS),
        }

    # Friendly long-name aliases.
    city_info = info

    def news(self, city: Any, *, limit: Any = DEFAULT_NEWS_LIMIT) -> dict[str, Any]:
        cfg = resolve_city(city)
        cap = self._validate_limit(limit, default=DEFAULT_NEWS_LIMIT, maximum=MAX_NEWS_LIMIT, label="limit")
        data, meta = self._load_cached(
            f"news:{cfg['slug']}", lambda: self._news_data(cfg)
        )
        page = list(data)[:cap]
        note = (
            f"Latest items parsed live from the {cfg['name']} news listing "
            f"({cfg['news_url']}); dates are reported only when the listing shows them."
        )
        if not page:
            note += " No news items could be parsed from the listing right now — an empty list is reported as-is, never invented."
        return {
            "ok": True,
            "fetched_at": meta["fetched_at"],
            "source": cfg["news_url"],
            "source_url": cfg["news_url"],
            **self._meta_fields(meta),
            "city": cfg["slug"],
            "name": cfg["name"],
            "limit": cap,
            "total_on_page": len(data),
            "count": len(page),
            "news": page,
            "note": note,
            "caveats": list(CAVEATS),
        }

    city_news = news

    def recreation(self, city: Any, *, limit: Any = DEFAULT_FACILITY_LIMIT) -> dict[str, Any]:
        cfg = resolve_city(city)
        cap = self._validate_limit(limit, default=DEFAULT_FACILITY_LIMIT, maximum=MAX_FACILITY_LIMIT, label="limit")
        errors: dict[str, str] = {}
        portal_url = cfg["recreation_portal_url"]
        landing_meta: dict[str, Any] = {"cached": False, "stale": False, "cache_age_seconds": 0}
        try:
            landing_data, landing_meta = self._load_cached(
                f"recreation-landing:{cfg['slug']}",
                lambda: {"portal_url": self._recreation_landing_link(cfg)},
            )
            if landing_data.get("portal_url"):
                portal_url = landing_data["portal_url"]
        except NiagaraError as exc:
            errors["recreation_landing"] = str(exc)
            # Configured static deep link (when known) still stands.
        facilities: list[dict[str, Any]] = []
        facility_errors: dict[str, str] = {}
        facilities_fetched_at = None
        if cfg["slug"] == "welland":
            try:
                fdata, fmeta = self._load_cached(
                    "welland-facilities",
                    lambda: self._welland_facilities_data(MAX_FACILITY_LIMIT),
                )
                facility_errors = dict(fdata.get("errors") or {})
                merged = list(fdata.get("facilities") or []) + list(fdata.get("parks") or [])
                facilities = merged[:cap]
                facilities_fetched_at = fmeta["fetched_at"]
                if facility_errors:
                    errors["welland_facilities"] = "; ".join(
                        f"{k}: {v}" for k, v in sorted(facility_errors.items())
                    )
            except NiagaraError as exc:
                errors["welland_facilities"] = str(exc)
        note = (
            f"Registration portal deep link for {cfg['name']}: {portal_url or 'none found — see the landing page'} "
            f"(landing page: {cfg['recreation_landing_url']}). This plugin never "
            "attempts logged-in booking; register on the city/portal site."
        )
        if cfg["slug"] == "welland":
            note += (
                " Facility highlights are a bounded live query "
                f"({WELLAND_ARCGIS_BASE}/{WELLAND_FACILITIES_SERVICE} and "
                f"{WELLAND_PARKS_SERVICE}, where=1=1, resultRecordCount<={MAX_FACILITY_LIMIT})."
            )
        else:
            note += " No public FeatureServer facility layer is queried for this city; facility highlights are empty rather than invented."
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": cfg["recreation_landing_url"],
            "source_url": cfg["recreation_landing_url"],
            **self._meta_fields(landing_meta),
            "city": cfg["slug"],
            "name": cfg["name"],
            "limit": cap,
            "registration_landing_url": cfg["recreation_landing_url"],
            "registration_portal_url": portal_url,
            "account_required": True if portal_url else None,
            "account_note": cfg["recreation_note"],
            "facility_highlights": facilities,
            "facility_count": len(facilities),
            "facilities_fetched_at": facilities_fetched_at,
            "facility_errors": facility_errors,
            "errors": errors,
            "partial": bool(errors),
            "note": note,
            "caveats": list(CAVEATS),
        }

    city_recreation = recreation

    def permits(self, city: Any) -> dict[str, Any]:
        cfg = resolve_city(city)
        errors: dict[str, str] = {}
        datasets: list[dict[str, Any]] = []
        ckan_count: int | None = None
        if cfg["ckan_org"]:
            org = cfg["ckan_org"]
            try:
                def _permits_loader(org=org) -> dict[str, Any]:
                    total, items = self._ckan_search(org=org, query="permits", rows=20)
                    kept = [
                        d for d in items
                        if "permit" in (d["name"] + " " + (d["title"] or "")).lower()
                    ]
                    return {"count": total, "datasets": kept}

                pdata, _meta = self._load_cached(f"permits-ckan:{cfg['slug']}", _permits_loader)
                ckan_count = pdata.get("count")
                datasets = list(pdata.get("datasets") or [])
            except NiagaraError as exc:
                errors["ckan"] = str(exc)
        if cfg["slug"] == "welland":
            datasets = datasets + [{
                "title": "Building Permits (pre-May 2019) — ArcGIS FeatureServer",
                "name": WELLAND_BUILDING_PERMITS_SERVICE,
                "url": (
                    f"{WELLAND_ARCGIS_BASE}/{WELLAND_BUILDING_PERMITS_SERVICE}"
                    "/FeatureServer/0/query?where=1%3D1&outFields=*&f=json"
                ),
                "notes_excerpt": "Tabular building permits issued 2004 to May 2019 (Welland ArcGIS OpenData layer; link only, not fetched here).",
                "organization": "city-of-welland",
                "num_resources": None,
                "metadata_modified": None,
                "resources": [],
                "source": "arcgis",
            }]
        service_request_portal = None
        if cfg["slug"] == "st-catharines":
            service_request_portal = (
                "https://www.stcatharines.ca/news-notices-and-updates/service-request-portal/"
            )
        note = (
            "Permit search is a deep link to the city's permit/application pages"
            + (f" ({cfg['permit_search_url']})" if cfg["permit_search_url"] else "")
            + " — search happens on the city site (CityView/CloudPermit style), never through this plugin."
        )
        if cfg["ckan_org"]:
            note += f" Open permit datasets come from Niagara Open Data organization:{cfg['ckan_org']}."
        else:
            note += " This municipality has no Niagara Open Data CKAN organization, so no open permit datasets are listed."
        if service_request_portal:
            note += (
                " St. Catharines service requests can be looked up on the Service "
                "Request Portal by request number + last name — deep-link only; "
                "this plugin never performs that lookup."
            )
        if errors:
            note += " CKAN permit-dataset lookup failed and is labelled in errors; the deep link above still applies."
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": cfg["permit_search_url"] or cfg["base_url"],
            "city": cfg["slug"],
            "name": cfg["name"],
            "permit_search_url": cfg["permit_search_url"],
            "deep_link_only": True,
            "service_request_portal_url": service_request_portal,
            "ckan_org": cfg["ckan_org"],
            "ckan_total_count": ckan_count,
            "count": len(datasets),
            "datasets": datasets,
            "errors": errors,
            "partial": bool(errors),
            "note": note,
            "caveats": list(CAVEATS),
        }

    city_permits = permits

    def opendata(self, city: Any, *, query: Any = "", limit: Any = DEFAULT_OPENDATA_LIMIT) -> dict[str, Any]:
        cfg = resolve_city(city)
        text = self._validate_query(query)
        cap = self._validate_limit(limit, default=DEFAULT_OPENDATA_LIMIT, maximum=MAX_OPENDATA_LIMIT, label="limit")
        errors: dict[str, str] = {}
        ckan_section: dict[str, Any] = {
            "configured": bool(cfg["ckan_org"]),
            "organization": cfg["ckan_org"],
            "count": None,
            "search_url": (
                f"https://niagaraopendata.ca/dataset?q={urllib.parse.quote_plus('organization:' + cfg['ckan_org'] + (' ' + text if text else ''))}"
                if cfg["ckan_org"] else "https://niagaraopendata.ca/dataset"
            ),
            "datasets": [],
        }
        hub_section: dict[str, Any] = {
            "configured": bool(cfg["hub_url"]),
            "base_url": cfg["hub_url"],
            "count": 0 if not cfg["hub_url"] else None,
            "items": [],
        }
        attempted = 0
        succeeded = 0
        if cfg["ckan_org"]:
            attempted += 1
            org = cfg["ckan_org"]
            try:
                def _ckan_loader(org=org, text=text, cap=cap) -> dict[str, Any]:
                    total, items = self._ckan_search(org=org, query=text, rows=cap)
                    return {"count": total, "datasets": items}

                cdata, _meta = self._load_cached(
                    f"opendata-ckan:{cfg['slug']}:{text.lower()}:{cap}", _ckan_loader
                )
                ckan_section["count"] = cdata.get("count")
                ckan_section["datasets"] = list(cdata.get("datasets") or [])
                succeeded += 1
            except NiagaraError as exc:
                errors["ckan"] = str(exc)
        if cfg["hub_url"]:
            attempted += 1
            try:
                def _hub_loader(cfg=cfg, text=text, cap=cap) -> list[dict[str, Any]]:
                    return self._hub_search(cfg, text, cap)

                hdata, _meta = self._load_cached(
                    f"opendata-hub:{cfg['slug']}:{text.lower()}:{cap}", _hub_loader
                )
                hub_section["items"] = list(hdata or [])
                hub_section["count"] = len(hub_section["items"])
                succeeded += 1
            except NiagaraError as exc:
                errors["arcgis_hub"] = str(exc)
        if attempted and not succeeded:
            detail = "; ".join(f"{k}: {v}" for k, v in sorted(errors.items()))
            raise NiagaraError(
                f"Open data for {cfg['name']} unavailable — {detail}", reason="network"
            )
        notes: list[str] = []
        if cfg["ckan_org"]:
            notes.append(
                f"CKAN datasets from niagaraopendata.ca organization:{cfg['ckan_org']} "
                f"(total {ckan_section['count']})."
            )
        else:
            notes.append(
                "This municipality has no Niagara Open Data CKAN organization as of "
                "2027-01-02, so its CKAN section is empty rather than invented."
            )
        if cfg["hub_url"]:
            notes.append(f"ArcGIS Hub items from {cfg['hub_url']} (OGC records search API).")
        if not cfg["ckan_org"] and not cfg["hub_url"]:
            notes.append(
                "No CKAN organization or ArcGIS Hub is configured for this city yet; "
                "see niagaraopendata.ca for regional datasets."
            )
        if errors:
            notes.append("One source failed and is labelled in errors; the other still returns.")
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": cfg["ckan_org"] and CKAN_PACKAGE_SEARCH or (cfg["hub_url"] or CKAN_BASE),
            "city": cfg["slug"],
            "name": cfg["name"],
            "query": text,
            "limit": cap,
            "ckan": ckan_section,
            "arcgis_hub": hub_section,
            "dataset_count": len(ckan_section["datasets"]),
            "hub_count": len(hub_section["items"]),
            "errors": errors,
            "partial": bool(errors),
            "note": " ".join(notes),
            "caveats": list(CAVEATS),
        }

    city_opendata = opendata

    def digest(self, *, limit_per_city: Any = DEFAULT_DIGEST_LIMIT) -> dict[str, Any]:
        cap = self._validate_limit(limit_per_city, default=DEFAULT_DIGEST_LIMIT, maximum=MAX_DIGEST_LIMIT, label="limit_per_city")
        sections: list[dict[str, Any]] = []
        errors: dict[str, str] = {}
        total = 0
        for city in CITIES:
            slug = city["slug"]
            try:
                result = self.news(slug, limit=cap)
                items = list(result.get("news") or [])
                total += len(items)
                sections.append({
                    "city": slug,
                    "name": city["name"],
                    "ok": True,
                    "source_url": result.get("source_url"),
                    "fetched_at": result.get("fetched_at"),
                    "count": len(items),
                    "news": items,
                    "error": None,
                })
            except NiagaraError as exc:
                errors[slug] = str(exc)
                sections.append({
                    "city": slug,
                    "name": city["name"],
                    "ok": False,
                    "source_url": city["news_url"],
                    "fetched_at": None,
                    "count": 0,
                    "news": [],
                    "error": str(exc),
                })
        if len(errors) == len(CITIES):
            detail = "; ".join(f"{k}: {v}" for k, v in sorted(errors.items()))
            raise NiagaraError(f"Cities digest unavailable — every city news source failed: {detail}", reason="network")
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "Niagara municipality news listings (12 cities)",
            "limit_per_city": cap,
            "total_items": total,
            "cities_ok": len(CITIES) - len(errors),
            "cities_failed": len(errors),
            "cities": sections,
            "errors": errors,
            "partial": bool(errors),
            "supported_cities": list(SUPPORTED_SLUGS),
            "note": (
                "Combined latest news across all supported cities (up to "
                "limit_per_city each, in each city's listing order). A city whose "
                "news page cannot be fetched is labelled in errors with "
                "partial=true instead of invented entries."
            ),
            "caveats": list(CAVEATS),
        }

    cities_digest = digest
    cities_status = status


__all__ = [
    "ALLOWED_HOSTS",
    "CITIES",
    "CITIES_BY_SLUG",
    "CKAN_PACKAGE_SEARCH",
    "DEFAULT_DIGEST_LIMIT",
    "DEFAULT_FACILITY_LIMIT",
    "DEFAULT_NEWS_LIMIT",
    "DEFAULT_OPENDATA_LIMIT",
    "MAX_DIGEST_LIMIT",
    "MAX_FACILITY_LIMIT",
    "MAX_NEWS_LIMIT",
    "MAX_OPENDATA_LIMIT",
    "MAX_QUERY_LENGTH",
    "NiagaraCitiesStore",
    "NiagaraError",
    "SUPPORTED_SLUGS",
    "VERSION",
    "parse_arcgis_features",
    "parse_ckan_packages",
    "parse_contact_html",
    "parse_hub_items",
    "parse_news_feed",
    "parse_news_listing",
    "resolve_city",
]
