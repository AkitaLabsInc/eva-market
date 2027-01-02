"""US Cities Desk store (us-cities-desk plugin).

Read-only reader for 30 US cities, live-verified on 2027-01-02.
Generalizes the us-cities-desk patterns (per-city config,
allowed-hosts enforcement, HttpService + urllib fallback, profile-state
cache, FakeServices-compatible injected fetcher) to heterogeneous
per-city open-data portals:

- Socrata catalog + SODA (uniform catalog path
  ``api.us.socrata.com/api/catalog/v1?domains=<domain>``): New York
  (data.cityofnewyork.us), Los Angeles (data.lacity.org), Chicago
  (data.cityofchicago.org, permits ydr8-5enu), Austin (catalog
  datahub.austintexas.gov / resource data.austintexas.gov, permits
  3syk-w9eu), San Francisco (data.sfgov.org, 311 Cases vw6y-z8j6),
  Seattle (catalog cos-data.seattle.gov / resource data.seattle.gov,
  permits 76t5-zqzr), Dallas (www.dallasopendata.com), Miami
  (data.miamigov.com). An optional app token setting is sent as a
  header and never echoed.
- CKAN: Boston (data.boston.gov), Houston (data.houstontx.gov),
  San Antonio (data.sanantonio.gov), Milwaukee (data.milwaukee.gov),
  San Jose (data.sanjoseca.gov).
- ArcGIS Hub OGC records search (/api/search/v1/collections/all/items):
  Philadelphia (phl.opendata.arcgis.com), Phoenix
  (phoenix.opendata.arcgis.com), Denver
  (opendata-geospatialdenver.hub.arcgis.com), DC (opendata.dc.gov),
  Minneapolis (opendata.minneapolismn.gov), Detroit
  (detroitmi.opendata.arcgis.com), Portland
  (gis-pdx.opendata.arcgis.com), Las Vegas
  (opendataportal-lasvegas.opendata.arcgis.com), Nashville
  (data.nashville.gov), Baltimore (data.baltimorecity.gov),
  Charlotte (data.charlottenc.gov), Columbus (opendata.columbus.gov),
  Indianapolis (data.indy.gov), Atlanta
  (dpcd-coaplangis.opendata.arcgis.com), San Diego
  (sandiego.opendata.arcgis.com).
- No verified searchable API (honest degradation to contact/news/deep
  links): Albuquerque (ABQ Data directory page on data.cabq.gov),
  Jacksonville (COJ GIS/ArcGIS REST services, no public catalog API
  verified on 2027-01-02).

311 lookups (``city_311``, read-only): San Francisco Open311
(mobile311.sfgov.org/open311/v2, keyless on probe) with the Socrata
311 Cases dataset (vw6y-z8j6) as fallback; Chicago Open311
(311api.cityofchicago.org/open311/v2, the one allowed http host —
its HTTPS certificate does not match the hostname) with the Socrata
311 dataset (v6vf-nfxy) as fallback; Boston Open311
(311.boston.gov/open311/v2) with a CKAN 311 dataset search as
fallback; New York via its Socrata 311 dataset (erm2-nwe9). The
optional ``open311_api_key`` setting is sent only as an ``api_key``
query parameter on https Open311 bases and never echoed; it is never
sent over the http Chicago endpoint. Cities without a verified 311
lookup return a labelled ``unavailable``/``key_required`` mode with
a deep link. ``city_311`` never submits requests and is not cached.

City sites: contact details are parsed live from each city's contact
page (homepage/footer as fallback) — no personal data is hardcoded.
News comes from each city's news listing (or RSS/Atom when served).
Recreation registration portals and permit searches are deep links
only — NEVER logged into. Transport mirrors the other first-party
desks: primary path is Eva's ``services.http.request`` (HttpService),
with an injected ``fetcher`` hook for offline tests and a guarded
stdlib ``urllib`` fallback. Every request is checked against
ALLOWED_HOSTS before it is sent (https only, except the single
read-only Chicago Open311 http host above). Parsed results are
cached in profile plugin state for ``cache_ttl_seconds`` (default
300; 0 disables); a failed refresh serves the last cached reading
labelled ``stale``.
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
USER_AGENT = "EvaUsCities/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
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
# Chicago Open311 is served over http only (its https certificate does not
# match the hostname); this single read-only host is the https exception.
_OPEN311_HTTP_HOST = "311api.cityofchicago.org"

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
#   socrata311: {dataset,id_field,address_field(s),date_field,status_field,type_field}
#   open311:    open311_base, open311_keyless, url311, ckan_311_query
#   none:       no searchable API verified; opendata_landing_url deep link only
# news_url/contact_url etc. may be absolute overrides (absolute: prefix in row).
_CITY_ROWS: tuple[dict[str, Any], ...] = (
    {"slug": "new-york", "name": "City of New York", "domain": "nyc.gov",
     "base_url": "https://www.nyc.gov", "contact_path": "/home/contact-us.page",
     "news_path": "/office-of-the-mayor/news.page", "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "absolute:https://data.cityofnewyork.us/browse?q=building+permits",
     "portal_type": "socrata", "socrata_domain": "data.cityofnewyork.us",
     "socrata_311": {"dataset": "erm2-nwe9", "title": "311 Service Requests from 2020 to Present",
                     "id_field": "unique_key", "address_field": "intersection_street_1",
                     "address_fields": ["intersection_street_1", "intersection_street_2", "city", "incident_zip"],
                     "date_field": "created_date", "status_field": "status",
                     "type_field": "complaint_type"},
     "url311": "https://portal.311.nyc.gov/",
     "opendata_landing_url": "https://data.cityofnewyork.us"},
    {"slug": "los-angeles", "name": "City of Los Angeles", "domain": "lacity.gov",
     "base_url": "https://lacity.gov", "contact_path": "/contact",
     "news_path": "/news", "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "absolute:https://www.lacity.gov/departments/department-building-and-safety",
     "portal_type": "socrata", "socrata_domain": "data.lacity.org",
     "opendata_landing_url": "https://data.lacity.org"},
    {"slug": "chicago", "name": "City of Chicago", "domain": "chicago.gov",
     "base_url": "https://www.chicago.gov", "contact_path": None,
     "news_path": None, "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "/city/en/depts/bldgs.html",
     "portal_type": "socrata", "socrata_domain": "data.cityofchicago.org",
     "socrata_permits": {"dataset": "ydr8-5enu", "title": "Building Permits",
                         "address_field": "street_name",
                         "address_fields": ["street_number", "street_direction", "street_name"],
                         "date_field": "issue_date",
                         "number_field": "permit_", "status_field": "permit_status",
                         "type_field": "permit_type"},
     "socrata_311": {"dataset": "v6vf-nfxy", "title": "311 Service Requests",
                     "id_field": "sr_number", "address_field": "street_address",
                     "date_field": "created_date", "status_field": "status",
                     "type_field": "sr_type"},
     "open311_base": "http://311api.cityofchicago.org/open311/v2",
     "open311_keyless": False,
     "url311": "https://www.chicago.gov/city/en/apps/cityservicerequest.html",
     "opendata_landing_url": "https://data.cityofchicago.org"},
    {"slug": "houston", "name": "City of Houston", "domain": "houstontx.gov",
     "base_url": "https://www.houstontx.gov", "contact_path": None,
     "news_path": None, "rec_path": "/parks",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "absolute:https://www.houstonpermittingcenter.org/",
     "portal_type": "ckan", "ckan_api_base": "https://data.houstontx.gov/api/3/action",
     "ckan_portal_base": "https://data.houstontx.gov", "ckan_org": None,
     "url311": "https://www.houstontx.gov/311/",
     "opendata_landing_url": "https://data.houstontx.gov"},
    {"slug": "phoenix", "name": "City of Phoenix", "domain": "phoenix.gov",
     "base_url": "https://www.phoenix.gov", "contact_path": None,
     "news_path": "/newsroom", "rec_path": "/parks/recreation-programs",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "/pdd/permit-applications",
     "portal_type": "arcgis_hub", "hub_url": "https://phoenix.opendata.arcgis.com",
     "opendata_landing_url": "https://data.phoenix.gov"},
    {"slug": "philadelphia", "name": "City of Philadelphia", "domain": "phila.gov",
     "base_url": "https://www.phila.gov", "contact_path": None,
     "news_path": "/news", "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "arcgis_hub", "hub_url": "https://phl.opendata.arcgis.com",
     "opendata_landing_url": "https://phl.opendata.arcgis.com"},
    {"slug": "san-antonio", "name": "City of San Antonio", "domain": "sa.gov",
     "base_url": "https://www.sa.gov", "contact_path": None,
     "news_path": None, "rec_path": "/Directory/Departments/Parks",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "/Directory/Departments/Development-Services",
     "portal_type": "ckan", "ckan_api_base": "https://data.sanantonio.gov/api/3/action",
     "ckan_portal_base": "https://data.sanantonio.gov", "ckan_org": None,
     "url311": "https://www.sanantonio.gov/311/",
     "opendata_landing_url": "https://data.sanantonio.gov"},
    {"slug": "san-diego", "name": "City of San Diego", "domain": "sandiego.gov",
     "base_url": "https://www.sandiego.gov", "contact_path": "/city-hall",
     "news_path": None, "rec_path": "/park-and-recreation",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "/development-services",
     "portal_type": "arcgis_hub", "hub_url": "https://sandiego.opendata.arcgis.com",
     "opendata_landing_url": "https://data.sandiego.gov"},
    {"slug": "dallas", "name": "City of Dallas", "domain": "dallascityhall.com",
     "base_url": "https://www.dallascityhall.com", "contact_path": None,
     "news_path": None, "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "socrata", "socrata_domain": "www.dallasopendata.com",
     "opendata_landing_url": "https://www.dallasopendata.com"},
    {"slug": "austin", "name": "City of Austin", "domain": "austintexas.gov",
     "base_url": "https://www.austintexas.gov", "contact_path": "/contact",
     "news_path": "/news", "rec_path": "/parks-and-recreation",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "socrata", "socrata_domain": "data.austintexas.gov",
     "socrata_catalog_domain": "datahub.austintexas.gov",
     "socrata_permits": {"dataset": "3syk-w9eu", "title": "Issued Construction Permits",
                         "address_field": "permit_location", "date_field": "issue_date",
                         "number_field": "permit_number", "status_field": "status_current",
                         "type_field": "permit_type_desc"},
     "url311": "https://www.austintexas.gov/311",
     "opendata_landing_url": "https://data.austintexas.gov"},
    {"slug": "san-francisco", "name": "City and County of San Francisco", "domain": "sf.gov",
     "base_url": "https://www.sf.gov", "contact_path": "/contact",
     "news_path": "/news", "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "absolute:https://sfdbi.org/permits",
     "portal_type": "socrata", "socrata_domain": "data.sfgov.org",
     "socrata_311": {"dataset": "vw6y-z8j6", "title": "311 Cases",
                     "id_field": "service_request_id", "address_field": "address",
                     "date_field": "requested_datetime", "status_field": "status_description",
                     "type_field": "service_name"},
     "open311_base": "https://mobile311.sfgov.org/open311/v2",
     "open311_keyless": True,
     "url311": "https://sf311.org/",
     "opendata_landing_url": "https://data.sfgov.org"},
    {"slug": "seattle", "name": "City of Seattle", "domain": "seattle.gov",
     "base_url": "https://www.seattle.gov", "contact_path": None,
     "news_path": None, "rec_path": "/parks-and-recreation",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "/construction-and-inspections",
     "portal_type": "socrata", "socrata_domain": "data.seattle.gov",
     "socrata_catalog_domain": "cos-data.seattle.gov",
     "socrata_permits": {"dataset": "76t5-zqzr", "title": "Building Permits",
                         "address_field": "originaladdress1", "date_field": None,
                         "number_field": "permitnum", "status_field": "statuscurrent",
                         "type_field": "permittypemapped"},
     "url311": "https://www.seattle.gov/customer-service-bureau",
     "opendata_landing_url": "https://data.seattle.gov"},
    {"slug": "denver", "name": "City and County of Denver", "domain": "denvergov.org",
     "base_url": "https://www.denvergov.org", "contact_path": None,
     "news_path": None, "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "arcgis_hub", "hub_url": "https://opendata-geospatialdenver.hub.arcgis.com",
     "opendata_landing_url": "https://opendata-geospatialdenver.hub.arcgis.com"},
    {"slug": "washington-dc", "name": "District of Columbia", "domain": "dc.gov",
     "base_url": "https://dc.gov", "contact_path": None,
     "news_path": None, "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "absolute:https://dcra.dc.gov/page/building-permits",
     "portal_type": "arcgis_hub", "hub_url": "https://opendata.dc.gov",
     "url311": "https://311.dc.gov/",
     "opendata_landing_url": "https://opendata.dc.gov"},
    {"slug": "boston", "name": "City of Boston", "domain": "boston.gov",
     "base_url": "https://www.boston.gov", "contact_path": None,
     "news_path": "/news", "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "/departments/inspectional-services",
     "portal_type": "ckan", "ckan_api_base": "https://data.boston.gov/api/3/action",
     "ckan_portal_base": "https://data.boston.gov", "ckan_org": None,
     "ckan_311_query": "311 Service Requests",
     "open311_base": "https://311.boston.gov/open311/v2",
     "open311_keyless": False,
     "url311": "https://www.boston.gov/departments/311",
     "opendata_landing_url": "https://data.boston.gov"},
    {"slug": "atlanta", "name": "City of Atlanta", "domain": "atlantaga.gov",
     "base_url": "https://www.atlantaga.gov", "contact_path": None,
     "news_path": None, "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "arcgis_hub", "hub_url": "https://dpcd-coaplangis.opendata.arcgis.com",
     "opendata_landing_url": "https://dpcd-coaplangis.opendata.arcgis.com"},
    {"slug": "miami", "name": "City of Miami", "domain": "miami.gov",
     "base_url": "https://www.miami.gov", "contact_path": None,
     "news_path": None, "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "socrata", "socrata_domain": "data.miamigov.com",
     "opendata_landing_url": "https://data.miamigov.com"},
    {"slug": "minneapolis", "name": "City of Minneapolis", "domain": "minneapolismn.gov",
     "base_url": "https://www.minneapolismn.gov", "contact_path": None,
     "news_path": "/news", "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "arcgis_hub", "hub_url": "https://opendata.minneapolismn.gov",
     "opendata_landing_url": "https://opendata.minneapolismn.gov"},
    {"slug": "detroit", "name": "City of Detroit", "domain": "detroitmi.gov",
     "base_url": "https://detroitmi.gov", "contact_path": "/contact",
     "news_path": "/news", "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "arcgis_hub", "hub_url": "https://detroitmi.opendata.arcgis.com",
     "opendata_landing_url": "https://data.detroitmi.gov"},
    {"slug": "portland", "name": "City of Portland", "domain": "portland.gov",
     "base_url": "https://www.portland.gov", "contact_path": None,
     "news_path": "/news", "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "/permits",
     "portal_type": "arcgis_hub", "hub_url": "https://gis-pdx.opendata.arcgis.com",
     "opendata_landing_url": "https://gis-pdx.opendata.arcgis.com"},
    {"slug": "las-vegas", "name": "City of Las Vegas", "domain": "lasvegasnevada.gov",
     "base_url": "https://www.lasvegasnevada.gov", "contact_path": "/contact",
     "news_path": "/news", "rec_path": "/Government/Parks-Facilities",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "/Government/Building-Safety/Construction-Permits",
     "portal_type": "arcgis_hub", "hub_url": "https://opendataportal-lasvegas.opendata.arcgis.com",
     "opendata_landing_url": "https://opendataportal-lasvegas.opendata.arcgis.com"},
    {"slug": "nashville", "name": "Metropolitan Government of Nashville and Davidson County", "domain": "nashville.gov",
     "base_url": "https://www.nashville.gov", "contact_path": None,
     "news_path": None, "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "arcgis_hub", "hub_url": "https://data.nashville.gov",
     "opendata_landing_url": "https://data.nashville.gov"},
    {"slug": "baltimore", "name": "City of Baltimore", "domain": "baltimorecity.gov",
     "base_url": "https://www.baltimorecity.gov", "contact_path": "/contact",
     "news_path": "/news", "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "arcgis_hub", "hub_url": "https://data.baltimorecity.gov",
     "opendata_landing_url": "https://data.baltimorecity.gov"},
    {"slug": "milwaukee", "name": "City of Milwaukee", "domain": "city.milwaukee.gov",
     "base_url": "https://city.milwaukee.gov", "contact_path": None,
     "news_path": None, "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "ckan", "ckan_api_base": "https://data.milwaukee.gov/api/3/action",
     "ckan_portal_base": "https://data.milwaukee.gov", "ckan_org": None,
     "opendata_landing_url": "https://data.milwaukee.gov"},
    {"slug": "albuquerque", "name": "City of Albuquerque", "domain": "cabq.gov",
     "base_url": "https://www.cabq.gov", "contact_path": "/contact",
     "news_path": "/news", "rec_path": "/parksandrecreation",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "none",
     "opendata_landing_url": "https://www.cabq.gov/abq-data/"},
    {"slug": "charlotte", "name": "City of Charlotte", "domain": "charlottenc.gov",
     "base_url": "https://www.charlottenc.gov", "contact_path": None,
     "news_path": None, "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "arcgis_hub", "hub_url": "https://data.charlottenc.gov",
     "opendata_landing_url": "https://data.charlottenc.gov"},
    {"slug": "columbus", "name": "City of Columbus", "domain": "columbus.gov",
     "base_url": "https://www.columbus.gov", "contact_path": None,
     "news_path": None, "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "arcgis_hub", "hub_url": "https://opendata.columbus.gov",
     "opendata_landing_url": "https://opendata.columbus.gov"},
    {"slug": "indianapolis", "name": "City of Indianapolis", "domain": "indy.gov",
     "base_url": "https://www.indy.gov", "contact_path": "/activity/contact-indy",
     "news_path": None, "rec_path": "/activity/parks-and-rec",
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": "/activity/permits",
     "portal_type": "arcgis_hub", "hub_url": "https://data.indy.gov",
     "opendata_landing_url": "https://data.indy.gov"},
    {"slug": "san-jose", "name": "City of San Jose", "domain": "sanjoseca.gov",
     "base_url": "https://www.sanjoseca.gov", "contact_path": None,
     "news_path": None, "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "ckan", "ckan_api_base": "https://data.sanjoseca.gov/api/3/action",
     "ckan_portal_base": "https://data.sanjoseca.gov", "ckan_org": None,
     "opendata_landing_url": "https://data.sanjoseca.gov"},
    {"slug": "jacksonville", "name": "City of Jacksonville", "domain": "coj.net",
     "base_url": "https://www.coj.net", "contact_path": None,
     "news_path": None, "rec_path": None,
     "rec_portal_url": None, "rec_note": _GENERIC_REC_NOTE,
     "permit_path": None,
     "portal_type": "none",
     "opendata_landing_url": "https://www.coj.net/"},
)
_PORTAL_LABELS = {
    "ckan": "CKAN",
    "socrata": "Socrata (SODA)",
    "arcgis_hub": "ArcGIS Hub",
    "none": "No verified open-data API",
}

# Extra fetched hosts beyond each city's own domain (+ www variant).
_EXTRA_HOSTS = frozenset({
    "api.us.socrata.com",
    "data.cityofnewyork.us", "data.lacity.org", "data.cityofchicago.org",
    "datahub.austintexas.gov", "data.austintexas.gov", "data.sfgov.org",
    "cos-data.seattle.gov", "data.seattle.gov",
    "www.dallasopendata.com", "dallasopendata.com", "data.miamigov.com",
    "data.boston.gov", "data.houstontx.gov", "data.sanantonio.gov",
    "data.milwaukee.gov", "data.sanjoseca.gov",
    "phl.opendata.arcgis.com", "phoenix.opendata.arcgis.com",
    "opendata-geospatialdenver.hub.arcgis.com", "opendata.dc.gov",
    "opendata.minneapolismn.gov", "detroitmi.opendata.arcgis.com",
    "data.detroitmi.gov", "gis-pdx.opendata.arcgis.com",
    "opendataportal-lasvegas.opendata.arcgis.com", "data.nashville.gov",
    "data.baltimorecity.gov", "data.charlottenc.gov",
    "opendata.columbus.gov", "data.indy.gov",
    "dpcd-coaplangis.opendata.arcgis.com", "sandiego.opendata.arcgis.com",
    "data.phoenix.gov", "data.sandiego.gov",
    "mobile311.sfgov.org", "311api.cityofchicago.org", "311.boston.gov",
    "www.sanantonio.gov", "sanantonio.gov", "www.miami.gov", "miamigov.com",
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
        "socrata_catalog_domain": row.get("socrata_catalog_domain") or row.get("socrata_domain"),
        "socrata_permits": row.get("socrata_permits"),
        "socrata_311": row.get("socrata_311"),
        "open311_base": row.get("open311_base"),
        "open311_keyless": bool(row.get("open311_keyless")),
        "ckan_311_query": row.get("ckan_311_query"),
        "url311": row.get("url311"),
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
        for key in ("ckan_api_base", "ckan_portal_base", "hub_url", "open311_base",
                    "opendata_landing_url", "news_url", "contact_url",
                    "recreation_landing_url")
        if c.get(key)
    }
    | {
        host
        for c in CITIES
        for host in (c.get("socrata_domain"), c.get("socrata_catalog_domain"))
        if host
    }
    - {None}
)

DEFAULTS: dict[str, Any] = {
    "cache_ttl_seconds": DEFAULT_CACHE_TTL,
    "request_timeout_seconds": DEFAULT_TIMEOUT,
}

CAVEATS = [
    "Read-only reader: tools only fetch public pages/APIs on the 30 city hosts named in plugin.yaml plus the per-city open-data hosts (Socrata catalog api.us.socrata.com + resource hosts, Boston/Houston/San Antonio/Milwaukee/San Jose CKAN, ArcGIS Hubs, and the SF/Chicago/Boston Open311 hosts) — allowed_hosts enforced before every request (https only, except the single read-only Chicago Open311 http host whose https certificate does not match its hostname); recreation portals and permit searches are deep links only, never logged into, booked, or submitted. city_311 is a read-only lookup by service_request_id or bounded address/service text and never submits a request; it is not cached.",
    "Contact address/phone/hours/email are parsed live from each city's contact page (homepage/footer as fallback) at fetch time; unknown fields are null, never guessed, and no personal data is hardcoded. Several city sites (Phoenix, San Antonio, Denver, DC, Atlanta, Miami, Charlotte, Columbus, San Jose, SF.gov) returned bot-wall/challenge responses (HTTP 403/202) in the verification environment, so their contact/news tools label that error while their open-data APIs still answer.",
    "News items are parsed from each city's public news listing (or its RSS/Atom feed when one is linked); listing order is kept as published (usually newest first) and dates are only reported when the listing itself shows them.",
    "Open-data portal types differ per city and are labelled per city (Socrata catalog / CKAN / ArcGIS Hub / none). Albuquerque and Jacksonville had no verifiable searchable open-data API on 2027-01-02 (Albuquerque publishes an ABQ Data directory page; Jacksonville exposes ArcGIS REST services via maps.coj.net with no public catalog search verified) and degrade to deep links with explicit empty dataset lists — never invented datasets. San Diego open data is searched via its ArcGIS Hub org (sandiego.opendata.arcgis.com) because data.sandiego.gov is a custom catalog frontend; Atlanta is searched via its City Planning hub (dpcd-coaplangis.opendata.arcgis.com).",
    "Socrata permits queries are bounded ($limit/$order, optional address $where contains) against the verified Chicago ydr8-5enu, Austin 3syk-w9eu and Seattle 76t5-zqzr datasets; other Socrata cities search the catalog for permit datasets. The optional socrata_app_token setting is sent only as an X-App-Token header and is never echoed, logged, or placed in a URL.",
    "311 modes are labelled per city (open311 / socrata_dataset / ckan_dataset_search / key_required / unavailable): San Francisco Open311 answered keyless on probe, Chicago and Boston Open311 answered a recent-window read on probe but are documented key-on-request, so the optional open311_api_key setting is sent (https bases only, as an api_key query parameter) when configured and never echoed; on Open311 failure the configured Socrata/CKAN 311 fallback is used, else a labelled key_required/unavailable result with a deep link.",
    "Parsed results are cached in profile plugin state for cache_ttl_seconds (default 300 s, 0 disables); a failed refresh with an expired cache serves the last reading labelled stale=true with cache_error. 311 lookups bypass the cache so a by-id status read is fresh.",
]

Fetcher = Callable[[str, dict[str, str]], Any]


class UsCitiesError(RuntimeError):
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
    """Refuse anything but HTTPS URLs on the allowed city/open-data hosts (http only for the read-only Chicago Open311 host)."""
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise UsCitiesError(f"{source}: invalid URL.", reason="refused") from exc
    host = (parsed.hostname or "").lower().rstrip(".")
    scheme_ok = parsed.scheme == "https" or (
        parsed.scheme == "http" and host == _OPEN311_HTTP_HOST
    )
    if (
        not scheme_ok
        or parsed.username
        or parsed.password
        or port is not None and port != 443
        or host not in ALLOWED_HOSTS
    ):
        raise UsCitiesError(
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
    "new-york": "new-york", "nyc": "new-york", "new-york-city": "new-york",
    "los-angeles": "los-angeles", "la": "los-angeles", "losangeles": "los-angeles",
    "chicago": "chicago", "chi": "chicago",
    "houston": "houston", "htown": "houston",
    "phoenix": "phoenix", "phx": "phoenix",
    "philadelphia": "philadelphia", "philly": "philadelphia",
    "san-antonio": "san-antonio", "satx": "san-antonio",
    "san-diego": "san-diego",
    "dallas": "dallas",
    "austin": "austin",
    "san-francisco": "san-francisco", "sf": "san-francisco",
    "seattle": "seattle", "sea": "seattle",
    "denver": "denver", "den": "denver",
    "washington-dc": "washington-dc", "dc": "washington-dc",
    "district-of-columbia": "washington-dc",
    "boston": "boston", "bos": "boston",
    "atlanta": "atlanta", "atl": "atlanta",
    "miami": "miami", "mia": "miami",
    "minneapolis": "minneapolis", "msp": "minneapolis",
    "detroit": "detroit", "dtw": "detroit",
    "portland": "portland", "pdx": "portland",
    "las-vegas": "las-vegas", "vegas": "las-vegas", "lv": "las-vegas",
    "nashville": "nashville",
    "baltimore": "baltimore",
    "milwaukee": "milwaukee", "mke": "milwaukee",
    "albuquerque": "albuquerque", "abq": "albuquerque",
    "charlotte": "charlotte", "clt": "charlotte",
    "columbus": "columbus",
    "indianapolis": "indianapolis", "indy": "indianapolis",
    "san-jose": "san-jose",
    "jacksonville": "jacksonville", "jax": "jacksonville",
}
for _slug, _domain in ((c["slug"], c["domain"]) for c in CITIES):
    _ALIASES[_domain] = _slug
    _ALIASES[_domain.replace(".", "-")] = _slug  # normalised form, e.g. toronto-ca
    _ALIASES[_domain.removesuffix(".gov").removesuffix(".com").removesuffix(".org")] = _slug


def _normalise_city_key(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = text.encode("ascii", "ignore").decode("ascii").lower()
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text


def resolve_city(value: Any) -> dict[str, Any]:
    """Resolve a forgiving city argument to its config dict.

    Accepts canonical slugs plus aliases such as 'New York City',
    'NYC', 'Philly', 'DC' or 'Chicago.gov'. Unknown cities raise a UsCitiesError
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
    exc = UsCitiesError(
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
    "/press-release", "/news-release", "/release/", "/media/",
    "/the-latest/", "/mayors-office/news", "/office-of-the-mayor/news",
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
                and not any(h in href.lower() for h in ("newsroom.", "mayor", "press")):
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
        if clean_title.lower().startswith("rss feed"):
            continue  # feed autodiscovery/icon link on the listing, not a news item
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
    "recdesk", "xplor", "bookme4", "rectrac", "webtrac", "civicrec",
    "apm.activecommunities", "regtrac", "onlineactve",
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
_POSTAL_RE = r"(?:[A-Z]\d[A-Z]\s?\d[A-Z]\d|\b\d{5}(?:-\d{4})?\b)"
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


def _query_matches(query: str, *texts: str | None) -> bool:
    if not query:
        return True
    haystack = " ".join(t or "" for t in texts).lower()
    return all(word in haystack for word in query.lower().split())


def parse_ckan_packages(
    payload: Any, *, dataset_base: str = ""
) -> tuple[int, list[dict[str, Any]]]:
    """Parse a CKAN package_search payload into unified dataset dicts."""
    if not isinstance(payload, dict) or not isinstance(payload.get("result"), dict):
        raise UsCitiesError(
            "Open data (CKAN): unexpected response (expected a CKAN package_search object).",
            reason="bad_upstream_response",
        )
    result = payload["result"]
    if payload.get("success") is False:
        raise UsCitiesError("Open data (CKAN): CKAN reported success=false.", reason="bad_upstream_response")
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
        # Some CKAN portals carry a top-level formats list; fold it into the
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
        raise UsCitiesError(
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
        raise UsCitiesError(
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
        raise UsCitiesError(
            "Permits (Socrata SODA): unexpected response (expected a JSON array).",
            reason="bad_upstream_response",
        )
    out: list[dict[str, Any]] = []
    for row in payload[:limit]:
        if not isinstance(row, dict):
            continue
        def pick(key: str | None) -> str | None:
            return _cap(_clean(row.get(key)), 200) if key else None

        if spec.get("address_fields"):
            joined = " ".join(
                str(row.get(f) or "").strip() for f in spec["address_fields"]
            ).strip(" ,")
            address = _cap(_clean(joined), 200)
        else:
            address = pick(spec.get("address_field"))
        record = {
            "number": pick(spec.get("number_field")),
            "address": address,
            "status": pick(spec.get("status_field")),
            "date": pick(spec.get("date_field")),
            "type": pick(spec.get("type_field")),
        }
        if any(record.values()):
            out.append(record)
    return out


# ── Open311 / Socrata-311 parsers ─────────────────────────────────────────────


def parse_open311_requests(payload: Any) -> list[dict[str, Any]]:
    """Normalise Open311 ``requests.json``/``requests/<id>.json`` payloads.

    Accepts a single request object, a list of request objects, or an
    Open311 error object (raised as a UsCitiesError so callers can fall
    back). Tokens and extended attributes are not returned.
    """
    items: Any = payload
    if isinstance(payload, dict) and isinstance(payload.get("request"), dict):
        items = [payload["request"]]
    elif isinstance(payload, dict) and ("service_request_id" in payload or "status" in payload):
        items = [payload]
    elif isinstance(payload, dict):
        detail = _strip_html(payload.get("description") or payload.get("message") or payload.get("error"))
        raise UsCitiesError(
            f"Open311: unexpected/error response{(': ' + detail[:200]) if detail else ''}.",
            reason="bad_upstream_response",
        )
    if not isinstance(items, list):
        raise UsCitiesError(
            "Open311: unexpected response (expected a request object or list).",
            reason="bad_upstream_response",
        )
    out: list[dict[str, Any]] = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        record = {
            "service_request_id": _cap(_clean(raw.get("service_request_id")), 120),
            "status": _cap(_clean(raw.get("status") or raw.get("status_notes")), 200),
            "service_name": _cap(_clean(raw.get("service_name")), 200),
            "service_code": _cap(_clean(raw.get("service_code")), 200),
            "description": _strip_html(raw.get("description"), max_length=MAX_EXCERPT_LENGTH),
            "address": _cap(_clean(raw.get("address")), 300),
            "requested_datetime": _clean(raw.get("requested_datetime")),
            "updated_datetime": _clean(raw.get("updated_datetime")),
        }
        if any(record.values()):
            out.append(record)
    return out


def parse_socrata_311_records(payload: Any, *, spec: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    """Normalise bounded Socrata 311 dataset records."""
    if not isinstance(payload, list):
        raise UsCitiesError(
            "311 (Socrata dataset): unexpected response (expected a JSON array).",
            reason="bad_upstream_response",
        )
    out: list[dict[str, Any]] = []
    for row in payload[:limit]:
        if not isinstance(row, dict):
            continue

        def pick(key: str | None) -> str | None:
            return _cap(_clean(row.get(key)), 300) if key else None

        if spec.get("address_fields"):
            joined = " ".join(str(row.get(f) or "").strip() for f in spec["address_fields"]).strip(" ,")
            address = _cap(_clean(joined), 300)
        else:
            address = pick(spec.get("address_field"))
        record = {
            "service_request_id": pick(spec.get("id_field")),
            "status": _cap(pick(spec.get("status_field")), 200),
            "service_name": _cap(pick(spec.get("type_field")), 200),
            "service_code": None,
            "description": None,
            "address": address,
            "requested_datetime": pick(spec.get("date_field")),
            "updated_datetime": None,
        }
        if any(record.values()):
            out.append(record)
    return out


# ── transport ─────────────────────────────────────────────────────────────────


class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        _check_fetch_url(newurl, source="City/open-data site")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class UsCitiesStore:
    """Cached, read-only access to the 30 US city sites + open data."""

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

    def _open311_key(self) -> str | None:
        """Optional Open311 API key from settings (never echoed anywhere)."""
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return None
        try:
            value = settings.get("open311_api_key", "")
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
            except UsCitiesError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise UsCitiesError(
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
                        raise UsCitiesError(f"{source}: {exc}", reason=reason) from exc
                    raise UsCitiesError(
                        f"{source}: request failed ({type(exc).__name__}).", reason="network"
                    ) from exc
            else:
                status = int(getattr(response, "status", 0) or 0)
                body = bytes(getattr(response, "body", b"") or b"")
                if len(body) > MAX_BODY_BYTES:
                    raise UsCitiesError(f"{source}: response too large.", reason="too_large")
                if status == 429:
                    raise UsCitiesError(f"{source}: rate limited (HTTP 429).", reason="rate_limited")
                if status == 404:
                    raise UsCitiesError(f"{source}: HTTP 404 (not found).", reason="not_found")
                if not 200 <= status < 300:
                    detail = _http_error_detail(body)
                    message = f"{source}: HTTP {status}."
                    if detail:
                        message += f" {detail}"
                    raise UsCitiesError(message, reason="http")
                return self._body_or_raise(source, body)

        request = urllib.request.Request(url, headers=headers, method="GET")
        opener = urllib.request.build_opener(_GuardedRedirect())
        try:
            with opener.open(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise UsCitiesError(f"{source}: response too large.", reason="too_large")
                return self._body_or_raise(source, body)
        except UsCitiesError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(getattr(exc, "code", 0) or 0)
            if code == 429:
                raise UsCitiesError(f"{source}: rate limited (HTTP 429).", reason="rate_limited") from exc
            if code == 404:
                raise UsCitiesError(f"{source}: HTTP 404 (not found).", reason="not_found") from exc
            try:
                detail = _http_error_detail(exc.read(400))
            except Exception:  # noqa: BLE001 - best-effort detail
                detail = ""
            message = f"{source}: HTTP {code}."
            if detail:
                message += f" {detail}"
            raise UsCitiesError(message, reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
            raise UsCitiesError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc

    @staticmethod
    def _body_or_raise(source: str, body: bytes) -> bytes:
        if not body.strip():
            raise UsCitiesError(f"{source}: empty response.", reason="bad_upstream_response")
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
            raise UsCitiesError(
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
        except UsCitiesError as exc:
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
            raise UsCitiesError(f"{label} must be an integer.", reason=f"invalid_{label}")
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise UsCitiesError(f"{label} must be an integer.", reason=f"invalid_{label}") from exc
        return max(1, min(number, maximum))

    @staticmethod
    def _validate_query(query: Any) -> str:
        if query is None:
            return ""
        text = str(query).strip()
        if len(text) > MAX_QUERY_LENGTH:
            raise UsCitiesError(
                f"query must be at most {MAX_QUERY_LENGTH} characters.", reason="invalid_query"
            )
        if any(ord(ch) < 32 for ch in text):
            raise UsCitiesError("query must not contain control characters.", reason="invalid_query")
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
        except UsCitiesError as exc:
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
            except UsCitiesError:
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
                except UsCitiesError:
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
            base = f"https://{city['socrata_domain']}"
            return f"{base}/browse?q={urllib.parse.quote_plus(query)}" if query else f"{base}/data"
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
            "domains": city.get("socrata_catalog_domain") or city["socrata_domain"],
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
        raise UsCitiesError(
            f"{city['name']}: no searchable open-data API is configured.",
            reason="bad_upstream_response",
        )

    def _facility_highlights_data(
        self, city: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Facility highlights from the city's open-data portal.

        A bounded ``q=facility`` portal search (ArcGIS Hub records for
        Hub cities, catalog/CKAN search elsewhere), filtered to items
        whose title names a facility/recreation venue. Cities without
        a searchable portal (or without matching items) return an
        empty list — facilities are never invented.
        """
        if city.get("hub_url"):
            _total, items = self._portal_datasets(city, "facility", MAX_FACILITY_LIMIT)
        else:
            _total, items = self._portal_datasets(city, "facility", MAX_FACILITY_LIMIT)
        hints = ("facilit", "arena", "recreation centre", "recreation center",
                 "community centre", "community center", "pool", "library",
                 "gymnasium", "leisure centre", "leisure center", "sport")
        out: list[dict[str, Any]] = []
        for item in items:
            title = (item.get("title") or "").lower()
            if not any(hint in title for hint in hints):
                continue
            out.append({
                "name": item["title"],
                "layer": item.get("source") or city["portal_type"],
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
        params: dict[str, str] = {"$limit": str(rows)}
        if spec.get("date_field"):
            params["$order"] = f"{spec['date_field']} DESC"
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
            raise UsCitiesError(
                f"{city['name']} permits (Socrata SODA): response was not valid JSON.",
                reason="bad_upstream_response",
            ) from exc
        records = parse_socrata_records(payload, spec=spec, limit=rows)
        return {"records": records, "api_url": url, "dataset": spec["dataset"]}

    # -- public operations --------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """Per-city reachability + portal-type matrix for all 19 cities.

        Unlike the data tools, us_status reports failures per city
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
                "311_mode": (
                    "open311" if city.get("open311_base")
                    else "socrata_dataset" if city.get("socrata_311")
                    else "ckan_dataset_search" if city.get("ckan_311_query")
                    else "unavailable"
                ),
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
            except UsCitiesError as exc:
                row["error"] = str(exc)
                errors[slug] = str(exc)
            if city["portal_type"] == "ckan":
                try:
                    def _ckan_count(city=city) -> dict[str, Any]:
                        total, _items = self._ckan_search(city, "", 1)
                        return {"count": total}

                    count_data, _meta = self._load_cached(
                        f"ckan-count:{city['slug']}", _ckan_count
                    )
                    row["ckan_dataset_count"] = count_data.get("count")
                except UsCitiesError as exc:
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
                except UsCitiesError as exc:
                    row["socrata_error"] = str(exc)
            rows.append(row)
        reachable = sum(1 for r in rows if r["reachable"])
        by_portal_type: dict[str, int] = {}
        for r in rows:
            by_portal_type[r["portal_type"]] = by_portal_type.get(r["portal_type"], 0) + 1
        return {
            "ok": reachable > 0,
            "plugin": "us-cities-desk",
            "version": VERSION,
            "checked_at": iso_utc(now_ts),
            "fetched_at": iso_utc(now_ts),
            "source": "30 US city sites + per-city open-data portals (Socrata/CKAN/ArcGIS Hub)",
            "verified_at": VERIFIED_AT,
            "allowed_hosts": sorted(ALLOWED_HOSTS),
            "reachable": reachable > 0,
            "summary": {
                "total": len(rows),
                "reachable": reachable,
                "unreachable": len(rows) - reachable,
                "by_portal_type": by_portal_type,
                "with_searchable_api": sum(
                    1 for r in rows if r["portal_type"] != "none"
                ),
                "with_ckan": by_portal_type.get("ckan", 0),
                "with_socrata": by_portal_type.get("socrata", 0),
                "with_arcgis_hub": by_portal_type.get("arcgis_hub", 0),
                "with_311_lookup": sum(
                    1 for r in rows if r.get("311_mode") in ("open311", "socrata_dataset", "ckan_dataset_search")
                ),
            },
            "cities": rows,
            "supported_cities": list(SUPPORTED_SLUGS),
            "errors": errors,
            "settings": {
                "cache_ttl_seconds": self._cache_ttl(),
                "request_timeout_seconds": self._timeout(),
                "socrata_app_token_configured": bool(self._socrata_token()),
                "open311_api_key_configured": bool(self._open311_key()),
            },
            "settings_errors": list(self._settings_errors),
            "note": (
                "us_status fetches each city homepage (through the cache) and "
                "reports reachability plus each city's open-data portal type; "
                "CKAN/Socrata dataset counts come from a rows=1/limit=1 probe. "
                "A city that cannot be fetched is labelled with its error "
                "instead of raising."
            ),
            "caveats": list(CAVEATS),
        }

    us_status = status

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
        except UsCitiesError as exc:
            errors["recreation_landing"] = str(exc)
            # Configured static deep link (when known) still stands.
        facilities: list[dict[str, Any]] = []
        facility_errors: dict[str, str] = {}
        facilities_fetched_at = None
        if cfg["portal_type"] != "none":
            try:
                fdata, fmeta = self._load_cached(
                    f"recreation-facilities:{cfg['slug']}",
                    lambda: self._facility_highlights_data(cfg),
                )
                facilities = list(fdata or [])[:cap]
                facilities_fetched_at = fmeta["fetched_at"]
            except UsCitiesError as exc:
                facility_errors[cfg["portal_type"]] = str(exc)
                errors[cfg["portal_type"]] = str(exc)
        note = (
            f"Registration portal deep link for {cfg['name']}: {portal_url or 'none found — see the landing page'} "
            f"(landing page: {cfg['recreation_landing_url']}). This plugin never "
            "attempts logged-in booking; register on the city/portal site."
        )
        if cfg["portal_type"] != "none":
            note += (
                " Facility highlights are a bounded live portal search "
                "(q=facility) filtered to facility-named items."
            )
        else:
            note += " No public searchable facility search is available for this city; facility highlights are empty rather than invented."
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

        if ptype == "socrata" and cfg.get("socrata_permits"):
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
            except UsCitiesError as exc:
                errors["socrata"] = str(exc)
        elif ptype != "none":
            search_text = ("permits " + text).strip()
            try:
                def _portal_permits_loader() -> dict[str, Any]:
                    total, items = self._portal_datasets(cfg, search_text, 20)
                    return {"count": total, "datasets": _keep_permits(items)}

                pdata, _meta = self._load_cached(
                    f"permits-{ptype}:{cfg['slug']}:{text.lower()}",
                    _portal_permits_loader,
                )
                datasets = list(pdata.get("datasets") or [])
            except UsCitiesError as exc:
                errors[ptype] = str(exc)
        note = (
            "Permit search is a deep link to the city's permit/application pages"
            + (f" ({cfg['permit_search_url']})" if cfg["permit_search_url"] else "")
            + " — searching/applying happens on the city site, never through this plugin."
        )
        if ptype == "ckan":
            note += (
                f" Open permit datasets come from the city's CKAN portal "
                + (f"(organization:{cfg['ckan_org']}) " if cfg.get("ckan_org") else "")
                + (f"matching {text!r}" if text else "")
                + "; CKAN search matches dataset metadata, not individual addresses."
            )
        elif ptype == "socrata" and cfg.get("socrata_permits"):
            note += (
                f" Live permit records are a bounded SODA query "
                f"({cfg['socrata_permits']['dataset']}, newest first"
                + (f", address contains {text.upper()!r}" if text else "")
                + ") — the address $where filter applies only when a query is given."
            )
        elif ptype != "none":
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
            except UsCitiesError as exc:
                errors[ptype] = str(exc)
                detail = str(exc)
                raise UsCitiesError(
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
            else:
                pass
        notes: list[str] = []
        if cfg["portal_type"] == "ckan":
            notes.append(
                f"CKAN datasets from {cfg['ckan_portal_base']} "
                + (f"(organization:{cfg['ckan_org']}, total {total})." if cfg.get("ckan_org") else f"(total {total}).")
            )
        elif cfg["portal_type"] == "socrata":
            notes.append(
                f"Socrata catalog datasets for {cfg['socrata_domain']} (total {total}); "
                "dataset pages and SODA resource URLs are returned as links."
            )
        elif cfg["portal_type"] == "arcgis_hub":
            notes.append(f"ArcGIS Hub items from {cfg['hub_url']} (OGC records search API).")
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

    # -- 311 (read-only lookup; never submits, never cached) -------------------

    def _open311_params(self, base: str, params: dict[str, str]) -> dict[str, str]:
        key = self._open311_key()
        if key and base.startswith("https://"):
            params = dict(params)
            params["api_key"] = key
        return params

    def _open311_lookup(
        self, cfg: dict[str, Any], *, request_id: str, query_text: str, rows: int
    ) -> tuple[list[dict[str, Any]], str]:
        base = cfg["open311_base"].rstrip("/")

        def _display(url: str) -> str:
            # Never echo a configured api_key in source URLs returned to callers.
            parts = urllib.parse.urlsplit(url)
            kept = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query) if k != "api_key"]
            return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(kept)))

        if request_id:
            params = self._open311_params(base, {})
            url = f"{base}/requests/{urllib.parse.quote(request_id, safe='')}.json"
            if params:
                url += "?" + urllib.parse.urlencode(params)
            payload = self._fetch_json(f"{cfg['name']} Open311", url)
            return parse_open311_requests(payload)[:rows], _display(url)
        now = float(self._clock())
        start_iso = datetime.fromtimestamp(now - 7 * 86400, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S")
        end_iso = datetime.fromtimestamp(now, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S")
        params = self._open311_params(base, {"start_date": start_iso, "end_date": end_iso})
        url = f"{base}/requests.json?{urllib.parse.urlencode(params)}"
        records = parse_open311_requests(self._fetch_json(f"{cfg['name']} Open311", url))
        if query_text:
            records = [
                r for r in records
                if _query_matches(query_text, r.get("address"), r.get("service_name"), r.get("description"))
            ]
        return records[:rows], _display(url)

    def _socrata_311_lookup(
        self, cfg: dict[str, Any], *, request_id: str, query_text: str, rows: int
    ) -> tuple[list[dict[str, Any]], str]:
        spec = cfg["socrata_311"]
        params: dict[str, str] = {"$limit": str(rows)}
        if spec.get("date_field"):
            params["$order"] = f"{spec['date_field']} DESC"
        if request_id:
            cleaned = request_id.replace("'", "''")
            params["$where"] = f"{spec['id_field']} = '{cleaned}'"
        elif query_text:
            cleaned = query_text.replace("'", "''").upper()
            params["$where"] = f"upper({spec['address_field']}) like '%{cleaned}%'"
        domain = cfg["socrata_domain"]
        url = f"https://{domain}/resource/{spec['dataset']}.json?{urllib.parse.urlencode(params)}"
        body = self._fetch_bytes(
            f"{cfg['name']} 311 (Socrata dataset)", url,
            accept="application/json", extra_headers=self._socrata_headers(),
        )
        try:
            payload = json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise UsCitiesError(
                f"{cfg['name']} 311 (Socrata dataset): response was not valid JSON.",
                reason="bad_upstream_response",
            ) from exc
        return parse_socrata_311_records(payload, spec=spec, limit=rows), url

    def city_311(
        self, city: Any, *, service_request_id: Any = "", query: Any = ""
    ) -> dict[str, Any]:
        cfg = resolve_city(city)
        request_id = "" if service_request_id is None else str(service_request_id).strip()
        if len(request_id) > 120 or any(ord(ch) < 32 for ch in request_id):
            raise UsCitiesError("service_request_id must be at most 120 characters without control characters.", reason="invalid_query")
        query_text = self._validate_query(query)
        if not request_id and not query_text:
            raise UsCitiesError(
                "city_311 needs service_request_id or query (bounded address/service text).",
                reason="invalid_query",
            )
        rows = DEFAULT_PERMIT_RECORDS
        errors: dict[str, str] = {}
        records: list[dict[str, Any]] = []
        datasets: list[dict[str, Any]] = []
        mode: str | None = None
        source_url: str | None = None
        deep_link = cfg.get("url311") or cfg["base_url"] + "/"

        if cfg.get("open311_base"):
            try:
                records, source_url = self._open311_lookup(
                    cfg, request_id=request_id, query_text=query_text, rows=rows
                )
                mode = "open311"
            except UsCitiesError as exc:
                errors["open311"] = str(exc)
        if mode is None and cfg.get("socrata_311"):
            try:
                records, source_url = self._socrata_311_lookup(
                    cfg, request_id=request_id, query_text=query_text, rows=rows
                )
                mode = "socrata_dataset"
            except UsCitiesError as exc:
                errors["socrata_dataset"] = str(exc)
        if mode is None and cfg.get("ckan_311_query"):
            try:
                _total, items = self._ckan_search(cfg, cfg["ckan_311_query"], 5)
                datasets = [
                    d for d in items
                    if "311" in ((d.get("name") or "") + " " + (d.get("title") or "")).lower()
                ] or items[:5]
                mode = "ckan_dataset_search"
                source_url = self._portal_search_url(cfg, cfg["ckan_311_query"])
            except UsCitiesError as exc:
                errors["ckan_dataset_search"] = str(exc)
        if mode is None:
            if cfg.get("open311_base"):
                mode = "key_required"
                note_311 = (
                    "This city's Open311 endpoint is key-on-request and no verified fallback answered; "
                    "configure the open311_api_key setting or use the deep link. This tool only looks up "
                    "requests — it never submits a request."
                )
            else:
                mode = "unavailable"
                note_311 = (
                    "No verified 311 lookup API is configured for this city; use the deep link to look up a request. "
                    "This tool only looks up requests — it never submits a request."
                )
        else:
            bits = []
            if mode == "open311":
                bits.append("Live Open311 read-only lookup (recent 7-day window for text searches; this tool never submits requests).")
            elif mode == "socrata_dataset":
                bits.append("Socrata 311 dataset lookup (bounded; this tool never submits requests).")
            else:
                bits.append("CKAN 311 dataset search (dataset-level fallback; individual requests are on the linked portal).")
            if errors:
                bits.append("An earlier lookup path failed and is labelled in errors.")
            note_311 = " ".join(bits)
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": source_url or deep_link,
            "source_url": source_url or deep_link,
            "cached": False,
            "stale": False,
            "cache_age_seconds": 0,
            "city": cfg["slug"],
            "name": cfg["name"],
            "mode": mode,
            "service_request_id": request_id or None,
            "query": query_text,
            "requests": records,
            "request_count": len(records),
            "datasets": datasets,
            "deep_link_311_url": deep_link,
            "errors": errors,
            "partial": bool(errors),
            "note": note_311,
            "caveats": list(CAVEATS),
        }

    three_eleven = city_311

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
            except UsCitiesError as exc:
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
            raise UsCitiesError(f"Cities digest unavailable — every city news source failed: {detail}", reason="network")
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "US city news listings (30 cities)",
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

    us_digest = digest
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
    "UsCitiesStore",
    "UsCitiesError",
    "parse_ckan_packages",
    "parse_contact_html",
    "parse_hub_items",
    "parse_news_feed",
    "parse_news_listing",
    "parse_open311_requests",
    "parse_socrata_311_records",
    "parse_socrata_catalog",
    "parse_socrata_records",
    "resolve_city",
]
