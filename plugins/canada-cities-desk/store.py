"""Canada Cities Desk store (canada-cities-desk plugin).

Read-only reader for 19 Canadian cities, live-verified on 2027-01-02.
Generalizes the niagara-cities-desk patterns (per-city config,
allowed-hosts enforcement, HttpService + urllib fallback, profile-state
cache, FakeServices-compatible injected fetcher) to heterogeneous
per-city open-data portals:

- CKAN: Toronto (ckan0.cf.opendata.inter.prod-toronto.ca behind
  open.toronto.ca), Montreal (donnees.montreal.ca), Regina
  (openregina.ca — its Building Permit Report dataset answers permits).
- Socrata: Calgary (data.calgary.ca, permits c2es-76ed) and Edmonton
  (data.edmonton.ca, permits 24uj-dj8v, 311 requests q7ua-agfg) via the
  SODA JSON API and the Socrata catalog API; an optional app token
  setting is sent as a header and never echoed.
- Huwise ODS: Vancouver (opendata.vancouver.ca, explore v2.1 catalog;
  the old CKAN-style /api/3/action path no longer exists there).
- ArcGIS Hub OGC records search (/api/search/v1/collections/all/items):
  Mississauga, Brampton, London, Barrie, Milton, Victoria.
- Directory / page-scraped: Whitehorse dated shapefile downloads on
  data.whitehorse.ca; Kamloops BC Transit systems from the BC Transit
  open-data page.
- No verified API (honest degradation to contact/news/deep links):
  Quebec City (donnees.ville.quebec.qc.ca timed out on probe),
  Yellowknife, Caledon, Halton Hills, Sarnia.

City sites: contact details are parsed live from each city's contact
page (homepage/footer as fallback) — no personal data is hardcoded.
News comes from each city's news listing (or RSS/Atom when served).
Recreation registration portals (ActiveNet/PerfectMind/RecDesk/Xplor
style) and permit searches are deep links only — NEVER logged into.
Transport mirrors the other first-party desks: primary path is Eva's
``services.http.request`` (HttpService), with an injected ``fetcher``
hook for offline tests and a guarded stdlib ``urllib`` fallback. Every
request is checked against ALLOWED_HOSTS before it is sent. Parsed
results are cached in profile plugin state for ``cache_ttl_seconds``
(default 300; 0 disables); a failed refresh serves the last cached
reading labelled ``stale``.
"""
from __future__ import annotations

import html
import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "EvaCanadaCities/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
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
DEFAULT_PERMIT_RECORDS = 10
MAX_PERMIT_RECORDS = 25

SOCRATA_CATALOG_BASE = "https://api.us.socrata.com/api/catalog/v1"
BCTRANSIT_OPEN_DATA_URL = "https://www.bctransit.com/open-data/"

_ACCOUNT_NOTE = (
    "Account-based registration portal (ActiveNet/Active Communities style): "
    "create an account on the portal to register. This plugin only deep-links "
    "— it never logs in or books programs."
)
_PERFECTMIND_NOTE = (
    "Account-based registration portal (PerfectMind/Xplor style): "
    "create an account on the portal to register. This plugin only deep-links "
    "— it never logs in or books programs."
)
_GENERIC_REC_NOTE = (
    "Program registration, where offered, happens on the city site/portal "
    "linked here and may require an account. Deep links only — this plugin "
    "never logs in or books."
)

# Per-city config. Portal fields by portal_type:
#   ckan:       ckan_api_base, ckan_portal_base, ckan_org
#   socrata:    socrata_domain, socrata_permits={dataset,title,address_field,
#               date_field,number_field,status_field,type_field}
#   arcgis_hub: hub_url
#   ods:        ods_base
#   directory:  directory_url (Whitehorse dated downloads)
#   bctransit:  bctransit_system (keyword matched against page headings)
#   none:       no searchable API verified; opendata_landing_url deep link only
# news_url/contact_url etc. may be absolute overrides (absolute: prefix in row).
_CITY_ROWS: tuple[dict[str, Any], ...] = (
    {"slug": "toronto", "name": "City of Toronto", "domain": "toronto.ca",
     "base_url": "https://www.toronto.ca", "contact_path": "/contact-us/",
     "news_path": "/news/", "rec_path": "/explore-enjoy/parks-recreation/",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "/services-payments/building-construction/building-permit/",
     "portal_type": "ckan", "ckan_api_base": "https://ckan0.cf.opendata.inter.prod-toronto.ca/api/3/action",
     "ckan_portal_base": "https://open.toronto.ca", "ckan_org": "city-of-toronto",
     "opendata_landing_url": "https://open.toronto.ca"},
    {"slug": "montreal", "name": "Ville de Montréal", "domain": "montreal.ca",
     "base_url": "https://montreal.ca", "contact_path": "/en/contact-us",
     "news_path": "/en/news", "rec_path": "/en/sports-and-recreation",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "ckan", "ckan_api_base": "https://donnees.montreal.ca/api/3/action",
     "ckan_portal_base": "https://donnees.montreal.ca", "ckan_org": "ville-de-montreal",
     "opendata_landing_url": "https://donnees.montreal.ca"},
    {"slug": "mississauga", "name": "City of Mississauga", "domain": "mississauga.ca",
     "base_url": "https://www.mississauga.ca", "contact_path": "/contact-us/",
     "news_path": "/city-of-mississauga-news/news/", "rec_path": "/recreation-and-sports/",
     "rec_portal_url": "https://anc.ca.apm.activecommunities.com/activemississauga/home",
     "rec_note": _ACCOUNT_NOTE,
     "permit_path": "/services-and-programs/building-and-renovating/building-permits/",
     "portal_type": "arcgis_hub", "hub_url": "https://opendata-mississauga.hub.arcgis.com",
     "opendata_landing_url": "https://data.mississauga.ca"},
    {"slug": "calgary", "name": "City of Calgary", "domain": "calgary.ca",
     "base_url": "https://www.calgary.ca", "contact_path": "/311.html",
     "news_path": "absolute:https://newsroom.calgary.ca/", "rec_path": "/parks-recreation.html",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "absolute:https://data.calgary.ca/d/c2es-76ed",
     "portal_type": "socrata", "socrata_domain": "data.calgary.ca",
     "socrata_permits": {"dataset": "c2es-76ed", "title": "Building Permits",
                         "address_field": "originaladdress", "date_field": "issueddate",
                         "number_field": "permitnum", "status_field": "statuscurrent",
                         "type_field": "permittype"},
     "opendata_landing_url": "https://data.calgary.ca"},
    {"slug": "edmonton", "name": "City of Edmonton", "domain": "edmonton.ca",
     "base_url": "https://www.edmonton.ca", "contact_path": "/contactus",
     "news_path": "/news", "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "/search?q=Building+permits",
     "portal_type": "socrata", "socrata_domain": "data.edmonton.ca",
     "socrata_permits": {"dataset": "24uj-dj8v", "title": "General Building Permits",
                         "address_field": "address", "date_field": "permit_date",
                         "number_field": "row_id", "status_field": None,
                         "type_field": "job_category"},
     "opendata_landing_url": "https://data.edmonton.ca"},
    {"slug": "quebec-city", "name": "Ville de Québec", "domain": "ville.quebec.qc.ca",
     "base_url": "https://www.ville.quebec.qc.ca", "contact_path": None,
     "news_path": "/apropos/espace-presse/actualites/",
     "rec_path": "/citoyens/loisirs_sports/index.aspx",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "/citoyens/reglements_permis/info-permis.aspx",
     "portal_type": "none",
     "opendata_landing_url": "https://donnees.ville.quebec.qc.ca/"},
    {"slug": "yellowknife", "name": "City of Yellowknife", "domain": "yellowknife.ca",
     "base_url": "https://www.yellowknife.ca", "contact_path": "/contact",
     "news_path": "/news", "rec_path": "/programs-and-registration",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "/licences-permits-and-applications",
     "portal_type": "none",
     "opendata_landing_url": "https://www.yellowknife.ca/"},
    {"slug": "whitehorse", "name": "City of Whitehorse", "domain": "whitehorse.ca",
     "base_url": "https://www.whitehorse.ca", "contact_path": "/contact-us/",
     "news_path": "/our-government/news/", "rec_path": "/living-in-whitehorse/recreation/",
     "rec_portal_url": "https://whitehorse.perfectmind.com/SocialSite/MemberRegistration/MemberSignIn",
     "rec_note": _PERFECTMIND_NOTE,
     "permit_path": "/business-in-whitehorse/zoning/development-permits/",
     "portal_type": "directory", "directory_url": "https://data.whitehorse.ca/",
     "opendata_landing_url": "https://data.whitehorse.ca/"},
    {"slug": "brampton", "name": "City of Brampton", "domain": "brampton.ca",
     "base_url": "https://www.brampton.ca", "contact_path": "/EN/Online-Services/Contact-The-City",
     "news_path": "/EN/City-Hall/News/Pages/Media-Releases.aspx",
     "rec_path": "/EN/residents/Recreation/Pages/Registered-Programs.aspx",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "/EN/residents/Building-Permits/",
     "portal_type": "arcgis_hub", "hub_url": "https://geohub-brampton.opendata.arcgis.com",
     "opendata_landing_url": "https://geohub-brampton.opendata.arcgis.com"},
    {"slug": "caledon", "name": "Town of Caledon", "domain": "caledon.ca",
     "base_url": "https://caledon.ca", "contact_path": "/contact-us",
     "news_path": "/news", "rec_path": "/en/living-here/registration-information",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "/en/government/applications-licences-and-permits",
     "portal_type": "none",
     "opendata_landing_url": "https://caledon.ca/"},
    {"slug": "milton", "name": "Town of Milton", "domain": "milton.ca",
     "base_url": "https://www.milton.ca", "contact_path": "/your-government/contact-us/",
     "news_path": "/news/", "rec_path": "/recreation",
     "rec_portal_url": "https://townofmilton.perfectmind.com/",
     "rec_note": _PERFECTMIND_NOTE,
     "permit_path": "/business-development/business-licences-and-permits/",
     "portal_type": "arcgis_hub", "hub_url": "https://discover-milton.hub.arcgis.com",
     "opendata_landing_url": "https://discover-milton.hub.arcgis.com"},
    {"slug": "regina", "name": "City of Regina", "domain": "regina.ca",
     "base_url": "https://www.regina.ca", "contact_path": "/about-regina/contact-us/",
     "news_path": "/news/", "rec_path": "/parks-recreation-culture/",
     "rec_portal_url": "https://ca.apm.activecommunities.com/regina/",
     "rec_note": _ACCOUNT_NOTE,
     "permit_path": "/bylaws-permits-licences/",
     "portal_type": "ckan", "ckan_api_base": "https://openregina.ca/api/3/action",
     "ckan_portal_base": "https://openregina.ca", "ckan_org": "city-of-regina",
     "opendata_landing_url": "https://openregina.ca"},
    {"slug": "vancouver", "name": "City of Vancouver", "domain": "vancouver.ca",
     "base_url": "https://vancouver.ca", "contact_path": "/your-government/contact-us",
     "news_path": "/news", "rec_path": "/parks-recreation-culture/recreation-programs.aspx",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "/home-property-development/building-permits/licences-and-permits.aspx",
     "portal_type": "ods", "ods_base": "https://opendata.vancouver.ca",
     "opendata_landing_url": "https://opendata.vancouver.ca"},
    {"slug": "victoria", "name": "City of Victoria", "domain": "victoria.ca",
     "base_url": "https://www.victoria.ca", "contact_path": "/contact-us",
     "news_path": "/city-government/news", "rec_path": "/parks-recreation",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "/building-business/permits-development-construction",
     "portal_type": "arcgis_hub", "hub_url": "https://opendata.victoria.ca",
     "opendata_landing_url": "https://opendata.victoria.ca"},
    {"slug": "kamloops", "name": "City of Kamloops", "domain": "kamloops.ca",
     "base_url": "https://www.kamloops.ca", "contact_path": "/city-hall/contact-us",
     "news_path": "/news", "rec_path": "/recreation-culture/register-program",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "bctransit", "bctransit_system": "Kamloops",
     "opendata_landing_url": "https://www.bctransit.com/open-data/"},
    {"slug": "halton-hills", "name": "Town of Halton Hills", "domain": "haltonhills.ca",
     "base_url": "https://www.haltonhills.ca", "contact_path": None,
     "news_path": "/news", "rec_path": "/play/recreation/programs",
     "rec_portal_url": "https://haltonhills.perfectmind.com/",
     "rec_note": _PERFECTMIND_NOTE,
     "permit_path": "absolute:https://mycityportal.haltonhills.ca/",
     "portal_type": "none",
     "opendata_landing_url": "https://www.haltonhills.ca/"},
    {"slug": "london", "name": "City of London", "domain": "london.ca",
     "base_url": "https://london.ca", "contact_path": "/contact-us",
     "news_path": "/newsroom", "rec_path": "/living-london/recreation/programs-courses-registration",
     "rec_portal_url": "https://cityoflondon.perfectmind.com/24415/Clients/BookMe4?widgetId=15f6af07-39c5-473e-b053-96653f77a406",
     "rec_note": _PERFECTMIND_NOTE,
     "permit_path": "/living-london/building-renovating/building-permits",
     "portal_type": "arcgis_hub", "hub_url": "https://opendata.london.ca",
     "opendata_landing_url": "https://opendata.london.ca"},
    {"slug": "sarnia", "name": "City of Sarnia", "domain": "sarnia.ca",
     "base_url": "https://www.sarnia.ca", "contact_path": "/comment/",
     "news_path": "/news", "rec_path": "/play/recreation-and-programming/",
     "rec_portal_url": "https://sarnia.perfectmind.com/",
     "rec_note": _PERFECTMIND_NOTE,
     "permit_path": "/living-here/permits-and-licencing/",
     "portal_type": "none",
     "opendata_landing_url": "https://www.sarnia.ca/"},
    {"slug": "barrie", "name": "City of Barrie", "domain": "barrie.ca",
     "base_url": "https://www.barrie.ca", "contact_path": "/government-news/contact-us",
     "news_path": "/news", "rec_path": "/community-recreation-environment/recreation-programs/registered-programs",
     "rec_portal_url": "https://anc.ca.apm.activecommunities.com/barrie/activity/search?onlineSiteId=0&days_of_week=0000000&activity_select_param=2&viewMode=list",
     "rec_note": _ACCOUNT_NOTE,
     "permit_path": "/planning-building-infrastructure/building-renovating/permits",
     "portal_type": "arcgis_hub", "hub_url": "https://opendata.barrie.ca",
     "opendata_landing_url": "https://opendata.barrie.ca"},
)

_PORTAL_LABELS = {
    "ckan": "CKAN",
    "socrata": "Socrata (SODA)",
    "arcgis_hub": "ArcGIS Hub",
    "ods": "Huwise ODS",
    "directory": "Download directory",
    "bctransit": "BC Transit open-data page",
    "none": "No verified open-data API",
}

# Extra fetched hosts beyond each city's own domain (+ www variant).
_EXTRA_HOSTS = frozenset({
    "open.toronto.ca",
    "ckan0.cf.opendata.inter.prod-toronto.ca",
    "donnees.montreal.ca",
    "data.calgary.ca",
    "data.edmonton.ca",
    "api.us.socrata.com",
    "opendata.vancouver.ca",
    "openregina.ca",
    "opendata-mississauga.hub.arcgis.com",
    "data.mississauga.ca",
    "geohub-brampton.opendata.arcgis.com",
    "discover-milton.hub.arcgis.com",
    "opendata.london.ca",
    "opendata.barrie.ca",
    "opendata.victoria.ca",
    "data.whitehorse.ca",
    "www.bctransit.com",
    "newsroom.calgary.ca",
})


def _resolve_path(base: str, path: str | None) -> str | None:
    if not path:
        return None
    if path.startswith("absolute:"):
        return path[len("absolute:"):]
    return base + path


def _city_dict(row: dict[str, Any]) -> dict[str, Any]:
    base = row["base_url"]
    contact = _resolve_path(base, row.get("contact_path"))
    portal_type = row["portal_type"]
    return {
        "slug": row["slug"],
        "name": row["name"],
        "domain": row["domain"],
        "base_url": base,
        "contact_url": contact or base + "/",
        "contact_configured": bool(contact),
        "news_url": _resolve_path(base, row.get("news_path")) or base + "/",
        "recreation_landing_url": _resolve_path(base, row.get("rec_path")) or base + "/",
        "recreation_portal_url": row.get("rec_portal_url"),
        "recreation_note": row.get("rec_note") or _GENERIC_REC_NOTE,
        "permit_search_url": _resolve_path(base, row.get("permit_path")),
        "portal_type": portal_type,
        "portal_label": _PORTAL_LABELS.get(portal_type, portal_type),
        "ckan_api_base": row.get("ckan_api_base"),
        "ckan_portal_base": row.get("ckan_portal_base"),
        "ckan_org": row.get("ckan_org"),
        "hub_url": row.get("hub_url"),
        "socrata_domain": row.get("socrata_domain"),
        "socrata_permits": row.get("socrata_permits"),
        "ods_base": row.get("ods_base"),
        "directory_url": row.get("directory_url"),
        "bctransit_system": row.get("bctransit_system"),
        "opendata_landing_url": row.get("opendata_landing_url") or base + "/",
    }


CITIES: list[dict[str, Any]] = [_city_dict(row) for row in _CITY_ROWS]
CITIES_BY_SLUG: dict[str, dict[str, Any]] = {c["slug"]: c for c in CITIES}
SUPPORTED_SLUGS: list[str] = [c["slug"] for c in CITIES]

ALLOWED_HOSTS = frozenset(
    {host for c in CITIES for host in (c["domain"], f"www.{c['domain']}")}
    | set(_EXTRA_HOSTS)
    | {
        urllib.parse.urlsplit(c[key]).hostname
        for c in CITIES
        for key in ("ckan_api_base", "ckan_portal_base", "hub_url", "ods_base",
                    "directory_url", "opendata_landing_url", "news_url")
        if c.get(key)
    }
    - {None}
)

DEFAULTS: dict[str, Any] = {
    "cache_ttl_seconds": DEFAULT_CACHE_TTL,
    "request_timeout_seconds": DEFAULT_TIMEOUT,
}

CAVEATS = [
    "Read-only reader: tools only fetch public pages/APIs on the 19 city hosts named in plugin.yaml plus the per-city open-data hosts (Toronto/Montreal/Regina CKAN, Calgary/Edmonton Socrata + api.us.socrata.com catalog, Vancouver Huwise ODS, Mississauga/Brampton/London/Barrie/Milton/Victoria ArcGIS Hubs, Whitehorse data directory, BC Transit open-data page, Calgary Newsroom) — allowed_hosts enforced before every request; recreation portals and permit searches are deep links only, never logged into, booked, or submitted.",
    "Contact address/phone/hours/email are parsed live from each city's contact page (homepage/footer as fallback) at fetch time; unknown fields are null, never guessed, and no personal data is hardcoded. Vancouver's city site returned a bot-wall (HTTP 403) in the verification environment, so its contact/news tools label that error while its open-data API still answers.",
    "News items are parsed from each city's public news listing (or its RSS/Atom feed when one is linked); listing order is kept as published (usually newest first) and dates are only reported when the listing itself shows them.",
    "Open-data portal types differ per city and are labelled per city (CKAN/Socrata/ArcGIS Hub/Huwise ODS/directory/BC Transit page/none). Quebec City, Yellowknife, Caledon, Halton Hills and Sarnia had no verifiable searchable open-data API on 2027-01-02 (Quebec City's donnees.ville.quebec.qc.ca timed out) and degrade to deep links with explicit empty dataset lists — never invented datasets.",
    "Socrata permits queries are bounded ($limit/$order, optional address $where contains) against the verified Calgary c2es-76ed and Edmonton 24uj-dj8v datasets; the optional socrata_app_token setting is sent only as an X-App-Token header and is never echoed, logged, or placed in a URL.",
    "Parsed results are cached in profile plugin state for cache_ttl_seconds (default 300 s, 0 disables); a failed refresh with an expired cache serves the last reading labelled stale=true with cache_error.",
]

Fetcher = Callable[[str, dict[str, str]], Any]


class CanadaError(RuntimeError):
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
        raise CanadaError(f"{source}: invalid URL.", reason="refused") from exc
    host = (parsed.hostname or "").lower().rstrip(".")
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or port is not None and port != 443
        or host not in ALLOWED_HOSTS
    ):
        raise CanadaError(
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
    "toronto": "toronto",
    "montreal": "montreal",
    "mtl": "montreal",
    "mississauga": "mississauga",
    "calgary": "calgary",
    "yyc": "calgary",
    "edmonton": "edmonton",
    "yeg": "edmonton",
    "quebec-city": "quebec-city",
    "quebec": "quebec-city",
    "ville-de-quebec": "quebec-city",
    "yellowknife": "yellowknife",
    "yk": "yellowknife",
    "whitehorse": "whitehorse",
    "brampton": "brampton",
    "caledon": "caledon",
    "milton": "milton",
    "regina": "regina",
    "yqr": "regina",
    "vancouver": "vancouver",
    "yvr": "vancouver",
    "victoria": "victoria",
    "kamloops": "kamloops",
    "halton-hills": "halton-hills",
    "haltonhills": "halton-hills",
    "georgetown": "halton-hills",
    "london": "london",
    "sarnia": "sarnia",
    "barrie": "barrie",
}
for _slug, _domain in ((c["slug"], c["domain"]) for c in CITIES):
    _ALIASES[_domain] = _slug
    _ALIASES[_domain.replace(".", "-")] = _slug  # normalised form, e.g. toronto-ca
    _ALIASES[_domain.removesuffix(".ca").removesuffix(".org")] = _slug


def _normalise_city_key(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = text.encode("ascii", "ignore").decode("ascii").lower()
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text


def resolve_city(value: Any) -> dict[str, Any]:
    """Resolve a forgiving city argument to its config dict.

    Accepts canonical slugs plus aliases such as 'St. Catharines'-style
    punctuation/case variants, 'Quebec', 'Georgetown' (Halton Hills) or
    'Toronto.ca'. Unknown cities raise a CanadaError
    (reason=unknown_city) listing the supported slugs.
    """
    key = _normalise_city_key(value)
    candidates = [key]
    for prefix in ("city-of-", "town-of-", "township-of-", "ville-de-"):
        if key.startswith(prefix):
            candidates.append(key[len(prefix):])
    for candidate in candidates:
        slug = _ALIASES.get(candidate)
        if slug:
            return CITIES_BY_SLUG[slug]
    exc = CanadaError(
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
    "go to home page", "skip to main content", "skip to content",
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
        if not any(hint in href.lower() for hint in _NEWS_HREF_HINTS) \
                and "newsroom.calgary.ca" not in href.lower():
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


_PORTAL_HOST_HINTS = (
    "activecommunities.com", "activenet", "perfectmind.com",
    "recdesk", "xplor", "bookme4",
)


def find_portal_link(html_text: str, base_url: str) -> str | None:
    """Find an external recreation registration portal link on a landing page.

    Matches account-based portal hosts (Active Communities/ActiveNet,
    PerfectMind/Xplor, RecDesk) in link hrefs. The returned URL is a deep
    link only — it is never fetched by this plugin.
    """
    root = _parse_dom(html_text)
    for node in _iter_nodes(root):
        if node.tag != "a":
            continue
        href = _clean((node.attrs.get("href") or "").replace("&amp;", "&"))
        if href and any(hint in href.lower() for hint in _PORTAL_HOST_HINTS):
            url = _valid_http_url(href, base=base_url)
            if url:
                return url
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

def _unified_dataset(
    *,
    title: str | None,
    name: str | None,
    url: str | None,
    organization: str | None = None,
    notes_excerpt: str | None = None,
    updated: str | None = None,
    resources: list[dict[str, Any]] | None = None,
    source: str = "",
) -> dict[str, Any]:
    """Uniform open-data normalizer shared by every portal type."""
    resources = resources or []
    formats: list[str] = []
    for res in resources:
        fmt = _clean(res.get("format"))
        if fmt and fmt.upper() not in formats:
            formats.append(fmt.upper())
    return {
        "title": _cap(_clean(title) or _clean(name) or "(untitled)", MAX_TITLE_LENGTH),
        "name": _clean(name),
        "organization": _clean(organization),
        "url": url,
        "updated": _clean(updated),
        "metadata_modified": _clean(updated),
        "notes_excerpt": notes_excerpt,
        "formats": formats,
        "resources": resources,
        "source": source,
    }


def parse_ckan_packages(
    payload: Any, *, dataset_base: str = ""
) -> tuple[int, list[dict[str, Any]]]:
    """Parse a CKAN package_search payload into unified dataset dicts."""
    if not isinstance(payload, dict) or not isinstance(payload.get("result"), dict):
        raise CanadaError(
            "Open data (CKAN): unexpected response (expected a CKAN package_search object).",
            reason="bad_upstream_response",
        )
    result = payload["result"]
    if payload.get("success") is False:
        raise CanadaError("Open data (CKAN): CKAN reported success=false.", reason="bad_upstream_response")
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
        # Toronto CKAN carries a top-level formats list; fold it into the
        # unified formats without inventing placeholder resources.
        extra_formats = [
            (fmt_text := _clean(fmt)) and fmt_text.upper()
            for fmt in (raw.get("formats") or [])
        ]
        item = _unified_dataset(
            title=raw.get("title") or raw.get("excerpt"),
            name=name,
            url=f"{dataset_base}/dataset/{urllib.parse.quote(name)}" if dataset_base else None,
            organization=_clean(org.get("title")) or _clean(org.get("name")),
            notes_excerpt=_strip_html(raw.get("notes") or raw.get("excerpt"), max_length=MAX_EXCERPT_LENGTH),
            updated=_clean(raw.get("metadata_modified")),
            resources=resources,
            source="ckan",
        )
        item["num_resources"] = (
            int(raw["num_resources"]) if isinstance(raw.get("num_resources"), int) else None
        )
        for fmt in extra_formats:
            if fmt and fmt not in item["formats"]:
                item["formats"].append(fmt)
        datasets.append(item)
    return total, datasets


def parse_hub_items(payload: Any, *, hub_base: str) -> list[dict[str, Any]]:
    """Parse an ArcGIS Hub OGC records FeatureCollection (unified datasets)."""
    if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
        raise CanadaError(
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
        item_type = _clean(props.get("type"))
        resources = (
            [{"name": _clean(props.get("name")), "format": item_type, "url": url}]
            if item_type and url else []
        )
        item = _unified_dataset(
            title=title,
            name=_clean(props.get("name")),
            url=url,
            organization=_clean(props.get("owner")),
            notes_excerpt=_strip_html(
                props.get("snippet") or props.get("description"),
                max_length=MAX_EXCERPT_LENGTH,
            ),
            updated=modified_iso,
            resources=resources,
            source="arcgis_hub",
        )
        item["type"] = item_type
        item["owner"] = _clean(props.get("owner"))
        item["snippet"] = item["notes_excerpt"]
        items.append(item)
    return items


def parse_socrata_catalog(payload: Any, *, domain: str) -> tuple[int, list[dict[str, Any]]]:
    """Parse a Socrata catalog API response into unified dataset dicts."""
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise CanadaError(
            "Open data (Socrata catalog): unexpected response (expected a catalog results list).",
            reason="bad_upstream_response",
        )
    total = payload.get("resultSetSize")
    total = int(total) if isinstance(total, int) and not isinstance(total, bool) else len(payload["results"])
    datasets: list[dict[str, Any]] = []
    for entry in payload["results"]:
        if not isinstance(entry, dict):
            continue
        res = entry.get("resource") if isinstance(entry.get("resource"), dict) else {}
        name = _clean(res.get("name"))
        dataset_id = _clean(res.get("id"))
        if not name and not dataset_id:
            continue
        meta = entry.get("metadata") if isinstance(entry.get("metadata"), dict) else {}
        org = _clean(res.get("attribution")) or _clean(meta.get("domain")) or domain
        url = _valid_http_url(entry.get("permalink")) or (
            f"https://{domain}/d/{dataset_id}" if dataset_id else None
        )
        resources: list[dict[str, Any]] = []
        if dataset_id and url:
            for fmt in ("CSV", "JSON", "XML"):
                resources.append({
                    "name": f"{fmt} export",
                    "format": fmt,
                    "url": f"https://{domain}/resource/{dataset_id}.{fmt.lower()}",
                })
        item = _unified_dataset(
            title=name,
            name=dataset_id,
            url=url,
            organization=org,
            notes_excerpt=_strip_html(res.get("description"), max_length=MAX_EXCERPT_LENGTH),
            updated=_clean(res.get("updatedAt")),
            resources=resources,
            source="socrata",
        )
        datasets.append(item)
    return total, datasets


def parse_socrata_records(
    payload: Any, *, spec: dict[str, Any], limit: int
) -> list[dict[str, Any]]:
    """Normalise bounded Socrata permit records (address/status/date/type)."""
    if not isinstance(payload, list):
        raise CanadaError(
            "Permits (Socrata SODA): unexpected response (expected a JSON array).",
            reason="bad_upstream_response",
        )
    out: list[dict[str, Any]] = []
    for row in payload[:limit]:
        if not isinstance(row, dict):
            continue
        def pick(key: str | None) -> str | None:
            return _cap(_clean(row.get(key)), 200) if key else None

        record = {
            "number": pick(spec.get("number_field")),
            "address": pick(spec.get("address_field")),
            "status": pick(spec.get("status_field")),
            "date": pick(spec.get("date_field")),
            "type": pick(spec.get("type_field")),
        }
        if any(record.values()):
            out.append(record)
    return out


def parse_ods_catalog(payload: Any, *, base: str) -> tuple[int, list[dict[str, Any]]]:
    """Parse a Huwise ODS explore v2.1 catalog response (Vancouver)."""
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise CanadaError(
            "Open data (Huwise ODS): unexpected response (expected an ODS catalog object).",
            reason="bad_upstream_response",
        )
    total = payload.get("total_count")
    total = int(total) if isinstance(total, int) and not isinstance(total, bool) else len(payload["results"])
    datasets: list[dict[str, Any]] = []
    for raw in payload["results"]:
        if not isinstance(raw, dict):
            continue
        dataset_id = _clean(raw.get("dataset_id"))
        if not dataset_id:
            continue
        metas = raw.get("metas") if isinstance(raw.get("metas"), dict) else {}
        default = metas.get("default") if isinstance(metas.get("default"), dict) else {}
        resources: list[dict[str, Any]] = []
        exports = raw.get("alternative_exports")
        if isinstance(exports, list):
            for exp in exports[:5]:
                if isinstance(exp, dict):
                    fmt = _clean(exp.get("name")) or _clean(exp.get("format"))
                    exp_url = _valid_http_url(exp.get("url")) or _valid_http_url(exp.get("href"))
                else:
                    fmt, exp_url = _clean(str(exp)), None
                if fmt:
                    resources.append({"name": fmt, "format": fmt.upper(), "url": exp_url})
        datasets.append(_unified_dataset(
            title=default.get("title") or dataset_id,
            name=dataset_id,
            url=f"{base}/explore/dataset/{urllib.parse.quote(dataset_id)}/",
            organization=_clean(default.get("domain")) or "City of Vancouver",
            notes_excerpt=_strip_html(default.get("description"), max_length=MAX_EXCERPT_LENGTH),
            updated=_clean(default.get("modified")),
            resources=resources,
            source="ods",
        ))
    return total, datasets


_DIRECTORY_EXTS = ("zip", "csv", "kml", "dwg", "shp", "json", "xml", "gz", "pdf", "xlsx")
_DIRECTORY_FORMAT_LABELS = {
    "zip": "SHP (zip)", "shp": "SHP", "csv": "CSV", "kml": "KML",
    "dwg": "DWG", "json": "JSON", "xml": "XML", "gz": "GZ",
    "pdf": "PDF", "xlsx": "XLSX",
}


def _query_matches(query: str, *texts: str | None) -> bool:
    if not query:
        return True
    haystack = " ".join(t or "" for t in texts).lower()
    return all(word in haystack for word in query.lower().split())


def parse_directory_html(
    html_text: str, base_url: str, *, query: str = ""
) -> list[dict[str, Any]]:
    """Parse a dated-download directory page (Whitehorse data.whitehorse.ca).

    Each downloadable file link becomes one unified dataset whose title is
    the filename stem; formats come from the file extension. No search API
    exists there, so the query filters filenames locally.
    """
    root = _parse_dom(html_text)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for node in _iter_nodes(root):
        if node.tag != "a":
            continue
        href = node.attrs.get("href") or ""
        url = _valid_http_url(href, base=base_url)
        if not url or url in seen:
            continue
        path = urllib.parse.urlsplit(url).path
        stem, dot, ext = path.rsplit(".", 1)[-1].lower(), ".", path.rsplit(".", 1)[-1]
        filename = path.rsplit("/", 1)[-1]
        ext_lower = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if ext_lower not in _DIRECTORY_EXTS:
            continue
        seen.add(url)
        title = urllib.parse.unquote(filename.rsplit(".", 1)[0]).replace("_", " ").replace("-", " ").strip()
        text_label = _clean(_node_text(node))
        if text_label and len(text_label) > len(title) and text_label.lower() not in _DIRECTORY_FORMAT_LABELS.values():
            pass  # filename title is more specific for these directory pages
        if not _query_matches(query, title, url):
            continue
        fmt = _DIRECTORY_FORMAT_LABELS.get(ext_lower, ext_lower.upper())
        items.append(_unified_dataset(
            title=title or filename,
            name=urllib.parse.unquote(filename),
            url=url,
            organization="City of Whitehorse",
            resources=[{"name": filename, "format": fmt, "url": url}],
            source="directory",
        ))
    return items


def parse_bctransit_html(
    html_text: str, base_url: str, *, system: str, query: str = ""
) -> list[dict[str, Any]]:
    """Extract one transit system's links from the BC Transit open-data page.

    The live page groups links two ways: per-system table rows whose first
    cell names the system (``<tr><td>Kamloops</td>…``), and heading sections.
    Links under either are returned; other systems' links are excluded.
    """
    root = _parse_dom(html_text)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(heading: str, node: _Node) -> None:
        url = _valid_http_url(node.attrs.get("href"), base=base_url)
        if not url or url in seen:
            return
        seen.add(url)
        label = _clean(_node_text(node)) or "Download"
        filename = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        fmt = label.upper() if len(label) <= 12 else _DIRECTORY_FORMAT_LABELS.get(ext, ext.upper() or None)
        title_text = f"{heading.strip()} — {label}"
        if not _query_matches(query, title_text, url):
            return
        items.append(_unified_dataset(
            title=title_text,
            name=urllib.parse.unquote(filename) or None,
            url=url,
            organization="BC Transit",
            resources=[{"name": label, "format": fmt, "url": url}],
            source="bctransit",
        ))

    # Primary: table rows whose first cell names the system.
    for node in _iter_nodes(root):
        if node.tag != "tr":
            continue
        cells = [c for c in node.children if isinstance(c, _Node) and c.tag in ("td", "th")]
        if not cells:
            continue
        row_name = _clean(_node_text(cells[0])) or ""
        if system.lower() not in row_name.lower():
            continue
        for descendant in _iter_nodes(node):
            if descendant.tag == "a":
                add(row_name, descendant)

    # Fallback: heading sections (document order).
    heading = ""
    for node in _iter_nodes(root):
        if node.tag in ("h1", "h2", "h3", "h4"):
            heading = _clean(_node_text(node)) or heading
            continue
        if node.tag != "a":
            continue
        if system.lower() not in heading.lower():
            continue
        add(heading, node)
    return items


# ── transport ─────────────────────────────────────────────────────────────────


class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        _check_fetch_url(newurl, source="City/open-data site")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class CanadaCitiesStore:
    """Cached, read-only access to the 19 Canada city sites + open data."""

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

    def _socrata_token(self) -> str | None:
        """Optional Socrata app token from settings (never echoed anywhere)."""
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return None
        try:
            value = settings.get("socrata_app_token", "")
        except Exception:  # noqa: BLE001 - settings service may refuse a key
            return None
        if isinstance(value, str) and value.strip():
            return value.strip()
        return None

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

    def _fetch_bytes(
        self, source: str, url: str, *, accept: str,
        extra_headers: dict[str, str] | None = None,
    ) -> bytes:
        _check_fetch_url(url, source=source)
        headers = {"User-Agent": USER_AGENT, "Accept": accept}
        if extra_headers:
            headers.update(extra_headers)
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, headers)
            except CanadaError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise CanadaError(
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
                        raise CanadaError(f"{source}: {exc}", reason=reason) from exc
                    raise CanadaError(
                        f"{source}: request failed ({type(exc).__name__}).", reason="network"
                    ) from exc
            else:
                status = int(getattr(response, "status", 0) or 0)
                body = bytes(getattr(response, "body", b"") or b"")
                if len(body) > MAX_BODY_BYTES:
                    raise CanadaError(f"{source}: response too large.", reason="too_large")
                if status == 429:
                    raise CanadaError(f"{source}: rate limited (HTTP 429).", reason="rate_limited")
                if status == 404:
                    raise CanadaError(f"{source}: HTTP 404 (not found).", reason="not_found")
                if not 200 <= status < 300:
                    detail = _http_error_detail(body)
                    message = f"{source}: HTTP {status}."
                    if detail:
                        message += f" {detail}"
                    raise CanadaError(message, reason="http")
                return self._body_or_raise(source, body)

        request = urllib.request.Request(url, headers=headers, method="GET")
        opener = urllib.request.build_opener(_GuardedRedirect())
        try:
            with opener.open(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise CanadaError(f"{source}: response too large.", reason="too_large")
                return self._body_or_raise(source, body)
        except CanadaError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(getattr(exc, "code", 0) or 0)
            if code == 429:
                raise CanadaError(f"{source}: rate limited (HTTP 429).", reason="rate_limited") from exc
            if code == 404:
                raise CanadaError(f"{source}: HTTP 404 (not found).", reason="not_found") from exc
            try:
                detail = _http_error_detail(exc.read(400))
            except Exception:  # noqa: BLE001 - best-effort detail
                detail = ""
            message = f"{source}: HTTP {code}."
            if detail:
                message += f" {detail}"
            raise CanadaError(message, reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
            raise CanadaError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc

    @staticmethod
    def _body_or_raise(source: str, body: bytes) -> bytes:
        if not body.strip():
            raise CanadaError(f"{source}: empty response.", reason="bad_upstream_response")
        return body

    def _fetch_text(self, source: str, url: str) -> str:
        return self._fetch_bytes(
            source, url, accept="text/html;q=0.9, application/rss+xml;q=0.8, */*;q=0.5"
        ).decode("utf-8", "replace")

    def _fetch_json(
        self, source: str, url: str, *, extra_headers: dict[str, str] | None = None
    ) -> Any:
        body = self._fetch_bytes(
            source, url, accept="application/json", extra_headers=extra_headers
        )
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise CanadaError(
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
        except CanadaError as exc:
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
            raise CanadaError(f"{label} must be an integer.", reason=f"invalid_{label}")
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise CanadaError(f"{label} must be an integer.", reason=f"invalid_{label}") from exc
        return max(1, min(number, maximum))

    @staticmethod
    def _validate_query(query: Any) -> str:
        if query is None:
            return ""
        text = str(query).strip()
        if len(text) > MAX_QUERY_LENGTH:
            raise CanadaError(
                f"query must be at most {MAX_QUERY_LENGTH} characters.", reason="invalid_query"
            )
        if any(ord(ch) < 32 for ch in text):
            raise CanadaError("query must not contain control characters.", reason="invalid_query")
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
        except CanadaError as exc:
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
            except CanadaError:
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
                except CanadaError:
                    pass
        return items[:NEWS_FETCH_LIMIT]

    def _recreation_landing_link(self, city: dict[str, Any]) -> str | None:
        text = self._fetch_text(
            f"{city['name']} recreation page", city["recreation_landing_url"]
        )
        return find_portal_link(text, city["recreation_landing_url"])

    def _portal_search_url(self, city: dict[str, Any], query: str) -> str:
        """Human-facing open-data search/landing URL for a city's portal."""
        ptype = city["portal_type"]
        if ptype == "ckan" and city.get("ckan_portal_base"):
            base = city["ckan_portal_base"]
            if query:
                return f"{base}/dataset?q={urllib.parse.quote_plus(query)}"
            return f"{base}/dataset"
        if ptype == "arcgis_hub" and city.get("hub_url"):
            base = city["hub_url"]
            return f"{base}/search?q={urllib.parse.quote_plus(query)}" if query else base
        if ptype == "socrata" and city.get("socrata_domain"):
            return f"https://{city['socrata_domain']}/data"
        if ptype == "ods" and city.get("ods_base"):
            return city["ods_base"]
        return city["opendata_landing_url"]

    def _ckan_search(
        self, city: dict[str, Any], query: str, rows: int
    ) -> tuple[int, list[dict[str, Any]]]:
        parts = []
        if city.get("ckan_org"):
            parts.append(f"organization:{city['ckan_org']}")
        if query:
            parts.append(query)
        params = {"q": " ".join(parts), "rows": str(rows)}
        url = f"{city['ckan_api_base']}/package_search?{urllib.parse.urlencode(params)}"
        return parse_ckan_packages(
            self._fetch_json(f"{city['name']} open data (CKAN)", url),
            dataset_base=city.get("ckan_portal_base") or "",
        )

    def _hub_search(
        self, city: dict[str, Any], query: str, rows: int
    ) -> list[dict[str, Any]]:
        hub = city["hub_url"]
        params: dict[str, str] = {"limit": str(rows)}
        if query:
            params["q"] = query
        url = f"{hub}/api/search/v1/collections/all/items?{urllib.parse.urlencode(params)}"
        return parse_hub_items(
            self._fetch_json(f"{city['name']} ArcGIS Hub", url), hub_base=hub
        )

    def _socrata_catalog(
        self, city: dict[str, Any], query: str, rows: int
    ) -> tuple[int, list[dict[str, Any]]]:
        params = {
            "domains": city["socrata_domain"],
            "limit": str(rows),
            "only": "datasets",
        }
        if query:
            params["q"] = query
        url = f"{SOCRATA_CATALOG_BASE}?{urllib.parse.urlencode(params)}"
        return parse_socrata_catalog(
            self._fetch_json(
                f"{city['name']} Socrata catalog", url,
                extra_headers=self._socrata_headers(),
            ),
            domain=city["socrata_domain"],
        )

    def _socrata_headers(self) -> dict[str, str] | None:
        token = self._socrata_token()
        return {"X-App-Token": token} if token else None

    def _ods_search(
        self, city: dict[str, Any], query: str, rows: int
    ) -> tuple[int, list[dict[str, Any]]]:
        params: dict[str, str] = {"limit": str(rows)}
        if query:
            params["where"] = f'search("{query}")'
        url = f"{city['ods_base']}/api/explore/v2.1/catalog/datasets?{urllib.parse.urlencode(params)}"
        return parse_ods_catalog(
            self._fetch_json(f"{city['name']} open data (Huwise ODS)", url),
            base=city["ods_base"],
        )

    def _directory_search(
        self, city: dict[str, Any], query: str, rows: int
    ) -> tuple[int, list[dict[str, Any]]]:
        data, _meta = self._load_cached(
            f"opendata-directory:{city['slug']}",
            lambda: parse_directory_html(
                self._fetch_text(f"{city['name']} open-data directory", city["directory_url"]),
                city["directory_url"],
            ),
        )
        filtered = [d for d in data if _query_matches(query, d.get("title"), d.get("url"))]
        return len(filtered), filtered[:rows]

    def _bctransit_search(
        self, city: dict[str, Any], query: str, rows: int
    ) -> tuple[int, list[dict[str, Any]]]:
        data, _meta = self._load_cached(
            f"opendata-bctransit:{city['slug']}",
            lambda: parse_bctransit_html(
                self._fetch_text("BC Transit open-data page", BCTRANSIT_OPEN_DATA_URL),
                BCTRANSIT_OPEN_DATA_URL,
                system=city.get("bctransit_system") or "",
            ),
        )
        filtered = [
            d for d in data
            if _query_matches(query, d.get("title"), d.get("url"))
        ]
        return len(filtered), filtered[:rows]

    def _portal_datasets(
        self, city: dict[str, Any], query: str, rows: int
    ) -> tuple[int, list[dict[str, Any]]]:
        """Dispatch to the city's configured portal; unified datasets out."""
        ptype = city["portal_type"]
        if ptype == "ckan":
            return self._ckan_search(city, query, rows)
        if ptype == "arcgis_hub":
            items = self._hub_search(city, query, rows)
            return len(items), items
        if ptype == "socrata":
            return self._socrata_catalog(city, query, rows)
        if ptype == "ods":
            return self._ods_search(city, query, rows)
        if ptype == "directory":
            return self._directory_search(city, query, rows)
        if ptype == "bctransit":
            return self._bctransit_search(city, query, rows)
        raise CanadaError(
            f"{city['name']}: no searchable open-data API is configured.",
            reason="bad_upstream_response",
        )

    def _facility_highlights_data(
        self, city: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Facility highlights from the city's ArcGIS Hub (when configured).

        A bounded ``q=facility`` Hub records search, filtered to items
        whose title names a facility/recreation venue. Cities without a
        Hub (or without matching items) return an empty list — facilities
        are never invented.
        """
        items = self._hub_search(city, "facility", MAX_FACILITY_LIMIT)
        hints = ("facilit", "arena", "recreation centre", "recreation center",
                 "community centre", "community center", "pool", "library",
                 "gymnasium", "leisure centre", "leisure center")
        out: list[dict[str, Any]] = []
        for item in items:
            title = (item.get("title") or "").lower()
            if not any(hint in title for hint in hints):
                continue
            out.append({
                "name": item["title"],
                "layer": "arcgis_hub",
                "type": item.get("type"),
                "subtype": None,
                "address": None,
                "url": item.get("url"),
                "amenities": [],
            })
        return out

    def _socrata_permits_data(
        self, city: dict[str, Any], query_text: str, rows: int
    ) -> dict[str, Any]:
        """Bounded SODA query over the city's verified permit dataset."""
        spec = city["socrata_permits"]
        params: dict[str, str] = {
            "$limit": str(rows),
            "$order": f"{spec['date_field']} DESC",
        }
        if query_text:
            cleaned = query_text.replace("'", "''").upper()
            params["$where"] = (
                f"upper({spec['address_field']}) like '%{cleaned}%'"
            )
        url = (
            f"https://{city['socrata_domain']}/resource/{spec['dataset']}.json"
            f"?{urllib.parse.urlencode(params)}"
        )
        body = self._fetch_bytes(
            f"{city['name']} permits (Socrata SODA)", url,
            accept="application/json", extra_headers=self._socrata_headers(),
        )
        try:
            payload = json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise CanadaError(
                f"{city['name']} permits (Socrata SODA): response was not valid JSON.",
                reason="bad_upstream_response",
            ) from exc
        records = parse_socrata_records(payload, spec=spec, limit=rows)
        return {"records": records, "api_url": url, "dataset": spec["dataset"]}

    # -- public operations --------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """Per-city reachability + portal-type matrix for all 19 cities.

        Unlike the data tools, canada_status reports failures per city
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
                "portal_type": city["portal_type"],
                "portal_label": city["portal_label"],
                "opendata_landing_url": city["opendata_landing_url"],
                "ckan_org": city["ckan_org"],
                "ckan_dataset_count": None,
                "socrata_domain": city["socrata_domain"],
                "socrata_dataset_count": None,
                "hub_url": city["hub_url"],
                "ods_base": city["ods_base"],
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
            except CanadaError as exc:
                row["error"] = str(exc)
                errors[slug] = str(exc)
            if city["portal_type"] == "ckan" and city.get("ckan_org"):
                try:
                    def _ckan_count(city=city) -> dict[str, Any]:
                        total, _items = self._ckan_search(city, "", 1)
                        return {"count": total}

                    count_data, _meta = self._load_cached(
                        f"ckan-count:{city['slug']}", _ckan_count
                    )
                    row["ckan_dataset_count"] = count_data.get("count")
                except CanadaError as exc:
                    row["ckan_error"] = str(exc)
            elif city["portal_type"] == "socrata":
                try:
                    def _socrata_count(city=city) -> dict[str, Any]:
                        total, _items = self._socrata_catalog(city, "", 1)
                        return {"count": total}

                    count_data, _meta = self._load_cached(
                        f"socrata-count:{city['slug']}", _socrata_count
                    )
                    row["socrata_dataset_count"] = count_data.get("count")
                except CanadaError as exc:
                    row["socrata_error"] = str(exc)
            rows.append(row)
        reachable = sum(1 for r in rows if r["reachable"])
        by_portal_type: dict[str, int] = {}
        for r in rows:
            by_portal_type[r["portal_type"]] = by_portal_type.get(r["portal_type"], 0) + 1
        return {
            "ok": reachable > 0,
            "plugin": "canada-cities-desk",
            "version": VERSION,
            "checked_at": iso_utc(now_ts),
            "fetched_at": iso_utc(now_ts),
            "source": "19 Canadian city sites + per-city open-data portals (CKAN/Socrata/ODS/ArcGIS Hub/directory)",
            "verified_at": VERIFIED_AT,
            "allowed_hosts": sorted(ALLOWED_HOSTS),
            "reachable": reachable > 0,
            "summary": {
                "total": len(rows),
                "reachable": reachable,
                "unreachable": len(rows) - reachable,
                "by_portal_type": by_portal_type,
                "with_searchable_api": sum(
                    1 for r in rows if r["portal_type"] not in ("none", "directory")
                ),
                "with_ckan": by_portal_type.get("ckan", 0),
                "with_socrata": by_portal_type.get("socrata", 0),
                "with_arcgis_hub": by_portal_type.get("arcgis_hub", 0),
                "with_ods": by_portal_type.get("ods", 0),
            },
            "cities": rows,
            "supported_cities": list(SUPPORTED_SLUGS),
            "errors": errors,
            "settings": {
                "cache_ttl_seconds": self._cache_ttl(),
                "request_timeout_seconds": self._timeout(),
                "socrata_app_token_configured": bool(self._socrata_token()),
            },
            "settings_errors": list(self._settings_errors),
            "note": (
                "canada_status fetches each city homepage (through the cache) and "
                "reports reachability plus each city's open-data portal type; "
                "CKAN/Socrata dataset counts come from a rows=1/limit=1 probe. "
                "A city that cannot be fetched is labelled with its error "
                "instead of raising."
            ),
            "caveats": list(CAVEATS),
        }

    canada_status = status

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
        except CanadaError as exc:
            errors["recreation_landing"] = str(exc)
            # Configured static deep link (when known) still stands.
        facilities: list[dict[str, Any]] = []
        facility_errors: dict[str, str] = {}
        facilities_fetched_at = None
        if cfg.get("hub_url"):
            try:
                fdata, fmeta = self._load_cached(
                    f"recreation-facilities:{cfg['slug']}",
                    lambda: self._facility_highlights_data(cfg),
                )
                facilities = list(fdata or [])[:cap]
                facilities_fetched_at = fmeta["fetched_at"]
            except CanadaError as exc:
                facility_errors["arcgis_hub"] = str(exc)
                errors["arcgis_hub"] = str(exc)
        note = (
            f"Registration portal deep link for {cfg['name']}: {portal_url or 'none found — see the landing page'} "
            f"(landing page: {cfg['recreation_landing_url']}). This plugin never "
            "attempts logged-in booking; register on the city/portal site."
        )
        if cfg.get("hub_url"):
            note += (
                " Facility highlights are a bounded live ArcGIS Hub records "
                "search (q=facility) filtered to facility-named items."
            )
        else:
            note += " No public ArcGIS Hub facility search is available for this city; facility highlights are empty rather than invented."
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

    def permits(self, city: Any, *, query: Any = "") -> dict[str, Any]:
        cfg = resolve_city(city)
        text = self._validate_query(query)
        errors: dict[str, str] = {}
        datasets: list[dict[str, Any]] = []
        permit_records: list[dict[str, Any]] = []
        permits_api_url: str | None = None
        permits_dataset: str | None = None
        ptype = cfg["portal_type"]

        def _keep_permits(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [
                d for d in items
                if "permit" in ((d.get("name") or "") + " " + (d.get("title") or "")).lower()
            ]

        if ptype == "ckan":
            search_text = ("permits " + text).strip()
            try:
                def _ckan_permits_loader() -> dict[str, Any]:
                    total, items = self._ckan_search(cfg, search_text, 20)
                    return {"count": total, "datasets": _keep_permits(items)}

                pdata, _meta = self._load_cached(
                    f"permits-ckan:{cfg['slug']}:{text.lower()}", _ckan_permits_loader
                )
                datasets = list(pdata.get("datasets") or [])
            except CanadaError as exc:
                errors["ckan"] = str(exc)
        elif ptype == "socrata":
            spec = cfg["socrata_permits"]
            permits_dataset = spec["dataset"]
            datasets = [_unified_dataset(
                title=spec["title"],
                name=spec["dataset"],
                url=f"https://{cfg['socrata_domain']}/d/{spec['dataset']}",
                organization=cfg["name"],
                notes_excerpt=(
                    f"Open permit dataset ({spec['dataset']}) on {cfg['socrata_domain']}; "
                    "bounded SODA records below, newest first."
                ),
                resources=[{
                    "name": "SODA JSON API",
                    "format": "JSON",
                    "url": f"https://{cfg['socrata_domain']}/resource/{spec['dataset']}.json",
                }],
                source="socrata",
            )]
            try:
                sdata, _meta = self._load_cached(
                    f"permits-socrata:{cfg['slug']}:{text.lower()}",
                    lambda: self._socrata_permits_data(cfg, text, DEFAULT_PERMIT_RECORDS),
                )
                permit_records = list(sdata.get("records") or [])
                permits_api_url = sdata.get("api_url")
            except CanadaError as exc:
                errors["socrata"] = str(exc)
        elif ptype in ("arcgis_hub", "ods"):
            hub_query = ("permits " + text).strip()
            search_text = hub_query
            try:
                def _portal_permits_loader() -> dict[str, Any]:
                    total, items = self._portal_datasets(cfg, search_text, 20)
                    return {"count": total, "datasets": _keep_permits(items)}

                pdata, _meta = self._load_cached(
                    f"permits-{ptype}:{cfg['slug']}:{text.lower()}",
                    _portal_permits_loader,
                )
                datasets = list(pdata.get("datasets") or [])
            except CanadaError as exc:
                errors[ptype] = str(exc)
        note = (
            "Permit search is a deep link to the city's permit/application pages"
            + (f" ({cfg['permit_search_url']})" if cfg["permit_search_url"] else "")
            + " — searching/applying happens on the city site, never through this plugin."
        )
        if ptype == "ckan":
            note += (
                f" Open permit datasets come from the city's CKAN portal "
                f"(organization:{cfg['ckan_org']})"
                + (f" matching {text!r}" if text else "")
                + "; CKAN search matches dataset metadata, not individual addresses."
            )
        elif ptype == "socrata":
            note += (
                f" Live permit records are a bounded SODA query "
                f"({cfg['socrata_permits']['dataset']}, newest first"
                + (f", address contains {text.upper()!r}" if text else "")
                + ") — the address $where filter applies only when a query is given."
            )
        elif ptype in ("arcgis_hub", "ods"):
            note += " Open permit datasets come from the city's open-data portal search (permit-named items)."
        else:
            note += " This city has no verified searchable open-data API for permit datasets as of 2027-01-02, so no open permit datasets are listed."
        if errors:
            note += " One open-data lookup failed and is labelled in errors; the deep link above still applies."
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": cfg["permit_search_url"] or cfg["base_url"],
            "city": cfg["slug"],
            "name": cfg["name"],
            "query": text,
            "permit_search_url": cfg["permit_search_url"],
            "deep_link_only": True,
            "portal_type": ptype,
            "portal_label": cfg["portal_label"],
            "ckan_org": cfg["ckan_org"],
            "socrata_dataset": permits_dataset,
            "permits_api_url": permits_api_url,
            "permit_records": permit_records,
            "permit_record_count": len(permit_records),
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
        landing = cfg["opendata_landing_url"]
        portal: dict[str, Any] = {
            "type": cfg["portal_type"],
            "label": cfg["portal_label"],
            "configured": cfg["portal_type"] != "none",
            "base_url": landing,
            "landing_url": landing,
            "search_url": self._portal_search_url(cfg, text),
        }
        sections: dict[str, Any] = {
            "ckan": {
                "configured": cfg["portal_type"] == "ckan",
                "organization": cfg["ckan_org"],
                "api_base": cfg["ckan_api_base"],
                "portal_base": cfg["ckan_portal_base"],
                "count": None,
                "search_url": portal["search_url"],
                "datasets": [],
            },
            "arcgis_hub": {
                "configured": cfg["portal_type"] == "arcgis_hub",
                "base_url": cfg["hub_url"],
                "count": 0 if cfg["portal_type"] != "arcgis_hub" else None,
                "items": [],
            },
            "socrata": {
                "configured": cfg["portal_type"] == "socrata",
                "domain": cfg["socrata_domain"],
                "count": None,
                "datasets": [],
            },
            "ods": {
                "configured": cfg["portal_type"] == "ods",
                "base_url": cfg["ods_base"],
                "count": None,
                "datasets": [],
            },
            "directory": {
                "configured": cfg["portal_type"] in ("directory", "bctransit"),
                "base_url": cfg["directory_url"] or BCTRANSIT_OPEN_DATA_URL,
                "count": 0 if cfg["portal_type"] not in ("directory", "bctransit") else None,
                "datasets": [],
            },
        }
        datasets: list[dict[str, Any]] = []
        total: int | None = None
        if cfg["portal_type"] != "none":
            ptype = cfg["portal_type"]
            try:
                def _portal_loader() -> dict[str, Any]:
                    ptotal, items = self._portal_datasets(cfg, text, cap)
                    return {"count": ptotal, "datasets": items}

                pdata, _meta = self._load_cached(
                    f"opendata-{ptype}:{cfg['slug']}:{text.lower()}:{cap}",
                    _portal_loader,
                )
                total = pdata.get("count")
                datasets = list(pdata.get("datasets") or [])
            except CanadaError as exc:
                errors[ptype] = str(exc)
                detail = str(exc)
                raise CanadaError(
                    f"Open data for {cfg['name']} unavailable — {detail}",
                    reason="network",
                ) from exc
            if ptype == "ckan":
                sections["ckan"]["count"] = total
                sections["ckan"]["datasets"] = datasets
            elif ptype == "arcgis_hub":
                sections["arcgis_hub"]["count"] = len(datasets)
                sections["arcgis_hub"]["items"] = datasets
            elif ptype == "socrata":
                sections["socrata"]["count"] = total
                sections["socrata"]["datasets"] = datasets
            elif ptype == "ods":
                sections["ods"]["count"] = total
                sections["ods"]["datasets"] = datasets
            else:
                sections["directory"]["count"] = total
                sections["directory"]["datasets"] = datasets
        notes: list[str] = []
        if cfg["portal_type"] == "ckan":
            notes.append(
                f"CKAN datasets from {cfg['ckan_portal_base']} "
                f"(organization:{cfg['ckan_org']}, total {total})."
            )
        elif cfg["portal_type"] == "socrata":
            notes.append(
                f"Socrata catalog datasets for {cfg['socrata_domain']} (total {total}); "
                "dataset pages and SODA resource URLs are returned as links."
            )
        elif cfg["portal_type"] == "arcgis_hub":
            notes.append(f"ArcGIS Hub items from {cfg['hub_url']} (OGC records search API).")
        elif cfg["portal_type"] == "ods":
            notes.append(f"Huwise ODS datasets from {cfg['ods_base']} (explore v2.1 catalog, total {total}).")
        elif cfg["portal_type"] == "directory":
            notes.append(
                "Whitehorse publishes dated file downloads (shapefiles/KML/DWG) on a "
                "directory page with no search API; datasets are parsed links filtered locally by query."
            )
        elif cfg["portal_type"] == "bctransit":
            notes.append(
                f"BC Transit open-data page systems for {cfg['bctransit_system']}, parsed live; "
                "GTFS/static-data links are returned, never fetched."
            )
        else:
            notes.append(
                "No searchable open-data API was verified for this city on 2027-01-02, "
                "so the dataset list is explicitly empty rather than invented; "
                f"see the landing deep link ({landing})."
            )
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": portal["search_url"],
            "city": cfg["slug"],
            "name": cfg["name"],
            "query": text,
            "limit": cap,
            "portal": portal,
            "portal_type": cfg["portal_type"],
            "ckan": sections["ckan"],
            "arcgis_hub": sections["arcgis_hub"],
            "socrata": sections["socrata"],
            "ods": sections["ods"],
            "directory": sections["directory"],
            "datasets": datasets,
            "dataset_count": len(datasets),
            "datasets_total": total,
            "ckan_total_count": sections["ckan"]["count"],
            "hub_count": len(sections["arcgis_hub"]["items"]),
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
            except CanadaError as exc:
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
            raise CanadaError(f"Cities digest unavailable — every city news source failed: {detail}", reason="network")
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "Canadian city news listings (19 cities)",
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

    canada_digest = digest
    cities_digest = digest


__all__ = [
    "ALLOWED_HOSTS",
    "CITIES",
    "CITIES_BY_SLUG",
    "DEFAULT_DIGEST_LIMIT",
    "DEFAULT_FACILITY_LIMIT",
    "DEFAULT_NEWS_LIMIT",
    "DEFAULT_OPENDATA_LIMIT",
    "MAX_DIGEST_LIMIT",
    "MAX_FACILITY_LIMIT",
    "MAX_NEWS_LIMIT",
    "MAX_OPENDATA_LIMIT",
    "MAX_QUERY_LENGTH",
    "SUPPORTED_SLUGS",
    "VERSION",
    "CanadaCitiesStore",
    "CanadaError",
    "parse_bctransit_html",
    "parse_ckan_packages",
    "parse_contact_html",
    "parse_directory_html",
    "parse_hub_items",
    "parse_news_feed",
    "parse_news_listing",
    "parse_ods_catalog",
    "parse_socrata_catalog",
    "parse_socrata_records",
    "resolve_city",
]
