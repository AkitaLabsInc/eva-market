"""US Cities Desk: manifest, alias/contact/news/Socrata/CKAN/Hub/Open311
parsing, cache, CLI and errors (offline).

All fixtures are synthetic. Contact fixtures use invented example.org
addresses/phones; no real personal data appears anywhere in this file.
Real URLs used are the public city/open-data URLs the plugin is configured
with (deep links only — the fake transports never touch the network).
"""
from __future__ import annotations

import json as _json_module
import re
import urllib.parse
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, HttpResponse, ToolError
from hermes_sdk.testing import FakeServices

from us_cities_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 16, 0, tzinfo=UTC).timestamp()

CONTACT_HTML = """
<html><head><title>Contact Us | City of Exampleton</title></head><body>
<header><nav><a href="/news/">Example News Navigation Link Text</a></nav></header>
<main><h1>Contact Us</h1><p>Reach the example office below.</p></main>
<footer>
  <p>City of Exampleton<br>12 Example Street, Exampleton, TX 73301<br>
  Phone: (512) 555-0100<br>Fax: (512) 555-0101<br>
  Email: <a href="mailto:cityhall@example.org">cityhall@example.org</a><br>
  Hours of Operation<br>Monday to Friday 8:30 a.m. to 4:30 p.m.</p>
</footer>
</body></html>
"""

BARE_HTML = """
<html><head><title>Exampleton</title></head><body><main><p>Welcome.</p></main></body></html>
"""

HOMEPAGE_HTML = """
<html><head><title>Home | Exampleton</title></head><body>
<footer><p>12 Example Street, Exampleton, TX 73301 Phone: (512) 555-0100</p></footer>
</body></html>
"""

NEWS_HTML = """
<html><body>
<ul>
  <li><a href="https://example.org/news/posts/first-story-announced/">First Story Announced For Exampleton</a>
      <time datetime="2026-12-30T09:00:00">December 30, 2026</time></li>
  <li><a href="https://example.org/news/posts/first-story-announced/">Duplicate First Story Title</a></li>
  <li><a href="https://example.org/news/media-releases-news/">Media Releases &amp; News</a></li>
  <li><a href="https://example.org/news/posts/second-story-details/">Second Story Details For Exampleton</a></li>
  <li><a href="javascript:alert(1)">Bad Link Story With Long Title Text</a></li>
</ul>
</body></html>
"""

RSS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Exampleton News</title>
<item><title>Feed Story One &amp; More</title><link>https://example.org/feed/one</link>
<description>&lt;p&gt;First feed item.&lt;/p&gt;</description><pubDate>Mon, 29 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Feed Story Two</title><link>https://example.org/feed/two</link>
<pubDate>Tue, 30 Dec 2026 11:00:00 GMT</pubDate></item>
<item><title>Bad Feed Link Story Title</title><link>javascript:alert(1)</link></item>
</channel></rss>
"""

REC_LANDING_HTML = """
<html><body><main>
<p>Register for programs through our portal:
<a href="https://example.perfectmind.com/24415/Clients/BookMe4?widgetId=abc&amp;embed=False">View and register for programs</a></p>
</main></body></html>
"""

CKAN_PAYLOAD = {
    "success": True,
    "result": {
        "count": 40,
        "results": [
            {
                "name": "311-service-requests",
                "title": "311 Service Requests",
                "notes": "<p>Everyday 311 requests.</p>",
                "num_resources": 2,
                "metadata_modified": "2027-01-02T10:22:05",
                "organization": {"name": "boston-311-org", "title": "Boston 311"},
                "resources": [
                    {"name": "Requests CSV", "format": "CSV", "url": "https://example.org/requests.csv"},
                    {"name": "Bad", "format": "CSV", "url": "javascript:alert(1)"},
                ],
            },
            {
                "name": "example-parks",
                "title": "Example Parks",
                "notes": "Park polygons.",
                "num_resources": 1,
                "metadata_modified": "2026-12-01T00:00:00",
                "organization": {"name": "city-of-boston"},
                "resources": [{"name": "Web Page", "format": "Web Page", "url": "https://example.org/parks"}],
            },
            "junk",
        ],
    },
}

HUB_PAYLOAD = {
    "type": "FeatureCollection",
    "features": [
        {
            "id": "abc123",
            "type": "Feature",
            "properties": {
                "id": "abc123", "title": "Example Recreation Centre", "name": "Example_Rec_Centre",
                "type": "Feature Service", "snippet": "Locations of example recreation centres.",
                "url": "https://example.org/arcgis/Example_Rec_Centre/FeatureServer",
                "modified": 1767225600000, "owner": "opendata@example.org",
            },
        },
        {
            "id": "def456",
            "properties": {"id": "def456", "title": "Building Permits", "type": "Feature Service"},
        },
        {"id": "ghi789", "properties": {"id": "ghi789"}},
    ],
}

SOCRATA_CATALOG_PAYLOAD = {
    "resultSetSize": 99,
    "results": [
        {
            "resource": {
                "name": "311 Service Requests from 2020 to Present", "id": "erm2-nwe9",
                "description": "<p>All 311 requests.</p>",
                "attribution": "NYC 311",
                "updatedAt": "2027-01-01T19:03:13.000Z",
            },
            "metadata": {"domain": "data.cityofnewyork.us"},
            "permalink": "https://data.cityofnewyork.us/d/erm2-nwe9",
        },
        {"unexpected": True},
    ],
}

CHICAGO_PERMITS = [
    {
        "permit_": "BP2026-00001", "permit_status": "Completed",
        "issue_date": "2026-01-02T00:00:00.000", "permit_type": "Building",
        "street_number": "123", "street_direction": "", "street_name": "MAIN ST",
    },
    {"permit_": "BP2026-00002", "street_number": "9", "street_name": "OTHER RD"},
]

SEATTLE_PERMITS = [
    {
        "permitnum": "7167741-CN", "statuscurrent": "Issued",
        "permittypemapped": "Building", "originaladdress1": "2821 2ND AVE",
    },
]

OPEN311_LIST = [
    {
        "service_request_id": "202000441926", "status": "open",
        "service_name": "Street or sidewalk cleaning", "service_code": "PW:1",
        "description": "Garbage next to bus stop",
        "requested_datetime": "2026-12-20T20:03:29Z",
        "updated_datetime": "2027-01-02T19:36:59Z",
        "address": "5579 Mission St", "lat": 37.7, "long": -122.4,
        "token": "secret-token-guid",
    },
    {
        "service_request_id": "202000441927", "status": "closed",
        "service_name": "Pothole", "service_code": "PW:2",
        "requested_datetime": "2026-12-21T20:03:29Z",
        "address": "100 Oak St",
    },
]

OPEN311_SINGLE = {
    "service_request_id": "SR26-02527645", "status": "open",
    "service_name": "Street Light Outage", "service_code": "SL:1",
    "requested_datetime": "2026-12-26T19:33:50Z",
    "updated_datetime": "2027-01-02T19:33:59Z",
    "address": "213 S Cicero Ave",
}

SF_SOCRATA_311 = [
    {
        "service_request_id": "202000474580", "requested_datetime": "2027-01-01T23:53:31.000",
        "status_description": "Open", "service_name": "Encampment",
        "address": "42 OTIS ST, SAN FRANCISCO, CA 94103, US",
    },
]

NYC_SOCRATA_311 = [
    {
        "unique_key": "71661494", "created_date": "2027-01-01T02:24:27.000",
        "status": "Open", "complaint_type": "Street Condition",
        "intersection_street_1": "3 AVENUE", "intersection_street_2": "EAST 62 STREET",
        "city": "MANHATTAN", "incident_zip": "10065",
    },
]

CHI_SOCRATA_311 = [
    {
        "sr_number": "SR27-00007067", "sr_type": "Aircraft Noise Complaint",
        "status": "Completed", "created_date": "2027-01-02T13:14:33.000",
        "street_address": "10510 W ZEMKE RD",
    },
]


class FakeHttp:
    """Stub services.http: canned (status, body) per URL fragment (longest match)."""

    def __init__(self, routes):
        self.routes = sorted(routes, key=lambda item: -len(item[0]))
        self.requests = []

    def request(self, method, url, *, headers=None, json=None, content=None, auth=None, timeout=30.0):
        self.requests.append((method, url, dict(headers or {}), timeout))
        for fragment, payload in self.routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url)
                status, body = payload
                if isinstance(body, str):
                    body = body.encode()
                elif isinstance(body, (dict, list)):
                    body = _json_module.dumps(body).encode()
                return HttpResponse(status=status, headers={"content-type": "text/html"}, body=body)
        raise AssertionError(f"unexpected HTTP request: {method} {url}")


def _services(tmp_path, fake_http=None, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings, http=fake_http).to_services()


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                if callable(value):
                    return value(url)
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


def _q(url):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


EXPECTED_SLUGS = [
    "new-york", "los-angeles", "chicago", "houston", "phoenix", "philadelphia",
    "san-antonio", "san-diego", "dallas", "austin", "san-francisco", "seattle",
    "denver", "washington-dc", "boston", "atlanta", "miami", "minneapolis",
    "detroit", "portland", "las-vegas", "nashville", "baltimore", "milwaukee",
    "albuquerque", "charlotte", "columbus", "indianapolis", "san-jose",
    "jacksonville",
]


# ── manifest / privacy ────────────────────────────────────────────────────────


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "city_311", "city_info", "city_news", "city_opendata", "city_permits",
        "city_recreation", "us_digest", "us_status",
    ]
    assert all(tool.toolset == "us-cities" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: us-cities-desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  cache_ttl_seconds:" in text and "default: 300" in text
    assert "  request_timeout_seconds:" in text and "default: 20" in text
    assert "  socrata_app_token:" in text
    assert "  open311_api_key:" in text
    for host in ("nyc.gov", "lacity.gov", "chicago.gov", "houstontx.gov",
                 "phoenix.gov", "phila.gov", "sa.gov", "sandiego.gov",
                 "dallascityhall.com", "austintexas.gov", "sf.gov", "seattle.gov",
                 "denvergov.org", "dc.gov", "boston.gov", "atlantaga.gov",
                 "miami.gov", "minneapolismn.gov", "detroitmi.gov", "portland.gov",
                 "lasvegasnevada.gov", "nashville.gov", "baltimorecity.gov",
                 "city.milwaukee.gov", "cabq.gov", "charlottenc.gov",
                 "columbus.gov", "indy.gov", "sanjoseca.gov", "coj.net",
                 "api.us.socrata.com", "data.cityofnewyork.us", "data.lacity.org",
                 "data.cityofchicago.org", "datahub.austintexas.gov",
                 "data.sfgov.org", "cos-data.seattle.gov", "data.seattle.gov",
                 "www.dallasopendata.com", "data.miamigov.com", "data.boston.gov",
                 "data.houstontx.gov", "data.sanantonio.gov", "data.milwaukee.gov",
                 "data.sanjoseca.gov", "phl.opendata.arcgis.com",
                 "phoenix.opendata.arcgis.com",
                 "opendata-geospatialdenver.hub.arcgis.com", "opendata.dc.gov",
                 "opendata.minneapolismn.gov", "detroitmi.opendata.arcgis.com",
                 "gis-pdx.opendata.arcgis.com",
                 "opendataportal-lasvegas.opendata.arcgis.com",
                 "data.nashville.gov", "data.baltimorecity.gov",
                 "data.charlottenc.gov", "opendata.columbus.gov", "data.indy.gov",
                 "dpcd-coaplangis.opendata.arcgis.com",
                 "sandiego.opendata.arcgis.com", "mobile311.sfgov.org",
                 "311api.cityofchicago.org", "311.boston.gov"):
        assert host in text, host
    assert (ROOT / "pyproject.toml").read_text(encoding="utf-8").count("eva-us-cities-desk") == 1
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
    cli_names = sorted(
        item.name for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "us-cities", "us-cities digest", "us-cities info",
        "us-cities news", "us-cities opendata", "us-cities permits",
        "us-cities recreation", "us-cities status", "us-cities three11",
    ]


def test_no_hardcoded_personal_contacts_in_sources():
    offenders = []
    pattern = re.compile(r"mailto:[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file() or path.suffix not in {".py", ".yaml", ".toml", ".md"}:
            continue
        if "tests" in path.parts or "__pycache__" in path.parts:
            continue
        if pattern.search(path.read_text(encoding="utf-8")):
            offenders.append(str(path))
    assert offenders == []


def test_supported_cities_portals_and_allowed_hosts():
    store_mod = submodule("store")
    assert store_mod.SUPPORTED_SLUGS == EXPECTED_SLUGS
    assert len(store_mod.CITIES) == 30
    for host in ("www.nyc.gov", "nyc.gov", "lacity.gov", "www.chicago.gov",
                 "www.houstontx.gov", "www.phoenix.gov", "www.phila.gov",
                 "www.sa.gov", "www.sandiego.gov", "www.dallascityhall.com",
                 "www.austintexas.gov", "www.sf.gov", "www.seattle.gov",
                 "www.denvergov.org", "dc.gov", "www.boston.gov",
                 "www.atlantaga.gov", "www.miami.gov", "www.minneapolismn.gov",
                 "detroitmi.gov", "www.portland.gov", "www.lasvegasnevada.gov",
                 "www.nashville.gov", "www.baltimorecity.gov",
                 "city.milwaukee.gov", "www.cabq.gov", "www.charlottenc.gov",
                 "www.columbus.gov", "www.indy.gov", "www.sanjoseca.gov",
                 "www.coj.net",
                 "api.us.socrata.com", "data.cityofnewyork.us", "data.lacity.org",
                 "data.cityofchicago.org", "datahub.austintexas.gov",
                 "data.austintexas.gov", "data.sfgov.org", "cos-data.seattle.gov",
                 "data.seattle.gov", "www.dallasopendata.com", "data.miamigov.com",
                 "data.boston.gov", "data.houstontx.gov", "data.sanantonio.gov",
                 "data.milwaukee.gov", "data.sanjoseca.gov",
                 "phl.opendata.arcgis.com", "phoenix.opendata.arcgis.com",
                 "opendata-geospatialdenver.hub.arcgis.com", "opendata.dc.gov",
                 "opendata.minneapolismn.gov", "detroitmi.opendata.arcgis.com",
                 "gis-pdx.opendata.arcgis.com",
                 "opendataportal-lasvegas.opendata.arcgis.com",
                 "data.nashville.gov", "data.baltimorecity.gov",
                 "data.charlottenc.gov", "opendata.columbus.gov", "data.indy.gov",
                 "dpcd-coaplangis.opendata.arcgis.com",
                 "sandiego.opendata.arcgis.com",
                 "mobile311.sfgov.org", "311api.cityofchicago.org",
                 "311.boston.gov"):
        assert host in store_mod.ALLOWED_HOSTS, host
    portal_types = {c["slug"]: c["portal_type"] for c in store_mod.CITIES}
    assert portal_types == {
        "new-york": "socrata", "los-angeles": "socrata", "chicago": "socrata",
        "houston": "ckan", "phoenix": "arcgis_hub", "philadelphia": "arcgis_hub",
        "san-antonio": "ckan", "san-diego": "arcgis_hub", "dallas": "socrata",
        "austin": "socrata", "san-francisco": "socrata", "seattle": "socrata",
        "denver": "arcgis_hub", "washington-dc": "arcgis_hub", "boston": "ckan",
        "atlanta": "arcgis_hub", "miami": "socrata", "minneapolis": "arcgis_hub",
        "detroit": "arcgis_hub", "portland": "arcgis_hub",
        "las-vegas": "arcgis_hub", "nashville": "arcgis_hub",
        "baltimore": "arcgis_hub", "milwaukee": "ckan", "albuquerque": "none",
        "charlotte": "arcgis_hub", "columbus": "arcgis_hub",
        "indianapolis": "arcgis_hub", "san-jose": "ckan", "jacksonville": "none",
    }
    by_slug = {c["slug"]: c for c in store_mod.CITIES}
    assert by_slug["chicago"]["socrata_permits"]["dataset"] == "ydr8-5enu"
    assert by_slug["austin"]["socrata_permits"]["dataset"] == "3syk-w9eu"
    assert by_slug["austin"]["socrata_catalog_domain"] == "datahub.austintexas.gov"
    assert by_slug["seattle"]["socrata_permits"]["dataset"] == "76t5-zqzr"
    assert by_slug["seattle"]["socrata_permits"]["date_field"] is None
    assert by_slug["seattle"]["socrata_catalog_domain"] == "cos-data.seattle.gov"
    assert by_slug["san-francisco"]["socrata_311"]["dataset"] == "vw6y-z8j6"
    assert by_slug["san-francisco"]["open311_keyless"] is True
    assert by_slug["new-york"]["socrata_311"]["dataset"] == "erm2-nwe9"
    assert by_slug["chicago"]["open311_base"].startswith("http://311api.cityofchicago.org/")
    assert by_slug["dallas"]["socrata_domain"] == "www.dallasopendata.com"
    assert by_slug["boston"]["ckan_311_query"] == "311 Service Requests"


def test_city_aliases_and_unknown_city():
    store_mod = submodule("store")
    cases = {
        "new-york": "new-york", "NYC": "new-york", "New York City": "new-york",
        "city of new york": "new-york", "nyc.gov": "new-york",
        "Los Angeles": "los-angeles", "LA": "los-angeles",
        "Chicago": "chicago", "CHI": "chicago", "chicago.gov": "chicago",
        "Houston": "houston", "Htown": "houston", "Phoenix": "phoenix",
        "PHX": "phoenix", "Philadelphia": "philadelphia", "Philly": "philadelphia",
        "San Antonio": "san-antonio", "San Diego": "san-diego",
        "Dallas": "dallas", "Austin": "austin", "San Francisco": "san-francisco",
        "SF": "san-francisco", "Seattle": "seattle", "Denver": "denver",
        "Washington DC": "washington-dc", "DC": "washington-dc",
        "District of Columbia": "washington-dc", "dc.gov": "washington-dc",
        "Boston": "boston", "Atlanta": "atlanta", "Miami": "miami",
        "Minneapolis": "minneapolis", "Detroit": "detroit",
        "Portland": "portland", "PDX": "portland", "Las Vegas": "las-vegas",
        "Vegas": "las-vegas", "Nashville": "nashville", "Baltimore": "baltimore",
        "Milwaukee": "milwaukee", "Albuquerque": "albuquerque", "ABQ": "albuquerque",
        "Charlotte": "charlotte", "Columbus": "columbus",
        "Indianapolis": "indianapolis", "Indy": "indianapolis",
        "San Jose": "san-jose", "Jacksonville": "jacksonville", "Jax": "jacksonville",
    }
    for given, slug in cases.items():
        assert store_mod.resolve_city(given)["slug"] == slug, given
    with pytest.raises(store_mod.UsCitiesError) as info:
        store_mod.resolve_city("atlantis")
    assert info.value.reason == "unknown_city"
    assert info.value.supported_cities == store_mod.SUPPORTED_SLUGS
    assert "new-york" in str(info.value) and "jacksonville" in str(info.value)
    # Canadian cities are not this plugin's cities: clean unknown error.
    with pytest.raises(store_mod.UsCitiesError) as info2:
        store_mod.resolve_city("Toronto")
    assert info2.value.reason == "unknown_city"


# ── contact parsing ───────────────────────────────────────────────────────────


def test_parse_contact_html_unit_us_zip():
    store_mod = submodule("store")
    parsed = store_mod.parse_contact_html(CONTACT_HTML)
    assert parsed["page_title"] == "Contact Us | City of Exampleton"
    assert parsed["address"] == "12 Example Street, Exampleton, TX 73301"
    assert parsed["phone"] == "(512) 555-0100"
    assert parsed["fax"] == "(512) 555-0101"
    assert parsed["email"] == "cityhall@example.org"
    assert parsed["hours"] == "Monday to Friday 8:30 a.m. to 4:30 p.m."


def test_city_info_from_contact_page(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"nyc.gov/home/contact-us.page": CONTACT_HTML})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.info("NYC")
    assert result["ok"] is True
    assert result["city"] == "new-york"
    assert result["address"] == "12 Example Street, Exampleton, TX 73301"
    assert result["phone"] == "(512) 555-0100"
    assert result["email"] == "cityhall@example.org"
    assert result["source_url"] == "https://www.nyc.gov/home/contact-us.page"
    assert calls[0][0] == "https://www.nyc.gov/home/contact-us.page"
    assert calls[0][1]["User-Agent"].startswith("EvaUsCities/0.1")


def test_city_info_homepage_fallback_fills_missing(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({
        "lacity.gov/contact": BARE_HTML,
        "lacity.gov/": CONTACT_HTML,
    })
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.info("los-angeles")
    assert result["phone"] == "(512) 555-0100"
    assert len(result["source_urls"]) == 2
    assert "homepage" in result["note"]


def test_city_info_all_null_never_guessed(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"/": BARE_HTML})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.info("jacksonville")
    assert result["address"] is None
    assert result["phone"] is None
    assert result["email"] is None
    assert result["hours"] is None


def test_unknown_city_tool_error_details(tmp_path):
    tools_mod = submodule("tools")
    result = tools_mod.info(_services(tmp_path), tools_mod.CityInfoParams(city="atlantis"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "unknown_city"
    assert "new-york" in result.details["supported_cities"]


# ── news parsing ──────────────────────────────────────────────────────────────


def test_news_listing_anchors_dedupe_and_date(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"boston.gov/news": NEWS_HTML})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.news("boston")
    assert result["ok"] is True
    assert result["city"] == "boston"
    assert result["source_url"] == "https://www.boston.gov/news"
    titles = [n["title"] for n in result["news"]]
    assert titles == ["First Story Announced For Exampleton", "Second Story Details For Exampleton"]
    first = result["news"][0]
    assert first["url"] == "https://example.org/news/posts/first-story-announced/"
    assert first["date"] == "2026-12-30"
    assert calls[0][0] == "https://www.boston.gov/news"


def test_news_rss_feed(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"austintexas.gov/news": RSS_XML})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.news("austin", limit=10)
    assert [n["title"] for n in result["news"]] == ["Feed Story One & More", "Feed Story Two"]
    assert result["news"][0]["date"] == "2026-12-29"
    assert result["news"][0]["excerpt"] == "First feed item."


def test_news_empty_listing_not_invented(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"detroitmi.gov/news": BARE_HTML})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.news("detroit")
    assert result["count"] == 0 and result["news"] == []
    assert "never invented" in result["note"]


def test_news_listing_skips_rss_anchor():
    store_mod = submodule("store")
    html = (
        '<html><body>'
        '<a href="https://www.boston.gov/rss/news">RSS feed for City of Boston news</a>'
        '<a href="/news/a-real-story">A Real Story Announced For The City Today</a>'
        '</body></html>'
    )
    items = store_mod.parse_news_listing(html, "https://www.boston.gov/news")
    assert [i["title"] for i in items] == ["A Real Story Announced For The City Today"]


def test_news_limit_clamped_and_invalid(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"austintexas.gov/news": RSS_XML})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    assert store.news("austin", limit=999)["limit"] == 25
    with pytest.raises(store_mod.UsCitiesError) as info:
        store.news("austin", limit=True)
    assert info.value.reason == "invalid_limit"


# ── recreation ────────────────────────────────────────────────────────────────


def test_recreation_hub_facilities_and_portal_extraction(tmp_path):
    store_mod = submodule("store")

    def route(url):
        if "phl.opendata.arcgis.com/api/search" in url:
            return HUB_PAYLOAD
        return REC_LANDING_HTML

    fetch, calls = _fetcher({
        "phl.opendata.arcgis.com/api/search": route,
        "www.phila.gov/": route,
    })
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.recreation("philadelphia", limit=10)
    assert result["ok"] is True
    assert result["registration_portal_url"].startswith(
        "https://example.perfectmind.com/24415/Clients/BookMe4"
    )
    assert result["account_required"] is True
    assert "never" in result["account_note"]
    names = [f["name"] for f in result["facility_highlights"]]
    assert names == ["Example Recreation Centre"]
    hub_calls = [u for u, _h in calls if "phl.opendata.arcgis.com" in u]
    assert len(hub_calls) == 1
    assert "q=facility" in hub_calls[0]
    assert not any("perfectmind.com" in u for u, _h in calls)


def test_recreation_none_portal_city_empty_facilities(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({})  # every fetch fails
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.recreation("albuquerque")
    assert result["registration_portal_url"] is None
    assert result["facility_highlights"] == []
    assert "recreation_landing" in result["errors"]
    assert result["partial"] is True


# ── permits ───────────────────────────────────────────────────────────────────


def test_permits_chicago_socrata_records_and_token_never_echoed(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({
        "data.cityofchicago.org/resource/ydr8-5enu.json": CHICAGO_PERMITS,
    })
    store = store_mod.UsCitiesStore(
        _services(tmp_path, socrata_app_token="SECRET-TOKEN-123"),
        fetcher=fetch, clock=lambda: NOW,
    )
    result = store.permits("chicago", query="main")
    assert result["deep_link_only"] is True
    assert result["portal_type"] == "socrata"
    assert result["socrata_dataset"] == "ydr8-5enu"
    assert result["query"] == "main"
    assert result["permit_record_count"] == 2
    first = result["permit_records"][0]
    assert first == {
        "number": "BP2026-00001", "address": "123 MAIN ST",
        "status": "Completed", "date": "2026-01-02T00:00:00.000", "type": "Building",
    }
    assert result["datasets"][0]["name"] == "ydr8-5enu"
    assert result["permit_search_url"] == "https://www.chicago.gov/city/en/depts/bldgs.html"
    called_url, called_headers = calls[0]
    assert "$limit=10" in urllib.parse.unquote(called_url)
    assert "issue_date+DESC" in called_url
    assert "upper%28street_name%29" in called_url and "%25MAIN%25" in called_url
    assert called_headers.get("X-App-Token") == "SECRET-TOKEN-123"
    blob = _json_module.dumps(result)
    assert "SECRET-TOKEN-123" not in blob
    assert "SECRET-TOKEN-123" not in result["permits_api_url"]


def test_permits_seattle_no_date_order(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"data.seattle.gov/resource/76t5-zqzr.json": SEATTLE_PERMITS})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.permits("seattle")
    assert result["permit_records"][0]["address"] == "2821 2ND AVE"
    assert result["permit_records"][0]["date"] is None
    assert result["permit_records"][0]["status"] == "Issued"
    assert "$order" not in calls[0][0]
    assert "$where" not in calls[0][0]


def test_permits_boston_ckan_filter(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"data.boston.gov/api/3/action/package_search": CKAN_PAYLOAD})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.permits("boston")
    assert result["permit_search_url"] == "https://www.boston.gov/departments/inspectional-services"
    assert result["datasets"] == []  # neither fixture dataset is permit-named
    called = calls[0][0]
    assert "organization" not in urllib.parse.unquote(called)


def test_permits_none_city_no_datasets(tmp_path):
    store_mod = submodule("store")

    def fetch(url, headers):
        raise AssertionError("no configured source must not be fetched")

    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.permits("albuquerque")
    assert result["datasets"] == [] and result["permit_records"] == []
    assert result["portal_type"] == "none"
    assert "no verified searchable open-data API" in result["note"]


# ── open data: unified normalizer ─────────────────────────────────────────────


def test_opendata_nyc_socrata_catalog(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.us.socrata.com/api/catalog/v1": SOCRATA_CATALOG_PAYLOAD})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.opendata("new-york", query="311", limit=5)
    assert result["portal_type"] == "socrata"
    assert result["socrata"]["count"] == 99
    assert result["datasets_total"] == 99
    top = result["datasets"][0]
    assert top["title"] == "311 Service Requests from 2020 to Present"
    assert top["name"] == "erm2-nwe9"
    assert top["organization"] == "NYC 311"
    assert top["url"] == "https://data.cityofnewyork.us/d/erm2-nwe9"
    assert top["updated"] == "2027-01-01T19:03:13.000Z"
    assert top["formats"] == ["CSV", "JSON", "XML"]
    assert top["source"] == "socrata"
    called = calls[0][0]
    assert "domains=data.cityofnewyork.us" in called and "q=311" in called


def test_opendata_austin_catalog_domain_split(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.us.socrata.com/api/catalog/v1": SOCRATA_CATALOG_PAYLOAD})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    store.opendata("austin", query="permits", limit=5)
    assert "domains=datahub.austintexas.gov" in calls[0][0]


def test_opendata_boston_ckan_unified(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"data.boston.gov/api/3/action/package_search": CKAN_PAYLOAD})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.opendata("boston", query="311", limit=5)
    assert result["portal_type"] == "ckan"
    assert result["ckan"]["organization"] is None
    assert result["ckan"]["count"] == 40
    assert result["dataset_count"] == 2
    top = result["datasets"][0]
    assert top["title"] == "311 Service Requests"
    assert top["organization"] == "Boston 311"
    assert top["updated"] == "2027-01-02T10:22:05"
    assert top["formats"] == ["CSV"]
    assert top["source"] == "ckan"
    assert top["url"] == "https://data.boston.gov/dataset/311-service-requests"
    assert len(top["resources"]) == 1  # javascript: dropped
    assert "organization" not in urllib.parse.unquote(calls[0][0])


def test_opendata_philadelphia_hub_unified(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"phl.opendata.arcgis.com/api/search": HUB_PAYLOAD})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.opendata("philadelphia", query="libraries", limit=5)
    assert result["portal_type"] == "arcgis_hub"
    assert result["hub_count"] == 2
    assert result["dataset_count"] == 2
    top = result["datasets"][0]
    assert top["title"] == "Example Recreation Centre"
    assert top["organization"] == "opendata@example.org"
    assert top["type"] == "Feature Service"
    assert top["formats"] == ["FEATURE SERVICE"]
    assert result["datasets"][1]["url"].startswith(
        "https://phl.opendata.arcgis.com/datasets/def456_0"
    )
    assert "q=libraries" in calls[0][0]


def test_opendata_no_api_city_is_explicit_empty(tmp_path):
    store_mod = submodule("store")

    def fetch(url, headers):
        raise AssertionError("no configured source must not be fetched")

    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.opendata("jacksonville", query="anything")
    assert result["ok"] is True
    assert result["portal"]["configured"] is False
    assert result["portal_type"] == "none"
    assert result["datasets"] == [] and result["dataset_count"] == 0
    assert result["portal"]["landing_url"] == "https://www.coj.net/"
    assert "No searchable open-data API was verified" in result["note"]


def test_opendata_all_sources_fail_raises(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.UsCitiesError) as info:
        store.opendata("boston")
    assert info.value.reason == "network"


# ── 311 ───────────────────────────────────────────────────────────────────────


def test_parse_open311_requests_unit():
    store_mod = submodule("store")
    records = store_mod.parse_open311_requests(OPEN311_LIST)
    assert len(records) == 2
    assert records[0]["service_request_id"] == "202000441926"
    assert records[0]["service_name"] == "Street or sidewalk cleaning"
    assert "token" not in records[0]
    single = store_mod.parse_open311_requests(OPEN311_SINGLE)
    assert single[0]["address"] == "213 S Cicero Ave"
    with pytest.raises(store_mod.UsCitiesError):
        store_mod.parse_open311_requests({"description": "Invalid API key", "code": 401})


def test_311_sf_open311_by_id_keyless(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"mobile311.sfgov.org/open311/v2/requests/": OPEN311_SINGLE})
    store = store_mod.UsCitiesStore(
        _services(tmp_path, open311_api_key="SECRET-311-KEY"), fetcher=fetch, clock=lambda: NOW
    )
    # SF is configured keyless, but a configured key is still sent on https and never echoed.
    result = store.city_311("san-francisco", service_request_id="202000441926")
    assert result["mode"] == "open311"
    assert result["request_count"] == 1
    assert result["requests"][0]["service_request_id"] == "SR26-02527645"
    assert result["cached"] is False
    called = calls[0][0]
    assert "/open311/v2/requests/202000441926.json" in called
    assert "api_key=SECRET-311-KEY" in called
    assert "SECRET-311-KEY" not in _json_module.dumps(result)
    assert "never submits" in result["note"]


def test_311_sf_open311_query_recent_window_filtered(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"mobile311.sfgov.org/open311/v2/requests.json": OPEN311_LIST})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.city_311("san-francisco", query="mission")
    assert result["mode"] == "open311"
    assert result["request_count"] == 1
    assert result["requests"][0]["address"] == "5579 Mission St"
    called = calls[0][0]
    assert "start_date=" in called and "end_date=" in called


def test_311_sf_fallback_to_socrata_when_open311_fails(tmp_path):
    store_mod = submodule("store")

    def route(url):
        if "mobile311.sfgov.org" in url:
            raise RuntimeError("open311 down")
        return SF_SOCRATA_311

    fetch, calls = _fetcher({"sfgov.org": route})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.city_311("san-francisco", service_request_id="202000474580")
    assert result["mode"] == "socrata_dataset"
    assert result["requests"][0]["service_request_id"] == "202000474580"
    assert result["requests"][0]["service_name"] == "Encampment"
    assert "open311" in result["errors"]
    assert result["partial"] is True
    soda_calls = [u for u, _h in calls if "vw6y-z8j6" in u]
    assert soda_calls and "service_request_id+%3D+%27202000474580%27" in soda_calls[0]


def test_311_nyc_socrata_by_id_and_query(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"data.cityofnewyork.us/resource/erm2-nwe9.json": NYC_SOCRATA_311})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    by_id = store.city_311("NYC", service_request_id="71661494")
    assert by_id["mode"] == "socrata_dataset"
    assert by_id["requests"][0]["service_request_id"] == "71661494"
    assert by_id["requests"][0]["address"] == "3 AVENUE EAST 62 STREET MANHATTAN 10065"
    assert "unique_key+%3D+%2771661494%27" in calls[0][0]
    by_query = store.city_311("new-york", query="3 avenue")
    assert by_query["mode"] == "socrata_dataset"
    assert "upper%28intersection_street_1%29" in calls[-1][0]


def test_311_chicago_http_open311_never_sends_key(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"311api.cityofchicago.org/open311/v2/requests/": OPEN311_SINGLE})
    store = store_mod.UsCitiesStore(
        _services(tmp_path, open311_api_key="SECRET-311-KEY"), fetcher=fetch, clock=lambda: NOW
    )
    result = store.city_311("chicago", service_request_id="SR26-02527645")
    assert result["mode"] == "open311"
    called = calls[0][0]
    assert called.startswith("http://311api.cityofchicago.org/open311/v2/requests/")
    assert "SECRET-311-KEY" not in called  # never sent over http
    assert "SECRET-311-KEY" not in _json_module.dumps(result)


def test_311_chicago_fallback_socrata_when_http_fails(tmp_path):
    store_mod = submodule("store")

    def route(url):
        if "311api.cityofchicago.org" in url:
            raise RuntimeError("http endpoint down")
        return CHI_SOCRATA_311

    fetch, _calls = _fetcher({"cityofchicago.org": route, "311api": route})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.city_311("chicago", service_request_id="SR27-00007067")
    assert result["mode"] == "socrata_dataset"
    assert result["requests"][0]["service_request_id"] == "SR27-00007067"
    assert result["requests"][0]["address"] == "10510 W ZEMKE RD"


def test_311_boston_ckan_fallback_when_open311_fails(tmp_path):
    store_mod = submodule("store")

    def fetch(url, headers):
        if "311.boston.gov" in url:
            raise RuntimeError("open311 down")
        if "package_search" in url:
            return CKAN_PAYLOAD
        raise AssertionError(f"unexpected URL: {url}")

    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.city_311("boston", service_request_id="BCS-00432502")
    assert result["mode"] == "ckan_dataset_search"
    assert result["requests"] == []
    assert [d["name"] for d in result["datasets"]] == ["311-service-requests"]
    assert result["deep_link_311_url"] == "https://www.boston.gov/departments/311"


def test_311_boston_key_required_when_all_fail(tmp_path):
    store_mod = submodule("store")

    def fetch(url, headers):
        raise RuntimeError("down")

    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.city_311("boston", service_request_id="BCS-1")
    assert result["mode"] == "key_required"
    assert result["requests"] == []
    assert result["deep_link_311_url"]


def test_311_unavailable_city_no_fetch(tmp_path):
    store_mod = submodule("store")

    def fetch(url, headers):
        raise AssertionError("no 311 source configured must not be fetched")

    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.city_311("houston", query="123 Main St")
    assert result["mode"] == "unavailable"
    assert result["requests"] == []
    assert result["deep_link_311_url"] == "https://www.houstontx.gov/311/"
    assert "never submits" in result["note"]


def test_311_requires_id_or_query(tmp_path):
    store_mod = submodule("store")
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=lambda u, h: BARE_HTML, clock=lambda: NOW)
    with pytest.raises(store_mod.UsCitiesError) as info:
        store.city_311("san-francisco")
    assert info.value.reason == "invalid_query"


# ── cache / refusal / http errors ─────────────────────────────────────────────


def test_cache_hit_then_stale_on_refresh_failure(tmp_path):
    store_mod = submodule("store")
    state = {"now": NOW, "fail": False, "calls": 0}

    def fetch(url, headers):
        state["calls"] += 1
        if state["fail"]:
            raise RuntimeError("boom")
        return RSS_XML

    store = store_mod.UsCitiesStore(
        _services(tmp_path), fetcher=fetch, clock=lambda: state["now"]
    )
    first = store.news("austin")
    assert first["cached"] is False and first["count"] == 2
    second = store.news("austin")
    assert second["cached"] is True and second["stale"] is False
    assert state["calls"] == 1
    state["now"] = NOW + 301
    state["fail"] = True
    stale = store.news("austin")
    assert stale["stale"] is True and stale["cached"] is True
    assert "cache_error" in stale


def test_cache_disabled_refetches(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"austintexas.gov/news": RSS_XML})
    store = store_mod.UsCitiesStore(
        _services(tmp_path, cache_ttl_seconds=0), fetcher=fetch, clock=lambda: NOW
    )
    store.news("austin")
    store.news("austin")
    assert len([u for u, _h in calls if "austintexas.gov/news" in u]) == 2


def test_allowed_hosts_refusal_and_http_exception():
    store_mod = submodule("store")
    calls = []

    def fetch(url, headers):
        calls.append(url)
        return OPEN311_LIST

    store = store_mod.UsCitiesStore(None, fetcher=fetch)
    for url in ("https://evil.example.org/x", "http://www.nyc.gov/x",
                "https://example.perfectmind.com/24415/Clients/BookMe4",
                "http://311.boston.gov/open311/v2/requests.json"):
        with pytest.raises(store_mod.UsCitiesError) as info:
            store._fetch_bytes("test", url, accept="text/html")
        assert info.value.reason == "refused", url
    # The single http exception: Chicago Open311 read-only GET is allowed.
    body = store._fetch_bytes(
        "test", "http://311api.cityofchicago.org/open311/v2/requests.json", accept="application/json"
    )
    assert body
    assert calls and calls[0].startswith("http://311api.cityofchicago.org/")


def test_http_status_mapping_via_fake_services(tmp_path):
    store_mod = submodule("store")
    fake = FakeHttp([("boston.gov/news", (429, "slow down"))])
    store = store_mod.UsCitiesStore(_services(tmp_path, fake), clock=lambda: NOW)
    with pytest.raises(store_mod.UsCitiesError) as info:
        store.news("boston")
    assert info.value.reason == "rate_limited"

    fake404 = FakeHttp([("boston.gov/news", (404, "nope"))])
    store404 = store_mod.UsCitiesStore(_services(tmp_path, fake404), clock=lambda: NOW)
    with pytest.raises(store_mod.UsCitiesError) as info404:
        store404.news("boston")
    assert info404.value.reason == "not_found"


# ── digest + status ───────────────────────────────────────────────────────────


def test_digest_partial_failure_labelled(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({
        "boston.gov/news": RSS_XML,
        "austintexas.gov/news": NEWS_HTML,
    })
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.digest(limit_per_city=2)
    assert result["ok"] is True
    assert result["partial"] is True
    assert result["cities_ok"] == 2
    assert result["total_items"] == 4
    by_slug = {s["city"]: s for s in result["cities"]}
    assert by_slug["boston"]["count"] == 2
    assert by_slug["jacksonville"]["ok"] is False
    assert by_slug["jacksonville"]["error"]
    assert set(result["errors"]) == set(store_mod.SUPPORTED_SLUGS) - {"boston", "austin"}


def test_digest_all_fail_raises(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({})
    store = store_mod.UsCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.UsCitiesError) as info:
        store.digest()
    assert info.value.reason == "network"


def test_status_matrix_with_one_failure(tmp_path):
    store_mod = submodule("store")
    routes = {
        "package_search": CKAN_PAYLOAD,
        "api.us.socrata.com/api/catalog": SOCRATA_CATALOG_PAYLOAD,
    }
    for city in store_mod.CITIES:
        if city["slug"] == "jacksonville":
            continue
        routes[city["domain"] + "/"] = HOMEPAGE_HTML
    fetch, _calls = _fetcher(routes)
    store = store_mod.UsCitiesStore(
        _services(tmp_path, socrata_app_token="SECRET-TOKEN-123", open311_api_key="SECRET-311-KEY"),
        fetcher=fetch, clock=lambda: NOW,
    )
    result = store.status()
    assert result["ok"] is True
    assert result["summary"]["total"] == 30
    assert result["summary"]["reachable"] == 29
    assert result["summary"]["unreachable"] == 1
    assert result["summary"]["by_portal_type"] == {
        "socrata": 8, "ckan": 5, "arcgis_hub": 15, "none": 2,
    }
    assert result["summary"]["with_searchable_api"] == 28
    assert result["summary"]["with_311_lookup"] == 4
    by_slug = {r["slug"]: r for r in result["cities"]}
    assert by_slug["jacksonville"]["reachable"] is False
    assert by_slug["jacksonville"]["error"]
    assert by_slug["new-york"]["phone_found"] is True
    assert by_slug["new-york"]["socrata_dataset_count"] == 99
    assert by_slug["boston"]["ckan_dataset_count"] == 40
    assert by_slug["san-francisco"]["311_mode"] == "open311"
    assert by_slug["new-york"]["311_mode"] == "socrata_dataset"
    assert by_slug["houston"]["311_mode"] == "unavailable"
    assert result["settings"] == {
        "cache_ttl_seconds": 300,
        "request_timeout_seconds": 20,
        "socrata_app_token_configured": True,
        "open311_api_key_configured": True,
    }
    blob = _json_module.dumps(result)
    assert "SECRET-TOKEN-123" not in blob
    assert "SECRET-311-KEY" not in blob


# ── tool handlers + params ────────────────────────────────────────────────────


def test_tool_handlers_toolerror_and_params(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def limited(self, *args, **kwargs):
        raise store_mod.UsCitiesError("Boston news: rate limited (HTTP 429).", reason="rate_limited")

    monkeypatch.setattr(store_mod.UsCitiesStore, "news", limited)
    result = tools_mod.news(services, tools_mod.CityNewsParams(city="boston"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "rate_limited"

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    for method_name, handler, call in (
        ("status", tools_mod.status, (services,)),
        ("info", tools_mod.info, (services, tools_mod.CityInfoParams(city="boston"))),
        ("recreation", tools_mod.recreation, (services, tools_mod.RecreationParams(city="boston"))),
        ("permits", tools_mod.permits, (services, tools_mod.CityPermitsParams(city="boston"))),
        ("opendata", tools_mod.opendata, (services, tools_mod.OpenDataParams(city="boston"))),
        ("city_311", tools_mod.city_311, (services, tools_mod.City311Params(city="boston", service_request_id="BCS-1"))),
        ("digest", tools_mod.digest, (services, tools_mod.DigestParams())),
    ):
        monkeypatch.setattr(store_mod.UsCitiesStore, method_name, kaboom)
        out = handler(*call)
        assert isinstance(out, ToolError) and out.details["reason"] == "error", method_name

    from pydantic import ValidationError

    assert tools_mod.CityNewsParams(city="boston").limit == 5
    assert tools_mod.RecreationParams(city="boston").limit == 10
    assert tools_mod.CityPermitsParams(city="boston").query == ""
    assert tools_mod.OpenDataParams(city="boston").query == ""
    assert tools_mod.City311Params(city="boston").service_request_id == ""
    assert tools_mod.City311Params(city="boston").query == ""
    assert tools_mod.DigestParams().limit_per_city == 3
    with pytest.raises(ValidationError):
        tools_mod.CityNewsParams(city="boston", limit=0)
    with pytest.raises(ValidationError):
        tools_mod.CityNewsParams(city="boston", limit=26)
    with pytest.raises(ValidationError):
        tools_mod.RecreationParams(city="boston", limit=21)
    with pytest.raises(ValidationError):
        tools_mod.OpenDataParams(city="boston", query="x" * 301)
    with pytest.raises(ValidationError):
        tools_mod.CityPermitsParams(city="boston", query="x" * 301)
    with pytest.raises(ValidationError):
        tools_mod.City311Params(city="boston", service_request_id="x" * 121)
    with pytest.raises(ValidationError):
        tools_mod.CityInfoParams(city="")
    with pytest.raises(ValidationError):
        tools_mod.DigestParams(limit_per_city=11)


# ── CLI ───────────────────────────────────────────────────────────────────────


def _all_routes():
    routes = [
        ("package_search", (200, CKAN_PAYLOAD)),
        ("api.us.socrata.com/api/catalog", (200, SOCRATA_CATALOG_PAYLOAD)),
        ("data.cityofchicago.org/resource/ydr8-5enu", (200, CHICAGO_PERMITS)),
        ("phl.opendata.arcgis.com/api/search", (200, HUB_PAYLOAD)),
        ("mobile311.sfgov.org/open311/v2/requests/", (200, OPEN311_SINGLE)),
        ("nyc.gov/home/contact-us.page", (200, CONTACT_HTML)),
        ("www.phila.gov/", (200, REC_LANDING_HTML)),
        ("nyc.gov/office-of-the-mayor/news", (200, RSS_XML)),
    ]
    store_mod = submodule("store")
    for city in store_mod.CITIES:
        routes.append((city["news_url"], (200, NEWS_HTML)))
        routes.append((city["domain"] + "/", (200, HOMEPAGE_HTML)))
    return routes


def test_cli_commands_and_json_everywhere(tmp_path):
    module = load_package()
    services = _services(tmp_path, FakeHttp(_all_routes()))
    ctx = CliContext(plugin_id="us-cities-desk", services=services)

    root = _cli_handler(module, "us-cities")(ctx, {})
    assert root.status == 0
    for name in ("status", "info", "news", "recreation", "permits", "opendata", "three11", "digest"):
        assert f"us-cities {name}" in root.text
    assert "new-york" in root.text and "jacksonville" in root.text

    checks = {
        "us-cities status": ({}, "US Cities:", ["cities", "summary", "settings"]),
        "us-cities info": ({"city": "new-york"}, "City of New York", ["address", "phone", "hours"]),
        "us-cities news": ({"city": "new-york", "limit": 2}, "City of New York news: 2", ["news"]),
        "us-cities recreation": ({"city": "philadelphia"}, "facility highlights: 1", ["facility_highlights", "registration_portal_url"]),
        "us-cities permits": ({"city": "chicago", "query": "main"}, "live permit records: 2", ["datasets", "permit_records", "permit_search_url"]),
        "us-cities opendata": ({"city": "boston", "limit": 5}, "open data", ["datasets", "portal"]),
        "us-cities three11": ({"city": "san-francisco", "id": "202000441926"}, "311 [open311]: 1", ["requests", "mode", "deep_link_311_url"]),
        "us-cities digest": ({"limit_per_city": 1}, "US cities digest", ["cities", "total_items"]),
    }
    for command_name, (args, needle, json_keys) in checks.items():
        cmd = _cli_handler(module, command_name)
        human = cmd(ctx, dict(args))
        assert human.status == 0, (command_name, human.text)
        assert needle in human.text, (command_name, human.text)
        as_json = cmd(ctx, {**args, "json": True})
        assert as_json.status == 0, (command_name, as_json.text)
        parsed = _json_module.loads(as_json.text)
        for key in json_keys:
            assert key in parsed, (command_name, key)

    info_cmd = _cli_handler(module, "us-cities info")
    assert "555-0100" in info_cmd(ctx, {"city": "NYC"}).text  # parsed live from fixture
    missing = info_cmd(ctx, {})
    assert missing.status == 1 and "new-york" in missing.text
    unknown = info_cmd(ctx, {"city": "atlantis"})
    assert unknown.status == 1 and "Unknown city" in unknown.text

    news_cmd = _cli_handler(module, "us-cities news")
    bad_limit = news_cmd(ctx, {"city": "boston", "limit": 999})
    assert bad_limit.status == 1 and bad_limit.text.startswith("✗")

    digest_cmd = _cli_handler(module, "us-cities digest")
    bad_digest_limit = digest_cmd(ctx, {"limit_per_city": 99})
    assert bad_digest_limit.status == 1 and bad_digest_limit.text.startswith("✗")

    c311_cmd = _cli_handler(module, "us-cities three11")
    missing_311_args = c311_cmd(ctx, {"city": "san-francisco"})
    assert missing_311_args.status == 1 and "✗" in missing_311_args.text


def test_cli_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path, FakeHttp(_all_routes()))
    ctx = CliContext(plugin_id="us-cities-desk", services=services)

    def boom(self, *args, **kwargs):
        raise store_mod.UsCitiesError("Boston news: network error.", reason="network")

    monkeypatch.setattr(store_mod.UsCitiesStore, "news", boom)
    failed = _cli_handler(module, "us-cities news")(ctx, {"city": "boston"})
    assert failed.status == 1 and failed.text.startswith("✗")
    assert "network" in failed.text
